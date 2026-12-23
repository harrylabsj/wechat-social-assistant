"""Friend profile screenshot OCR, structured personal cards and provenance.

Privacy and storage rules:
- Parse ONLY the right-side WeChat friend profile panel. Sidebar contact lists,
  OS menu bars and action buttons are excluded before field extraction.
- OCR runs locally through macOS Vision (`ocr.ocr_image_observations`). No
  network upload, no cloud model and no URL input.
- Storage is additive (`contact_friend_cards` + audit event table). Explicit
  import creates these tables only on demand; schema_migrations version is
  never changed and existing tables are never modified. Read paths never DDL.
"""
from __future__ import annotations

from contextlib import closing
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import unicodedata

from .store import now_iso

IMPORT_CONFIRM = "import friend card"
SCHEMA_FORMAT = 1

LABEL_MAP = {
    "微信号": "wechat_id", "微信帐号": "wechat_id", "微信号码": "wechat_id",
    "地区": "region",
    "备注": "remark", "备注名": "remark",
    "电话": "phone", "手机": "phone", "手机号": "phone", "手机号码": "phone",
    "个性签名": "signature", "签名": "signature",
    "标签": "tags",
    "描述": "description", "朋友描述": "description",
    "来源": "source_info", "朋友来源": "source_info", "添加来源": "source_info",
    "共同群聊": "common_groups", "共同群聊数": "common_groups",
    "共同朋友": "common_friends",
    "添加时间": "added_date", "添加日期": "added_date",
}
SECTION_HEADERS = {"朋友资料", "更多信息", "详细资料"}
BUTTON_TEXTS = {"发消息", "语音聊天", "视频聊天", "聊天", "⋯", "...", "…"}
PLACEHOLDER_REMARKS = {"添加备注名", "添加备注", "设置备注", "点击添加备注", "暂无备注", "未设置备注"}
ANCHOR_LABELS = {"朋友资料", "微信号", "微信帐号", "更多信息", "备注", "添加时间"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}

FIELD_NAMES = (
    "nickname", "display_name", "wechat_id", "remark", "region", "phone",
    "signature", "tags", "common_groups_count", "added_date", "moments_section",
    "source_info", "extra",
)

CARD_DDL = (
    """create table if not exists contact_friend_cards(
        card_id text primary key,
        dedupe_key text not null unique,
        person_id integer references people(id) on delete set null,
        nickname text not null,
        display_name text not null,
        wechat_id text,
        remark text,
        region text,
        phone text,
        signature text,
        tags_json text not null default '[]',
        common_groups_count integer,
        common_groups_text text,
        added_date text,
        moments_section integer not null default 0,
        source_info text,
        description text,
        extra_json text not null default '{}',
        evidence_json text not null default '{}',
        confidence_json text not null default '{}',
        source_image_sha256 text not null,
        source_image_name text not null,
        source_kind text not null default 'wechat_friend_profile_screenshot',
        format_version integer not null default 1,
        imported_at text not null,
        updated_at text not null
    )""",
    "create index if not exists idx_friend_cards_person on contact_friend_cards(person_id)",
    "create index if not exists idx_friend_cards_wechat_id on contact_friend_cards(wechat_id)",
    "create index if not exists idx_friend_cards_updated on contact_friend_cards(updated_at)",
    """create table if not exists contact_friend_card_events(
        id integer primary key autoincrement,
        card_id text not null references contact_friend_cards(card_id) on delete cascade,
        changed_at text not null,
        action text not null check(action in ('create','update')),
        changed_fields text not null,
        before_json text not null,
        after_json text not null,
        source_image_sha256 text not null
    )""",
    "create index if not exists idx_friend_card_events_card on contact_friend_card_events(card_id, id)",
)


def _norm_label(text: str) -> str:
    s = re.sub(r"\s+", "", (text or "").strip())
    return s.rstrip("：:")


def _clean_text(value: str, limit: int = 200) -> str:
    s = re.sub(r"[\x00-\x1f]", " ", (value or "")).strip()
    return s[:limit]


PROTECT_SHANG = ("向上", "以上", "之上", "而上", "追上", "登上", "爱上", "赶上", "掌上")


def _clean_nickname(raw: str) -> str:
    s = raw.strip().rstrip("♂♀♂️♀️").strip()
    s = re.sub(r"(?:\.\.\.|…|⋯)+$", "", s).strip()
    # Gender glyph OCR commonly becomes trailing 上; keep idiomatic Chinese endings like 向上/以上.
    if s.endswith("上") and not any(s.endswith(p) for p in PROTECT_SHANG):
        if (re.search(r"[A-Za-z]", s[:-1]) and len(s) >= 3) or (len(s) >= 4 and re.search(r"[\u4e00-\u9fff]$", s[:-1])):
            s = s[:-1].rstrip()
    return s[:80]


def _row_dict(row) -> dict:
    if isinstance(row, dict):
        return row
    return dict(row)


SECTION_LABEL_SET = {
    "朋友资料", "更多信息", "详细资料", "备注", "备注名", "共同群聊", "个性签名",
    "签名", "来源", "朋友来源", "添加来源", "添加时间", "添加日期", "标签", "电话", "手机号",
}


def _is_ui_label_or_button(text: str) -> bool:
    t = text.strip()
    nl = _norm_label(t)
    return (nl in LABEL_MAP or t in SECTION_HEADERS or t in BUTTON_TEXTS or t == "朋友圈"
            or nl in SECTION_LABEL_SET)


def parse_friend_profile_observations(observations, *, source_name: str = "") -> dict:
    """Parse WeChat friend profile fields from full-page or popup-card OCR observations.

    Only the dominant section-label column and its aligned value column are read.
    Sidebar lists, chat bubbles behind/around popups, OS menu bars and buttons are excluded.
    """
    items = []
    for idx, o in enumerate(observations or ()):
        get = (lambda k: o.get(k)) if isinstance(o, dict) else (lambda k: getattr(o, k, None))
        bbox = get("bbox")
        text = (get("text") or "").strip()
        if not bbox or not text or len(bbox) != 4:
            continue
        x, y, w, h = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
        if y >= .965:
            continue
        items.append(dict(i=idx, text=text, x=x, y=y, w=w, h=h, right=x + w))

    # 1. Locate the body section-label column L using known section labels (x > .25, never sidebar).
    sec_anchors = [r for r in items if r["x"] > .25 and _norm_label(r["text"]) in SECTION_LABEL_SET
                   and (r["text"].strip() == _norm_label(r["text"]) or _norm_label(r["text"]) in ("朋友资料", "更多信息"))]
    if not sec_anchors:
        sec_anchors = [r for r in items if r["x"] > .25 and _norm_label(r["text"]) in SECTION_LABEL_SET]

    best_col = []
    for a in sec_anchors:
        col = [r for r in sec_anchors if abs(r["x"] - a["x"]) <= .03]
        if len(col) > len(best_col):
            best_col = col
    if len(best_col) < 2:
        raise ValueError("未识别到朋友资料页关键栏目（微信号、备注、添加时间等），未做任何写入。")

    L = sum(r["x"] for r in best_col) / len(best_col)
    panel_left = L - .015

    # Inline header labels (微信号：xxx / 地区：xxx) establish the header/value column x.
    inline_hdr_xs = []
    for r in items:
        parts = re.split(r"[：:]", r["text"], maxsplit=1)
        if len(parts) == 2 and _norm_label(parts[0]) in ("微信号", "微信帐号", "微信号码", "地区"):
            if L + .015 <= r["x"] <= L + .12:
                inline_hdr_xs.append(r["x"])
    if inline_hdr_xs:
        inline_hdr_xs.sort()
        header_x = inline_hdr_xs[len(inline_hdr_xs) // 2]
    else:
        header_x = L + .052

    def _near_label_x(r) -> bool:
        return abs(r["x"] - L) <= .028 or abs(r["x"] - header_x) <= .032

    # 2. Collect label rows (pure label or inline label:value) with card vertical bound above buttons.
    button_ys = [r["y"] for r in items if r["text"].strip() in BUTTON_TEXTS and abs(r["x"] - L) < .2]
    min_label_y = (min(button_ys) + .03) if button_ys else 0.0
    labels_rows = []
    for r in items:
        if r["x"] < panel_left or r["y"] <= min_label_y or not _near_label_x(r):
            continue
        split_inline = re.split(r"[：:]", r["text"], maxsplit=1)
        if len(split_inline) == 2 and _norm_label(split_inline[0]) in LABEL_MAP:
            lbl = _norm_label(split_inline[0])
            val = split_inline[1].strip()
            labels_rows.append((r, lbl, val, True))
        elif _norm_label(r["text"]) in LABEL_MAP:
            labels_rows.append((r, _norm_label(r["text"]), None, False))

    # Deduplicate identical inline/pure label rows (e.g. OCR overlapping passes at same position).
    dedup_labels = []
    for entry in labels_rows:
        row = entry[0]
        if any(e[1] == entry[1] and abs(e[0]["y"] - row["y"]) < .008 and abs(e[0]["x"] - row["x"]) < .012 for e in dedup_labels):
            continue
        dedup_labels.append(entry)
    labels_rows = dedup_labels

    fields = {}
    field_evidence = {}
    field_confidence = {}
    consumed_ids = {r["i"] for r, _, _, _ in labels_rows}
    all_label_ys = sorted(r["y"] for r, _, _, _ in labels_rows)

    # Estimate body value column V from pure-label value rows on same horizontal line.
    value_xs = []
    for row, lbl, inline_val, is_inline in labels_rows:
        if is_inline:
            continue
        cands = [c for c in items
                 if c["i"] != row["i"] and not _is_ui_label_or_button(c["text"])
                 and abs(c["y"] - row["y"]) <= .012 and c["x"] >= row["right"] - .005
                 and c["x"] <= L + .14 and c["x"] - row["right"] <= .10]
        for c in cands:
            value_xs.append(c["x"])
    if value_xs:
        value_xs.sort()
        V = value_xs[len(value_xs) // 2]
    else:
        V = header_x

    for row, lbl, inline_val, is_inline in labels_rows:
        fkey = LABEL_MAP[lbl]
        if is_inline:
            val = inline_val
            val_lines = []
        else:
            candidates = [c for c in items
                          if c["i"] != row["i"] and c["i"] not in consumed_ids
                          and not _is_ui_label_or_button(c["text"])
                          and abs(c["y"] - row["y"]) <= .012
                          and abs(c["x"] - V) <= .026
                          and c["x"] >= row["right"] - .005
                          and c["x"] - row["right"] <= .12]
            candidates.sort(key=lambda c: c["x"])
            val_lines = []
            for c in candidates:
                val_lines.append(c["text"].strip())
                consumed_ids.add(c["i"])
            # Multi-line wrapped values: lines below label down to the next known label above/below.
            if lbl in ("个性签名", "签名", "描述", "朋友描述", "备注", "备注名", "电话", "手机号", "标签", "来源", "朋友来源", "添加来源"):
                below = [y for y in all_label_ys if y < row["y"] - .015]
                next_label_y = max(below) if below else None
                cont = [c for c in items
                        if c["i"] not in consumed_ids and not _is_ui_label_or_button(c["text"])
                        and c["y"] < row["y"] - .010
                        and (next_label_y is None or c["y"] > next_label_y + .011)
                        and abs(c["x"] - V) <= .026 and abs(c["x"] - row["x"]) > .04]
                cont.sort(key=lambda c: -c["y"])
                for c in cont[:4]:
                    val_lines.append(c["text"].strip())
                    consumed_ids.add(c["i"])
            val = ""
            for piece in val_lines:
                if not piece:
                    continue
                if val and val[-1].isascii() and val[-1].isalnum() and piece[0].isascii() and piece[0].isalnum():
                    val += " " + piece
                else:
                    val += piece
        val = _clean_text(val, 240)
        if fkey in fields and fields[fkey] not in (None, "", []):
            continue
        fields[fkey] = val
        field_evidence[fkey] = {"label": lbl, "value": val}
        field_confidence[fkey] = 0.96 if is_inline and val else (0.9 if val else 0.5)

    # Common groups count & text.
    cg_raw = fields.pop("common_groups", "") or ""
    common_groups_count = None
    if cg_raw:
        m_cg = re.search(r"(\d+)", cg_raw)
        if m_cg:
            common_groups_count = int(m_cg.group(1))
            field_confidence["common_groups_count"] = 0.95
        if field_evidence.get("common_groups"):
            field_evidence["common_groups_count"] = {"label": "共同群聊", "value": cg_raw}

    # Add date -> ISO YYYY-MM-DD.
    added_raw = fields.pop("added_date", "") or ""
    added_date = ""
    if added_raw:
        m_d = re.search(r"(\d{4})\s*[-年./]\s*(\d{1,2})\s*[-月./]\s*(\d{1,2})\s*日?", added_raw)
        if m_d:
            y, mo, da = int(m_d.group(1)), int(m_d.group(2)), int(m_d.group(3))
            try:
                added_date = date(y, mo, da).isoformat()
                field_confidence["added_date"] = 0.96
            except ValueError:
                added_date = ""
        field_evidence["added_date"] = {"label": "添加时间", "value": added_date or added_raw}

    # Tags list.
    tags_raw = fields.pop("tags", "") or ""
    tags = []
    for t in re.split(r"[,，、;；\s]+", tags_raw):
        t = t.strip()
        if t and t not in tags and len(t) <= 30:
            tags.append(t)
    tags = tags[:30]

    # Remark placeholder ("添加备注名") means no remark set.
    remark_raw = fields.get("remark", "") or ""
    if remark_raw.strip() in PLACEHOLDER_REMARKS:
        remark = ""
        field_confidence["remark"] = 1.0
    else:
        remark = _clean_text(remark_raw, 80) if remark_raw else ""

    # Nickname: column-aligned line(s) just above 微信号, merged top-to-bottom.
    ref_row = next((row for row, lbl, _, _ in labels_rows if lbl in ("微信号", "微信帐号")), None)
    if ref_row is None:
        ref_row = next((row for row, lbl, _, _ in labels_rows if lbl in ("地区", "备注", "添加时间")), labels_rows[0][0])
    nick_rows = [r for r in items
                 if r["i"] not in consumed_ids and not _is_ui_label_or_button(r["text"])
                 and abs(r["x"] - header_x) <= .038
                 and (ref_row["y"] + .010) < r["y"] < (ref_row["y"] + .14)
                 and not r["text"].strip().startswith(("微信号", "地区", "昵称"))]
    # Group fragments on the same visual line by y proximity.
    line_groups = []
    for r in sorted(nick_rows, key=lambda r: (-r["y"], r["x"])):
        grp = next((g for g in line_groups if abs(g[0]["y"] - r["y"]) <= .011), None)
        if grp is None:
            line_groups.append([r])
        else:
            grp.append(r)
    line_texts = []
    for grp in sorted(line_groups, key=lambda g: -max(r["y"] for r in g)):
        grp.sort(key=lambda r: r["x"])
        txt = "".join(r["text"].strip() for r in grp).strip()
        txt = re.sub(r"(?:\.\.\.|…|⋯)+$", "", txt)
        if txt:
            line_texts.append(txt)
    nickname_raw = "\n".join(line_texts) if line_texts else ""
    joined_nick = ""
    for part in line_texts:
        if joined_nick and joined_nick[-1].isascii() and joined_nick[-1].isalnum() and part[0].isascii() and part[0].isalnum():
            joined_nick += " " + part
        else:
            joined_nick += part
    nickname = _clean_nickname(joined_nick)

    # Extra unknown inline label:value pairs strictly inside label/header columns below nickname.
    extra = {}
    nick_bottom_y = max((r["y"] for r in nick_rows), default=ref_row["y"]) - .03
    for r in items:
        if r["i"] in consumed_ids or r["y"] > nick_bottom_y or r["y"] <= min_label_y or not _near_label_x(r):
            continue
        txt = r["text"].strip()
        if _is_ui_label_or_button(txt):
            continue
        parts = re.split(r"[：:]", txt, maxsplit=1)
        if len(parts) == 2:
            lname, lval = _clean_text(parts[0], 24), _clean_text(parts[1], 200)
            if lname and lval and 1 <= len(lname) <= 16 and lname not in LABEL_MAP:
                if lname not in extra and lname not in SECTION_HEADERS:
                    extra[lname] = lval

    if not nickname:
        nickname = remark or _clean_text(extra.get("昵称", ""), 80)
    if not nickname:
        raise ValueError("未能识别联系人昵称，未做任何导入。")
    display_name = remark or nickname

    moments_section = any(r["text"].strip() == "朋友圈" and abs(r["x"] - L) <= .03 for r in items)

    result = dict(
        nickname=nickname,
        display_name=display_name,
        wechat_id=(fields.get("wechat_id") or "").strip() or None,
        remark=remark,
        region=_clean_text(fields.get("region", ""), 80) or None,
        phone=_clean_text(fields.get("phone", ""), 40) or None,
        signature=_clean_text(fields.get("signature", ""), 200) or None,
        tags=tags,
        common_groups_count=common_groups_count,
        common_groups_text=_clean_text(cg_raw, 30) if cg_raw else None,
        added_date=added_date or None,
        moments_section=bool(moments_section),
        source_info=_clean_text(fields.get("source_info", ""), 100) or None,
        description=_clean_text(fields.get("description", ""), 200) or None,
        extra=extra,
        field_evidence=field_evidence,
        field_confidence=field_confidence,
    )
    result["field_evidence"]["nickname"] = {"label": "昵称", "value": nickname_raw}
    result["field_confidence"].setdefault("nickname", 0.85 if nickname_raw else 0.6)
    if nickname and nickname != joined_nick:
        result["field_confidence"]["nickname"] = 0.9
    if result["wechat_id"]:
        result["field_confidence"]["wechat_id"] = max(result["field_confidence"].get("wechat_id", 0), 0.95)
    return result


def parse_friend_profile_image(image_file, *, ocr_runner=None) -> dict:
    p = Path(image_file).expanduser()
    if not p.is_absolute() or p.is_symlink():
        raise ValueError("图片须为本地绝对路径且不能是符号链接。")
    rp = p.resolve(strict=True)
    if not rp.is_file() or rp.suffix.lower() not in IMAGE_SUFFIXES:
        raise ValueError("请提供有效的图片文件（png/jpg/jpeg/webp/bmp/tif）。")
    size = rp.stat().st_size
    if not 64 <= size <= 50 * 1024 * 1024:
        raise ValueError("图片大小异常，未处理。")
    sha_before = hashlib.sha256(rp.read_bytes()).hexdigest()
    if ocr_runner is not None:
        observations = ocr_runner(rp)
    else:
        from . import ocr
        observations = ocr.ocr_image_observations(rp)
    sha_after = hashlib.sha256(rp.read_bytes()).hexdigest()
    if sha_before != sha_after:
        raise ValueError("图片在 OCR 过程中发生变化，请重试。")
    parsed = parse_friend_profile_observations(observations, source_name=rp.name)
    parsed["_image_sha256"] = sha_before
    parsed["_image_name"] = rp.name
    return parsed


def _card_public_dict(row: dict) -> dict:
    return dict(
        card_id=row["card_id"], person_id=row["person_id"],
        nickname=row["nickname"], display_name=row["display_name"],
        wechat_id=row["wechat_id"], remark=row["remark"] or "", region=row["region"] or "",
        phone=row["phone"] or "", signature=row["signature"] or "",
        tags=json.loads(row["tags_json"] or "[]"),
        common_groups_count=row["common_groups_count"],
        common_groups_text=row.get("common_groups_text"),
        added_date=row["added_date"] or "",
        moments_section=bool(row["moments_section"]),
        source_info=row["source_info"] or "",
        description=row["description"] or "",
        extra=json.loads(row["extra_json"] or "{}"),
        field_confidence=json.loads(row["confidence_json"] or "{}"),
        source=dict(image_name=row["source_image_name"], image_sha256=row["source_image_sha256"],
                    kind=row["source_kind"], format_version=row["format_version"],
                    first_imported_at=row["imported_at"], updated_at=row["updated_at"]),
    )


def _db_path_checked(db, *, must_exist: bool) -> Path:
    p = Path(db).expanduser().resolve()
    if p.is_symlink():
        raise ValueError("资料库路径不能是符号链接。")
    if must_exist and not p.is_file():
        raise ValueError("资料库不存在，请先检查绑定。")
    return p


def _tables_exist(conn) -> bool:
    row = conn.execute("select 1 from sqlite_master where type='table' and name='contact_friend_cards'").fetchone()
    return bool(row)


def _link_person_id(conn, parsed) -> int | None:
    names = {n for n in (parsed.get("nickname"), parsed.get("remark")) if n}
    if not names:
        return None
    found = set()
    for name in names:
        for r in conn.execute("select id from people where name=?", (name,)).fetchall():
            found.add(int(r[0] if not isinstance(r, dict) else r["id"]))
    return next(iter(found)) if len(found) == 1 else None


def _public_snapshot(parsed: dict) -> dict:
    return dict(
        nickname=parsed["nickname"], display_name=parsed["display_name"],
        wechat_id=parsed.get("wechat_id"), remark=parsed.get("remark") or "",
        region=parsed.get("region"), phone=parsed.get("phone"),
        signature=parsed.get("signature"), tags=list(parsed.get("tags") or []),
        common_groups_count=parsed.get("common_groups_count"),
        added_date=parsed.get("added_date"), moments_section=bool(parsed.get("moments_section")),
        source_info=parsed.get("source_info"), description=parsed.get("description"),
        extra=dict(parsed.get("extra") or {}),
    )


def import_friend_card(db, *, image_file, confirmed: bool = False, confirmation_text: str = "",
                       ocr_runner=None) -> dict:
    """OCR a friend profile screenshot and upsert the personal card in WSA storage.

    Explicit confirmation required. Adds only contact_friend_card* tables (if not
    present) and never changes schema_migrations or existing table structures.
    """
    if confirmed is not True or confirmation_text != IMPORT_CONFIRM:
        raise ValueError("请先确认导入这张朋友资料截图。")
    if not isinstance(image_file, str) or not image_file.strip():
        raise ValueError("请提供朋友资料截图的本地文件路径。")

    dbp = _db_path_checked(db, must_exist=False)
    created_new_db = not dbp.is_file()
    parsed = parse_friend_profile_image(image_file, ocr_runner=ocr_runner)
    image_sha = parsed.pop("_image_sha256")
    image_name = parsed.pop("_image_name")

    if created_new_db:
        from . import store
        store.init_db(dbp)

    from .store import connect
    stamp = now_iso()
    snap = _public_snapshot(parsed)
    # Dedupe by WeChat ID when available, otherwise by normalized nickname+wechat null.
    dedupe_key = ("wx:" + parsed["wechat_id"]) if parsed.get("wechat_id") else ("nick:" + parsed["nickname"])

    with connect(dbp) as conn:
        conn.execute("begin immediate")
        try:
            for ddl in CARD_DDL:
                conn.execute(ddl)
            row = conn.execute("select * from contact_friend_cards where dedupe_key=?", (dedupe_key,)).fetchone()
            if row is None and parsed.get("wechat_id"):
                row = conn.execute("select * from contact_friend_cards where wechat_id=?", (parsed["wechat_id"],)).fetchone()
            row_d = _row_dict(row) if row is not None else None

            person_id = _link_person_id(conn, parsed)
            if person_id is None and row_d and row_d.get("person_id") is not None:
                person_id = row_d["person_id"]

            tags_json = json.dumps(snap["tags"], ensure_ascii=False)
            extra_json = json.dumps(snap["extra"], ensure_ascii=False)
            evidence_json = json.dumps(parsed.get("field_evidence", {}), ensure_ascii=False)
            conf_json = json.dumps(parsed.get("field_confidence", {}), ensure_ascii=False)

            if row_d is None:
                card_id = "fc_" + hashlib.sha256(("fc1\0" + dedupe_key).encode()).hexdigest()[:20]
                cols = ("card_id", "dedupe_key", "person_id", "nickname", "display_name", "wechat_id", "remark",
                        "region", "phone", "signature", "tags_json", "common_groups_count", "common_groups_text",
                        "added_date", "moments_section", "source_info", "description", "extra_json", "evidence_json",
                        "confidence_json", "source_image_sha256", "source_image_name", "source_kind", "format_version",
                        "imported_at", "updated_at")
                vals = (card_id, dedupe_key, person_id, snap["nickname"], snap["display_name"], snap["wechat_id"],
                        snap["remark"], snap["region"], snap["phone"], snap["signature"], tags_json,
                        snap["common_groups_count"], parsed.get("common_groups_text"), snap["added_date"],
                        int(snap["moments_section"]), snap["source_info"], snap["description"],
                        extra_json, evidence_json, conf_json, image_sha, image_name,
                        "wechat_friend_profile_screenshot", 1, stamp, stamp)
                assert len(cols) == len(vals)
                conn.execute("insert into contact_friend_cards(" + ",".join(cols) + ") values(" + ",".join("?" * len(vals)) + ")", vals)
                new_row = _row_dict(conn.execute("select * from contact_friend_cards where card_id=?", (card_id,)).fetchone())
                after_json = json.dumps(_card_public_dict(new_row), ensure_ascii=False, sort_keys=True)
                conn.execute("""insert into contact_friend_card_events
                    (card_id,changed_at,action,changed_fields,before_json,after_json,source_image_sha256)
                    values(?,?,'create',?,?,?,?)""",
                    (card_id, stamp, json.dumps([f for f in ("nickname", "wechat_id", "region", "remark", "common_groups_count", "added_date") if snap.get(f) not in (None, "")], ensure_ascii=False),
                     "{}", after_json, image_sha))
                conn.commit()
                return dict(card_id=card_id, created=True, updated=False, changed_fields=["create"],
                            card=_card_public_dict(new_row))

            card_id = row_d["card_id"]
            before_pub = _card_public_dict(row_d)
            # Compare against before public fields.
            str_cmp_keys = ("nickname", "display_name", "wechat_id", "remark", "region", "phone", "signature", "added_date", "source_info", "description")
            cmp_before = {k: (before_pub.get(k) or "") for k in str_cmp_keys}
            cmp_after = {k: (snap.get(k) or "") for k in str_cmp_keys}
            for k in ("tags", "common_groups_count", "moments_section", "extra"):
                cmp_before[k] = before_pub.get(k)
                cmp_after[k] = snap.get(k)
            # Normalize display_name consistency.
            cmp_after["display_name"] = snap["remark"] or snap["nickname"]
            changed = sorted(k for k in cmp_before if cmp_before[k] != cmp_after[k])

            conn.execute("""update contact_friend_cards set
                person_id=coalesce(?,person_id),nickname=?,display_name=?,wechat_id=?,remark=?,region=?,phone=?,signature=?,
                tags_json=?,common_groups_count=?,common_groups_text=?,added_date=?,moments_section=?,source_info=?,description=?,
                extra_json=?,evidence_json=?,confidence_json=?,source_image_sha256=?,source_image_name=?,updated_at=?
                where card_id=?""",
                (person_id, snap["nickname"], cmp_after["display_name"], snap["wechat_id"] or None, cmp_after["remark"],
                 cmp_after["region"] or None, cmp_after["phone"] or None, cmp_after["signature"] or None, tags_json, snap["common_groups_count"],
                 parsed.get("common_groups_text"), cmp_after["added_date"] or None, int(cmp_after["moments_section"]), cmp_after["source_info"] or None,
                 cmp_after["description"] or None, extra_json, evidence_json, conf_json, image_sha, image_name, stamp, card_id))

            if changed:
                conn.execute("""insert into contact_friend_card_events
                    (card_id,changed_at,action,changed_fields,before_json,after_json,source_image_sha256)
                    values(?,?,'update',?,?,?,?)""",
                    (card_id, stamp, json.dumps(changed, ensure_ascii=False),
                     json.dumps({k: cmp_before[k] for k in changed}, ensure_ascii=False),
                     json.dumps({k: cmp_after[k] for k in changed}, ensure_ascii=False),
                     image_sha))
            new_row = _row_dict(conn.execute("select * from contact_friend_cards where card_id=?", (card_id,)).fetchone())
            conn.commit()
            return dict(card_id=card_id, created=False, updated=bool(changed), changed_fields=changed,
                        card=_card_public_dict(new_row))
        except BaseException:
            conn.rollback()
            raise


def _connect_ro(db) -> sqlite3.Connection:
    p = _db_path_checked(db, must_exist=True)
    conn = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("pragma query_only=on")
    conn.execute("pragma foreign_keys=on")
    return conn


def list_friend_cards(db, *, query: str = "", region: str = "", tag: str = "", page: int = 1, page_size: int = 20) -> dict:
    if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= 100:
        raise ValueError("分页参数不正确。")
    for s in (query, region, tag):
        if not isinstance(s, str) or len(s) > 80:
            raise ValueError("筛选文字过长或格式不正确。")
    with closing(_connect_ro(db)) as conn:
        if not _tables_exist(conn):
            return dict(items=[], total=0, page=page, more=False, page_size=page_size)
        rows = [ _row_dict(r) for r in conn.execute("select * from contact_friend_cards order by updated_at desc, card_id") ]
        q = query.strip().casefold()
        out = []
        for r in rows:
            pub = _card_public_dict(r)
            if q:
                hay = " ".join([pub["nickname"], pub["display_name"], pub["remark"], pub["wechat_id"] or "", pub["region"] or "", " ".join(pub["tags"])]).casefold()
                if q not in hay:
                    continue
            if region.strip() and pub["region"] != region.strip():
                continue
            if tag.strip() and tag.strip() not in pub["tags"]:
                continue
            out.append(pub)
        total = len(out)
        start = (page - 1) * page_size
        return dict(items=out[start:start + page_size], total=total, page=page,
                    more=start + page_size < total, page_size=page_size)


def get_friend_card(db, *, card_id=None, wechat_id=None, query=None, with_history: bool = True) -> dict:
    given = [v for v in (card_id, wechat_id, query) if v is not None and v != ""]
    if len(given) != 1 or not all(isinstance(v, str) and 1 <= len(v) <= 100 for v in given):
        raise ValueError("请提供 card_id、wechat_id 或 query 其中一项。")
    if type(with_history) is not bool:
        raise ValueError("with_history 须为布尔值。")
    with closing(_connect_ro(db)) as conn:
        if not _tables_exist(conn):
            return dict(card=None, ambiguous=False, candidates=[], history=[])
        if card_id:
            rows = [_row_dict(r) for r in conn.execute("select * from contact_friend_cards where card_id=?", (card_id,))]
        elif wechat_id:
            rows = [_row_dict(r) for r in conn.execute("select * from contact_friend_cards where wechat_id=?", (wechat_id,))]
        else:
            q = query.strip()
            rows = [_row_dict(r) for r in conn.execute(
                "select * from contact_friend_cards where nickname=? or display_name=? or remark=? order by updated_at desc",
                (q, q, q))]
        if not rows:
            return dict(card=None, ambiguous=False, candidates=[], history=[])
        if len(rows) > 1 and not (card_id or wechat_id):
            return dict(card=None, ambiguous=True,
                        candidates=[dict(card_id=r["card_id"], nickname=r["nickname"], display_name=r["display_name"],
                                         wechat_id=r["wechat_id"], region=r["region"] or "") for r in rows],
                        history=[])
        r = rows[0]
        history = []
        if with_history:
            for h in conn.execute("select id,changed_at,action,changed_fields,before_json,after_json from contact_friend_card_events where card_id=? order by id desc limit 20", (r["card_id"],)):
                hd = _row_dict(h)
                history.append(dict(id=hd["id"], changed_at=hd["changed_at"], action=hd["action"],
                                    changed_fields=json.loads(hd["changed_fields"]),
                                    before=json.loads(hd["before_json"]), after=json.loads(hd["after_json"])))
        return dict(card=_card_public_dict(r), ambiguous=False, candidates=[], history=history)


def directory_friend_cards(conn) -> tuple[list[dict], dict[str, dict]]:
    """Read-only helper for read_directory: returns (all_cards, by_contact_name_map)."""
    if not _tables_exist(conn):
        return [], {}
    rows = [_row_dict(r) for r in conn.execute("select * from contact_friend_cards order by updated_at desc, card_id")]
    pubs = [_card_public_dict(r) for r in rows]
    by_name = {}
    name_counts = {}
    for r in rows:
        for key in {r["display_name"], r["nickname"], r["remark"] or ""}:
            if key:
                name_counts[key] = name_counts.get(key, 0) + 1
    pub_by_id = {p["card_id"]: p for p in pubs}
    for r in rows:
        p = pub_by_id[r["card_id"]]
        for key in {r["display_name"], r["nickname"], r["remark"] or ""}:
            if key and name_counts.get(key) == 1:
                by_name[key] = p
    return pubs, by_name
