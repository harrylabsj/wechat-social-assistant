"""Friend profile screenshot OCR, structured personal cards and provenance.

Privacy and storage rules:
- Parse ONLY the right-side WeChat friend profile panel. Sidebar contact lists,
  OS menu bars and action buttons are excluded before field extraction.
- OCR runs locally through macOS Vision or Windows built-in WinRT
  `Windows.Media.Ocr` offline OCR (`ocr.ocr_image_observations`). No
  network upload, no cloud model and no URL input.
- Storage is additive (`contact_friend_cards` + audit event table). Explicit
  import creates these tables on demand and idempotently adds card columns via
  ALTER TABLE ... ADD COLUMN. schema_migrations version is never changed and
  pre-existing v8 tables are never altered. Read paths never DDL.
"""
from __future__ import annotations

from contextlib import closing
from datetime import date
import hashlib
import json
import os
import platform
from pathlib import Path
import re
import sqlite3
import unicodedata

from .store import now_iso

class CardConflict(ValueError):
    """A recognized profile needs manual identity review."""


IMPORT_CONFIRM = "import friend card"
UPDATE_CONFIRM = "update friend card"
SCHEMA_FORMAT = 1

LABEL_MAP = {
    "微信号": "wechat_id", "微信帐号": "wechat_id", "微信号码": "wechat_id", "WeChatID": "wechat_id", "wechatid": "wechat_id",
    "地区": "region",
    "备注": "remark", "备注名": "remark",
    "朋友权限": "permission", "权限": "permission",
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


COLUMN_ADDITIONS = (
    ("relationship", "relationship text not null default ''"),
    ("memo", "memo text not null default ''"),
    ("permission", "permission text not null default ''"),
    ("ai_summary", "ai_summary text not null default ''"),
    ("summary_source", "summary_source text not null default ''"),
    ("summary_updated_at", "summary_updated_at text"),
    ("summary_basis_json", "summary_basis_json text not null default '{}'"),
    ("photo_mime", "photo_mime text"),
    ("photo_sha256", "photo_sha256 text not null default ''"),
    ("photo_blob", "photo_blob blob"),
)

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
        relationship text not null default '',
        memo text not null default '',
        permission text not null default '',
        ai_summary text not null default '',
        summary_source text not null default '',
        summary_updated_at text,
        summary_basis_json text not null default '{}',
        photo_mime text,
        photo_sha256 text not null default '',
        photo_blob blob,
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


def _next_stamp(prev: str | None = None) -> str:
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc).astimezone()
    stamp = now.isoformat(timespec="microseconds")
    if prev and stamp <= prev:
        try:
            nxt = datetime.fromisoformat(prev) + timedelta(microseconds=1)
            stamp = nxt.isoformat(timespec="microseconds")
        except ValueError:
            pass
    return stamp

def _norm_label(text: str) -> str:
    s = re.sub(r"\s+", "", (text or "").strip())
    return s.rstrip("：:")


def _clean_text(value: str, limit: int = 200) -> str:
    s = re.sub(r"[\x00-\x1f]", " ", (value or "")).strip()
    return s[:limit]


_WECHAT_ID_INLINE_RE = re.compile(
    r"^(?:微信号码?|微信帐号|WeChat\s*ID)\s*(?:[：:.;，,]\s*|\s+)([A-Za-z0-9][A-Za-z0-9_.\-]{2,39})$",
    re.IGNORECASE,
)


def _extract_inline_wechat_id(text: str) -> str | None:
    m = _WECHAT_ID_INLINE_RE.match((text or "").strip())
    return _clean_wechat_id(m.group(1)) if m else None


def _clean_wechat_id(raw: str | None) -> str | None:
    if not raw:
        return None
    s = re.sub(r"\s+", "", str(raw)).strip("：:.;，,。|/\\")
    if not s:
        return None
    m = re.search(r"[A-Za-z0-9][A-Za-z0-9_-]{2,39}", s)
    return m.group(0) if m else None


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
    "手机号码", "手机", "朋友权限", "权限",
}


def _is_ui_label_or_button(text: str) -> bool:
    t = text.strip()
    nl = _norm_label(t)
    return (nl in LABEL_MAP or t in SECTION_HEADERS or t in BUTTON_TEXTS or t == "朋友圈"
            or nl in SECTION_LABEL_SET)


def _profile_columns(items):
    """Pair a vertical label stack with its own account header, independent of screen origin."""
    anchors = [r for r in items if _norm_label(r["text"]) in SECTION_LABEL_SET]
    headers = [r for r in items if _norm_label(re.split("[：:]", r["text"], maxsplit=1)[0]) in
               ("微信号","微信帐号","微信号码","WeChatID","wechatid") or _extract_inline_wechat_id(r["text"])]
    candidates = []
    for section in anchors:
        if _norm_label(section["text"]) not in SECTION_HEADERS:
            continue
        col = [r for r in anchors if abs(r["x"]-section["x"]) <= .025]
        labels = {_norm_label(r["text"]) for r in col}
        if len(labels)<2 or not labels.difference(SECTION_HEADERS):
            continue
        left = sum(r["x"] for r in col)/len(col)
        # The four-character heading estimates the physical width of this card.
        width = section["w"]
        for header in headers:
            gap = header["x"]-left
            if not .015 <= gap <= min(.42, max(.09,2.2*width)):
                continue
            if header["y"]<=max(r["y"] for r in col):
                continue
            if not any(abs(r["x"]-header["x"])<=.03 and header["y"]<r["y"]<=header["y"]+.14
                       and not _is_ui_label_or_button(r["text"]) for r in items):
                continue
            if left<=.25 and (len(labels)<3 or not any(
                    r["text"] in ("发消息","语音聊天","视频聊天") and r["y"]<section["y"]
                    and left-.02<=r["x"]<=left+3*gap for r in items)):
                continue
            candidates.append((left,header))
    if candidates:
        left,header=candidates[0]
        if any(abs(x-left)>.025 or abs(h["y"]-header["y"])>.012
               or abs(h["x"]-header["x"])>.025 or h["text"]!=header["text"] for x,h in candidates):
            raise ValueError("画面包含多个资料区，无法确定所属联系人。")
        if any(abs(h["x"]-header["x"])<.03 and abs(h["y"]-header["y"])>.012
               for h in headers):
            raise ValueError("画面有多个微信号，无法确定资料卡归属。")
        return left,header
    # Retain the legacy partial-card path only for a right-hand panel.
    cols=[[r for r in anchors if r["x"]>.25 and abs(r["x"]-a["x"])<=.03]
          for a in anchors if a["x"]>.25]
    if len(headers)>1:
        raise ValueError("未能定位唯一的朋友资料卡。")
    best=max(cols,key=len,default=[])
    if len({_norm_label(r["text"]) for r in best})<2:
        raise ValueError("未识别到朋友资料页关键栏目（微信号、备注、添加时间等），未做任何写入。")
    return sum(r["x"] for r in best)/len(best),None


class GroupPopover(ValueError):
    """An unbound standalone window. Only a consecutive capture can attach it."""

    def __init__(self, count, names):
        super().__init__("共同群聊窗口缺少联系人，请先打开朋友资料卡。")
        self.count = count
        self.names = names


def _standalone_groups(items):
    titles = [r for r in items if re.fullmatch(r"\d+个共同群聊", re.sub(r"\s+", "", r["text"]))]
    if len(titles) != 1:
        return
    title = titles[0]
    h = title["h"]
    if not (.024 <= h <= .15 and title["y"] > .68
            and abs(title["x"] + title["w"]/2 - .5) < .07):
        return
    count = int(re.sub(r"\s+", "", title["text"]).split("个")[0])
    names = []
    prev = title
    for r in sorted(items, key=lambda r: -r["y"]):
        if r is title or r["right"] < .25:  # tiny avatar glyphs
            continue
        if not (.25 <= r["x"] <= .34 and .5*h <= r["h"] <= 1.6*h
                and 1.7*h <= prev["y"]-r["y"] <= 4.8*h):
            return
        text = _clean_text(r["text"], 100)
        if not text or text.endswith(("…", "...")) or _is_ui_label_or_button(text):
            return
        names.append(text)
        prev = r
    if 0 < len(names) <= count:
        raise GroupPopover(count, list(dict.fromkeys(names)))


def _merge_group_names(previous, names, count):
    if not names:
        return previous
    if len(names) == count:
        return names
    combined = list(dict.fromkeys(previous + names))
    return combined if len(combined) <= count else previous


def attach_group_popover(db, context, popup, image_sha, still_allowed):
    from .store import connect
    cid, version = context
    with connect(db) as conn:
        conn.execute("begin immediate")
        row = conn.execute("select * from contact_friend_cards where card_id=? and updated_at=?",
                           (cid, version)).fetchone()
        if not row or row["common_groups_count"] != popup.count or not still_allowed():
            return None
        _automatic_owner(conn, dict(row))
        extra = json.loads(row["extra_json"] or "{}")
        old = extra.get("common_group_names", [])
        names = _merge_group_names(old, popup.names, popup.count)
        if names == old:
            return "card_unchanged"
        extra["common_group_names"] = names
        stamp = _next_stamp(version)
        conn.execute("update contact_friend_cards set extra_json=?, updated_at=? where card_id=?",
                     (json.dumps(extra, ensure_ascii=False), stamp, cid))
        conn.execute("""insert into contact_friend_card_events
            (card_id,changed_at,action,changed_fields,before_json,after_json,source_image_sha256)
            values(?,?,'update',?,?,?,?)""",
            (cid, stamp, json.dumps(["common_group_names"]),
             json.dumps({"common_group_names": old}, ensure_ascii=False),
             json.dumps({"common_group_names": names}, ensure_ascii=False), image_sha))
        return "card_updated"


def _common_group_names(items, left, gap, count):
    """Read only the aligned rows of a popover attached to this profile."""
    if not count or gap <= 0:
        return []
    labels = [r for r in items if abs(r["x"] - left) < .4 * gap
              and _norm_label(r["text"]) in ("共同群聊", "共同群聊数")]
    if len(labels) != 1:
        return []
    titles = [r for r in items if re.fullmatch(r"(\d+)个共同群聊", re.sub(r"\s+", "", r["text"]))]
    if len(titles) != 1:
        return []
    title = titles[0]
    if int(re.sub(r"\s+", "", title["text"]).split("个")[0]) != count:
        return []
    h = title["h"]
    if h <= 0 or not 3.3 <= (title["x"] - left) / gap <= 5.5:
        return []
    if abs(title["y"] - labels[0]["y"]) > h * 18:
        return []
    # The avatar column is to the left of the group names. Never scan
    # through the panel into the conversation behind it.
    candidates = sorted((r for r in items
                         if -.75 <= (r["x"]-title["x"])/gap <= .25
                         and r["right"] <= title["x"] + 2.05*gap
                         and .5*h <= r["h"] <= 1.6*h and r["y"] < title["y"]-h),
                        key=lambda r: -r["y"])
    names = []
    previous = title
    for row in candidates:
        if not 1.7 <= (previous["y"]-row["y"])/h <= 4.8:
            break
        if names and abs(row["x"]-previous["x"]) > .20*gap:
            break
        text = _clean_text(row["text"], 100)
        if not text or text.endswith(("…", "...")) or _is_ui_label_or_button(text):
            break
        if text not in names:
            names.append(text)
        if len(names) == count:
            break
        previous = row
    return names


def parse_friend_profile_observations(observations, *, source_name: str = "", image_path=None) -> dict:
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

    _standalone_groups(items)
    L, header = _profile_columns(items)
    window_items = items
    panel_left = L - .015
    header_x = header["x"] if header else L + .052
    gap = header_x-L
    if header:
        # Ignore unrelated chat fragments outside the inferred card width.
        items=[r for r in items if panel_left<=r["x"]<=L+3.5*gap
               and r["y"]<=header["y"]+min(.14, max(.07,4.5*header["h"]))]

    def _near_label_x(r) -> bool:
        return abs(r["x"] - L) <= .028 or abs(r["x"] - header_x) <= .032

    # 2. Collect label rows (pure label or inline label:value) with card vertical bound above buttons.
    button_ys = [r["y"] for r in items if r["text"].strip() in ("发消息","语音聊天","视频聊天") and -.015 <= r["x"]-L < max(.2,3*gap) and (not header or r["y"]<header["y"])]
    min_label_y = (max(button_ys) + .015) if button_ys else 0.0
    labels_rows = []
    for r in items:
        if r["x"] < panel_left or r["y"] <= min_label_y or not _near_label_x(r):
            continue
        wx_inline = _extract_inline_wechat_id(r["text"])
        if wx_inline:
            labels_rows.append((r, "微信号", wx_inline, True))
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
    if not dedup_labels:
        raise ValueError("资料页没有可识别的字段，未写入。")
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
                 and c["x"] <= max(L + .14,header_x+.03) and c["x"] - row["right"] <= max(.10,gap+.01)]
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
            is_header_field = fkey == "wechat_id"
            candidates = [c for c in items
                          if c["i"] != row["i"] and c["i"] not in consumed_ids
                          and not _is_ui_label_or_button(c["text"])
                          and abs(c["y"] - row["y"]) <= (.015 if is_header_field else .012)
                          and (is_header_field or abs(c["x"] - V) <= .026)
                          and c["x"] >= row["right"] - .005
                          and c["x"] - row["right"] <= (.16 if is_header_field else max(.12,gap+.01))]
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
                if fkey=="remark" and "".join(val_lines).strip() in PLACEHOLDER_REMARKS:
                    cont = []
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
                 and not r["text"].strip().startswith(("微信号", "地区", "昵称", "称：","称:"))]
    # Group fragments on the same visual line by y proximity.
    line_groups = []
    for r in sorted(nick_rows, key=lambda r: (-r["y"], r["x"])):
        grp = next((g for g in line_groups if abs(g[0]["y"] - r["y"]) <= .011), None)
        if grp is None:
            line_groups.append([r])
        else:
            grp.append(r)
    ordered_groups = sorted(line_groups, key=lambda g: -max(r["y"] for r in g))
    nick_top_v = (max(r["y"] + r["h"] for r in ordered_groups[0]) if ordered_groups
                  else ref_row["y"] + ref_row["h"])
    line_texts = []
    for grp in ordered_groups:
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
    badge = None
    if image_path and ordered_groups and line_texts:
        from . import profile_badge
        line = ordered_groups[-1]
        x = min(r["x"] for r in line)
        y = min(r["y"] for r in line)
        box = (x, y, max(r["right"] for r in line)-x, max(r["y"]+r["h"] for r in line)-y)
        last = line_texts[-1]
        badge = profile_badge.read(image_path, box, last)
        if badge:
            badge["raw"] = joined_nick
            badge["clean"] = (joined_nick[:-len(last)] + badge["clean"]).strip()
    if image_path:
        nickname = _clean_text(badge["clean"] if badge else joined_nick,80)
    else:
        nickname = _clean_nickname(joined_nick)
    # Gender icons can be read as punctuation or 上. Require an aligned corroborating row.
    if not image_path and remark and joined_nick in {remark+suffix for suffix in ("上","！","!","♂","♀")}:
        nickname = remark
    explicit = [r["text"].strip()[3:].strip() for r in items
                if r["text"].strip().startswith(("昵称：","昵称:"))
                and abs(r["x"]-header_x)<.03 and ref_row["y"]<r["y"]<nick_top_v]
    if remark and len(explicit)==1 and explicit[0]:
        nickname = _clean_text(explicit[0],80)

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
            if lname and lval and 1 <= len(lname) <= 16 and lname not in LABEL_MAP and lname != "common_group_names":
                if lname not in extra and lname not in SECTION_HEADERS and lname not in ("称","昵称"):
                    extra[lname] = lval

    if not nickname:
        nickname = remark or _clean_text(extra.get("昵称", ""), 80)
    if not nickname:
        raise ValueError("未能识别联系人昵称，未做任何导入。")
    display_name = remark or nickname

    moments_section = any(r["text"].strip() == "朋友圈" and abs(r["x"] - L) <= .03 for r in items)

    phone_extracted = _clean_text(fields.get("phone", ""), 40) or None
    if not phone_extracted:
        m_phone = re.search(r"(?<!\d)(1[3-9]\d{9})(?!\d)", f"{display_name} {nickname} {remark}")
        if m_phone:
            phone_extracted = m_phone.group(1)

    names = _common_group_names(window_items, L, gap, common_groups_count) if header else []
    if names:
        extra["common_group_names"] = names
        field_evidence["common_group_names"] = {"label": "共同群聊", "value": names}
    result = dict(
        common_group_names=names,
        nickname=nickname,
        display_name=display_name,
        wechat_id=_clean_wechat_id(fields.get("wechat_id")),
        remark=remark,
        region=_clean_text(fields.get("region", ""), 80) or None,
        phone=phone_extracted,
        signature=_clean_text(fields.get("signature", ""), 200) or None,
        tags=tags,
        common_groups_count=common_groups_count,
        common_groups_text=_clean_text(cg_raw, 30) if cg_raw else None,
        added_date=added_date or None,
        moments_section=bool(moments_section),
        permission=_clean_text(fields.get("permission", ""), 80) or None,
        source_info=_clean_text(fields.get("source_info", ""), 100) or None,
        description=_clean_text(fields.get("description", ""), 200) or None,
        extra=extra,
        field_evidence=field_evidence,
        field_confidence=field_confidence,
        _avatar_geom={"header_x": header_x, "nick_top": nick_top_v, "gap":gap},
    )
    result["field_evidence"]["nickname"] = {"label": "昵称", "value": nickname_raw}
    if badge:
        result["field_evidence"]["nickname"]["badge"] = badge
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
    parsed = parse_friend_profile_observations(observations, source_name=rp.name, image_path=rp)
    sha_after = hashlib.sha256(rp.read_bytes()).hexdigest()
    if sha_before != sha_after:
        raise ValueError("图片在 OCR 过程中发生变化，请重试。")
    parsed["_image_sha256"] = sha_before
    parsed["_image_name"] = rp.name
    return parsed


def _ensure_card_columns(conn) -> None:
    """Idempotently add v2 columns to an existing contact_friend_cards table."""
    existing = {r[1] for r in conn.execute("PRAGMA table_info(contact_friend_cards)")}
    for name, ddl in COLUMN_ADDITIONS:
        if name not in existing:
            conn.execute(f"ALTER TABLE contact_friend_cards ADD COLUMN {ddl}")


def _photo_data_url(row: dict) -> str | None:
    blob = row.get("photo_blob")
    mime = row.get("photo_mime")
    if not blob or mime not in ("image/jpeg", "image/png"):
        return None
    if len(blob) > 262144:
        return None
    import base64
    return f"data:{mime};base64," + base64.b64encode(blob).decode("ascii")


def _card_public_dict(row: dict, *, include_photo: bool = True) -> dict:
    nickname = row.get("nickname") or ""
    summary = row.get("ai_summary") or ""
    pub = dict(
        card_id=row.get("card_id"), person_id=row.get("person_id"),
        name=nickname, nickname=nickname, display_name=row.get("display_name") or nickname,
        wechat_id=row.get("wechat_id"),
        remark=row.get("remark") or "",
        phone=row.get("phone") or "",
        relationship=row.get("relationship") or "",
        tags=json.loads(row.get("tags_json") or "[]"),
        memo=row.get("memo") or "",
        permission=row.get("permission") or "",
        signature=row.get("signature") or "",
        source_info=row.get("source_info") or "",
        common_groups_count=row.get("common_groups_count"),
        common_groups_text=row.get("common_groups_text"),
        region=row.get("region") or "",
        added_date=row.get("added_date") or "",
        ai_summary=summary,
        summary=summary,
        summary_meta=dict(source=row.get("summary_source") or "",
                          updated_at=row.get("summary_updated_at"),
                          basis=json.loads(row.get("summary_basis_json") or "{}")),
        has_photo=bool(row.get("photo_blob")),
        photo_mime=row.get("photo_mime"),
        photo_sha256=row.get("photo_sha256") or "",
        moments_section=bool(row.get("moments_section")),
        description=row.get("description") or "",
        extra=json.loads(row.get("extra_json") or "{}"),
        field_confidence=json.loads(row.get("confidence_json") or "{}"),
        source=dict(image_name=row.get("source_image_name"), image_sha256=row.get("source_image_sha256"),
                    kind=row.get("source_kind"), format_version=row.get("format_version"),
                    first_imported_at=row.get("imported_at"), updated_at=row.get("updated_at")),
    )
    names = pub["extra"].pop("common_group_names", [])
    pub["common_group_names"] = names if isinstance(names, list) and all(isinstance(n, str) for n in names) else []
    if include_photo:
        pub["photo_data_url"] = _photo_data_url(row)
    return pub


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


def _confirmed_owner(conn, pid):
    if not conn.execute("select 1 from sqlite_master where name='contact_link_confirmations'").fetchone():
        return pid
    row = conn.execute("""select l.primary_id from contact_links l join contact_link_confirmations c
                         on l.member_id=c.member_id and l.primary_id=c.primary_id
                         where l.member_id=?""", (pid,)).fetchone()
    return row[0] if row else pid


def _automatic_owner(conn, parsed):
    """Resolve one account or an exact unique private-chat label, never fuzzy names."""
    from . import crm, direct, group_friends, identity, identity_review, profile_advisor
    from .profile_badge import name_key
    key = identity_review.key
    account = key(parsed.get("wechat_id"))
    if not account:
        raise CardConflict("缺少微信号。")
    labels = {name_key(parsed.get(k)) for k in ("nickname","remark")} - {""}
    people = {}
    names, accounts = set(), set()
    has_wx = any(r[1]=="wechat_id" for r in conn.execute("pragma table_info(people)"))
    sql = "select id,name,wechat_id from people" if has_wx else "select id,name,null from people"
    for pid,name,wx in conn.execute(sql):
        people[pid] = (name,key(wx))
        if name_key(name) in labels:
            names.add(pid)
        if key(wx)==account:
            accounts.add(pid)
    # Conversation labels explicitly disambiguated by the user are not bare-name matches.
    if not accounts and any("〔" in name and name_key(name.split("〔",1)[0]) in labels
                            for name,_ in people.values()):
        raise CardConflict("同名联系人有区分备注，请核对。")
    manual = {}
    for name,raw in conn.execute("select person_name,fields_json from contact_enrichments"):
        try:
            fields = json.loads(raw)
        except (TypeError, ValueError):
            fields = None
        if not isinstance(fields,dict):
            if name_key(name) in labels:
                raise CardConflict("已有手动档案不可读，请核对。")
            continue
        manual[name] = key(fields.get("wechat_id"))
    accounts.update(pid for pid,(name,_) in people.items() if manual.get(name)==account)
    if any(value==account and name not in {people[pid][0] for pid in accounts}
           for name,value in manual.items()):
        raise CardConflict("微信号与已有手动档案冲突。")
    matched = names | accounts
    owners = {_confirmed_owner(conn,pid) for pid in matched}
    if len(owners)>1:
        raise CardConflict("微信号、昵称或备注对应不同联系人。")
    pid = next(iter(owners),None)
    family = identity._family(conn,pid) if pid is not None else set()
    if pid is not None:
        hidden = crm.hidden_names(conn)
        for member in family:
            name, wx = people[member]
            if (_confirmed_owner(conn,member)!=pid or name in hidden
                    or (wx and wx!=account) or (manual.get(name) and manual[name]!=account)
                    or "wechat_id" in profile_advisor.cleared_fields(conn,name)):
                raise CardConflict("已有档案的账号或关联状态不允许自动绑定。")
        if conn.execute("select 1 from contact_links where member_id=?", (pid,)).fetchone():
            raise CardConflict("原有关联尚未确认。")
        if not accounts:
            groups = group_friends.group_source_map(conn)
            if not any(owner in family and cid not in groups and name_key(title) in labels
                       for cid,owner,title in direct.visible(conn)):
                raise CardConflict("没有唯一匹配的私聊依据。")
    cards = conn.execute("select card_id,person_id,wechat_id,nickname,remark from contact_friend_cards").fetchall()
    history = identity_review.history_names(conn, [dict(card_id=r[0],wechat_id=r[2]) for r in cards])
    for cid,owner,wx,nick,remark in cards:
        if key(wx)==account:
            if owner is not None and pid is not None and owner not in family:
                raise CardConflict("原资料卡已关联其他联系人。")
            if owner is None and pid is not None and conn.execute(
                    "select 1 from contact_friend_card_events where card_id=? and changed_fields like '%manual_binding%'",
                    (cid,)).fetchone():
                raise CardConflict("保留用户手动解除的关联。")
        elif owner in family or labels.intersection({name_key(n) for n in (nick,remark,*history.get(cid,()))}):
            raise CardConflict("已有资料卡与本次微信号不同。")
    return pid


def _link_person_id(conn, parsed, *, automatic=False) -> int | None:
    if automatic:
        return _automatic_owner(conn, parsed)
    wx = parsed.get("wechat_id")
    has_wx = any(r[1] == "wechat_id" for r in conn.execute("pragma table_info(people)"))
    if wx and has_wx:
        matches = conn.execute("select id from people where lower(trim(wechat_id))=lower(trim(?))", (wx,)).fetchall()
        if matches:
            owners = {_confirmed_owner(conn, int(row[0])) for row in matches}
            if len(owners) == 1:
                return next(iter(owners))
            return None
    names = {n for n in (parsed.get("nickname"), parsed.get("remark")) if n}
    if not names:
        return None
    found = set()
    for name in names:
        for r in conn.execute("select id from people where name=?", (name,)).fetchall():
            found.add(int(r[0] if not isinstance(r, dict) else r["id"]))
    if len(found) != 1:
        return None
    pid = next(iter(found))
    if wx and has_wx and conn.execute("select wechat_id from people where id=?", (pid,)).fetchone()[0]:
        return None
    return pid


def _public_snapshot(parsed: dict) -> dict:
    return dict(
        nickname=parsed["nickname"], display_name=parsed["display_name"],
        wechat_id=parsed.get("wechat_id"), remark=parsed.get("remark") or "",
        region=parsed.get("region") or "", phone=parsed.get("phone") or "",
        permission=parsed.get("permission") or "",
        signature=parsed.get("signature") or "", tags=list(parsed.get("tags") or []),
        common_group_names=parsed.get("common_group_names", []),
        common_groups_count=parsed.get("common_groups_count"),
        common_groups_text=parsed.get("common_groups_text"),
        added_date=parsed.get("added_date") or "", moments_section=bool(parsed.get("moments_section")),
        source_info=parsed.get("source_info") or "", description=parsed.get("description") or "",
        extra=dict(parsed.get("extra") or {}),
    )


def _image_size(path: Path) -> tuple[int, int]:
    import struct
    with Path(path).open("rb") as fh:
        head = fh.read(262144)
    if len(head) >= 24 and head[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack(">II", head[16:24])
        if w > 0 and h > 0:
            return int(w), int(h)
    if len(head) >= 10 and head[:2] == b"\xff\xd8":
        off = 2
        sof = set(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
        while off + 9 < len(head):
            if head[off] != 0xFF:
                off += 1
                continue
            marker = head[off + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                off += 2
                continue
            seglen = struct.unpack(">H", head[off + 2:off + 4])[0]
            if seglen < 2:
                break
            if marker in sof:
                h, w = struct.unpack(">HH", head[off + 5:off + 9])
                if w > 0 and h > 0:
                    return int(w), int(h)
                break
            off += 2 + seglen
    if len(head) >= 10 and head[:6] in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", head[6:10])
        if w > 0 and h > 0:
            return int(w), int(h)
    if len(head) >= 26 and head[:2] == b"BM":
        w, h = struct.unpack("<ii", head[18:26])
        if w > 0 and h != 0:
            return int(w), abs(int(h))

    import subprocess, shutil
    if platform.system() != "Windows" and shutil.which("sips"):
        r = subprocess.run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
                           capture_output=True, text=True, timeout=10)
        vals = []
        for line in r.stdout.splitlines():
            if "pixelWidth:" in line or "pixelHeight:" in line:
                vals.append(int(line.split(":")[-1].strip()))
        if len(vals) >= 2 and vals[0] > 0 and vals[1] > 0:
            return vals[0], vals[1]
    raise ValueError("无法读取图片尺寸。")


AVATAR_CROP_PS1 = r"""param(
    [Parameter(Mandatory = $true)][string]$ImagePath,
    [Parameter(Mandatory = $true)][string]$OutPath,
    [Parameter(Mandatory = $true)][int]$Left,
    [Parameter(Mandatory = $true)][int]$Top,
    [Parameter(Mandatory = $true)][int]$Size,
    [Parameter(Mandatory = $true)][int]$TargetSize
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing -ErrorAction Stop
$src = [System.Drawing.Image]::FromFile($ImagePath)
try {
    if ($Left -lt 0 -or $Top -lt 0 -or $Size -le 0 -or ($Left + $Size) -gt $src.Width -or ($Top + $Size) -gt $src.Height) {
        exit 3
    }
    $dst = New-Object System.Drawing.Bitmap($TargetSize, $TargetSize)
    try {
        $g = [System.Drawing.Graphics]::FromImage($dst)
        try {
            $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
            $destRect = New-Object System.Drawing.Rectangle(0, 0, $TargetSize, $TargetSize)
            $srcRect = New-Object System.Drawing.Rectangle($Left, $Top, $Size, $Size)
            $g.DrawImage($src, $destRect, $srcRect, [System.Drawing.GraphicsUnit]::Pixel)
        } finally {
            $g.Dispose()
        }
        $dst.Save($OutPath, [System.Drawing.Imaging.ImageFormat]::Jpeg)
    } finally {
        $dst.Dispose()
    }
} finally {
    $src.Dispose()
}
exit 0
"""


def _extract_avatar_windows(path: Path, out_jpg: Path, left: int, top: int, size: int, target: int) -> bytes | None:
    from . import windows_ocr
    res = windows_ocr.run_powershell(
        AVATAR_CROP_PS1,
        ["-ImagePath", str(path), "-OutPath", str(out_jpg), "-Left", str(left), "-Top", str(top),
         "-Size", str(size), "-TargetSize", str(target)],
        timeout=30,
    )
    if res.returncode != 0 or not out_jpg.is_file():
        return None
    return out_jpg.read_bytes()


def extract_avatar_photo(image_file, geom: dict | None):
    """Crop square avatar left of header column (sips on macOS, System.Drawing on Windows)."""
    if not geom:
        return None
    import subprocess, tempfile
    try:
        path = Path(image_file)
        W, H = _image_size(path)
        header_x = float(geom["header_x"])
        nick_top = float(geom["nick_top"])
        gap = float(geom.get("gap",.05))
        S = round(.79 * gap * W)
        left = round((header_x - .20*gap) * W) - S
        top = round((1 - nick_top) * H - .09*S)
        if S < 16 or left < 0 or top < 0 or left + S > W or top + S > H:
            return None
        with tempfile.TemporaryDirectory(prefix="fc-avatar-") as td:
            out_jpg = Path(td) / "avatar.jpg"
            if platform.system() == "Windows":
                raw = _extract_avatar_windows(path, out_jpg, left, top, S, min(S, 160))
                if raw is not None and len(raw) >= 4 and raw[:3] == b"\xff\xd8\xff" and len(raw) <= 262144:
                    return raw, "image/jpeg"
                return None
            import shutil
            if not shutil.which("sips"):
                return None
            crop_png = Path(td) / "crop.png"
            subprocess.run(["sips", "-c", str(S), str(S), "--cropOffset", str(top), str(left), str(path), "--out", str(crop_png)],
                           capture_output=True, timeout=15, check=True)
            subprocess.run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "80", str(crop_png), "--out", str(out_jpg)],
                           capture_output=True, timeout=15, check=True)
            raw = out_jpg.read_bytes()
            if len(raw) >= 4 and raw[:3] == b"\xff\xd8\xff" and len(raw) <= 262144:
                return raw, "image/jpeg"
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
        return None
    return None


_CARD_COLUMNS = (
    "card_id", "dedupe_key", "person_id", "nickname", "display_name", "wechat_id", "remark",
    "region", "phone", "signature", "tags_json", "common_groups_count", "common_groups_text",
    "added_date", "moments_section", "source_info", "description",
    "relationship", "memo", "permission", "ai_summary", "summary_source", "summary_updated_at", "summary_basis_json",
    "photo_mime", "photo_sha256", "photo_blob",
    "extra_json", "evidence_json", "confidence_json", "source_image_sha256", "source_image_name",
    "source_kind", "format_version", "imported_at", "updated_at",
)


def _sync_person_wechat_id(conn, person_id: int | None, wechat_id: str | None) -> None:
    """Persist recognized wechat_id onto people.wechat_id when linked to a person."""
    if not person_id or not wechat_id:
        return
    from .store import ensure_people_wechat_id_column
    ensure_people_wechat_id_column(conn)
    from .profile_advisor import cleared_fields
    owner = conn.execute("select name from people where id=?", (person_id,)).fetchone()
    if not owner or "wechat_id" in cleared_fields(conn, owner[0]):
        return
    manual = conn.execute("select fields_json from contact_enrichments where person_name=?", (owner[0],)).fetchone()
    if manual and json.loads(manual[0]).get("wechat_id"):
        return
    conn.execute("update people set wechat_id=? where id=?", (wechat_id, int(person_id)))


def _audit_snapshot(row_d: dict) -> dict:
    pub = _card_public_dict(row_d, include_photo=False)
    pub.pop("photo_data_url", None)
    pub["summary"] = pub["ai_summary"]
    return pub


def _card_row(conn, parsed):
    wx = parsed.get("wechat_id")
    key = "wx:" + wx if wx else "nick:" + parsed["nickname"]
    row = conn.execute("select * from contact_friend_cards where dedupe_key=?", (key,)).fetchone()
    if wx:
        exact = conn.execute("select * from contact_friend_cards where lower(trim(wechat_id))=lower(trim(?))", (wx,)).fetchall()
        if len(exact) > 1:
            raise CardConflict("多个资料卡使用同一微信号，请人工核实。")
        if exact:
            row = exact[0]
    return _row_dict(row) if row is not None else None


def _review_digest(db, parsed, image_sha, row, person_id):
    state = [str(Path(db).resolve()), image_sha, _public_snapshot(parsed), person_id,
             row and row["card_id"], row and row["updated_at"]]
    return hashlib.sha256(json.dumps(state, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def preview_digest(db, parsed):
    path = Path(db).resolve()
    row = person_id = None
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("begin")
            if _tables_exist(conn):
                row = _card_row(conn, parsed)
            person_id = _link_person_id(conn, parsed)
    return _review_digest(db, parsed, parsed["_image_sha256"], row, person_id)


def _badge_patch(row, parsed, prior_changes):
    """Correct only a proven OCR suffix on the same account, never a reviewed name."""
    from .profile_badge import name_key, SUFFIX
    evidence = parsed.get("field_evidence", {})
    badge = evidence.get("nickname", {}).get("badge")
    if not badge or {"nickname","name","remark","manual_binding"} & prior_changes:
        return {}
    old = row.get("nickname") or ""
    clean = badge["clean"]
    if (not clean or old==clean or not old.startswith(clean)
            or not SUFFIX.fullmatch(old[len(clean):].strip())
            or name_key(old)!=name_key(badge["raw"])
            or not parsed.get("wechat_id") or parsed["wechat_id"].casefold()!=(row.get("wechat_id") or "").casefold()):
        return {}
    remark = row.get("remark") or ""
    patch = {"nickname":clean}
    if remark.startswith("添加备注名") and not parsed.get("remark"):
        patch["remark"] = remark = ""
    if row["display_name"] == (row.get("remark") or old):
        patch["display_name"] = remark or clean
    previous = json.loads(row["evidence_json"] or "{}")
    previous["nickname"] = evidence["nickname"]
    if "remark" in patch:
        previous["remark"] = evidence.get("remark", {})
    patch["evidence_json"] = json.dumps(previous,ensure_ascii=False)
    return patch


def import_friend_card(db, *, image_file, confirmed: bool = False, confirmation_text: str = "",
                       ocr_runner=None, photo_provider=None, expected_digest=None,
                       automatic=False, still_allowed=None) -> dict:
    """OCR a friend profile screenshot and upsert the personal card in WSA storage.

    Explicit confirmation required. Adds contact_friend_card* tables/columns only
    and never changes schema_migrations or existing table structures. Manual/AI
    fields (relationship, memo, ai_summary, permission) are preserved on OCR re-import.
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
    avatar_geom = parsed.pop("_avatar_geom", None)

    if photo_provider is not None:
        photo_res = photo_provider()
    elif ocr_runner is None:
        photo_res = extract_avatar_photo(image_file, avatar_geom)
    else:
        photo_res = None
    photo_bytes, photo_mime = (photo_res if photo_res else (None, None))
    photo_sha = hashlib.sha256(photo_bytes).hexdigest() if photo_bytes else ""

    if automatic and (not still_allowed or not still_allowed()):
        return {"cancelled": True}
    if automatic and not parsed.get("wechat_id"):
        raise CardConflict("资料卡缺少可核对的微信号。")
    if expected_digest and hashlib.sha256(Path(image_file).read_bytes()).hexdigest() != image_sha:
        raise ValueError("图片已变化，请重新预览。")
    if created_new_db:
        from . import store
        store.init_db(dbp)

    from .store import connect
    snap = _public_snapshot(parsed)
    dedupe_key = ("wx:" + parsed["wechat_id"]) if parsed.get("wechat_id") else ("nick:" + parsed["nickname"])

    with connect(dbp) as conn:
        conn.execute("begin immediate")
        try:
            for ddl in CARD_DDL:
                conn.execute(ddl)
            _ensure_card_columns(conn)
            row_d = _card_row(conn, parsed)
            stamp = _next_stamp(row_d.get("updated_at") if row_d else None)

            person_id = _link_person_id(conn, parsed, automatic=automatic)
            if expected_digest is not None and expected_digest != _review_digest(dbp, parsed, image_sha, row_d, person_id):
                raise ValueError("截图、识别结果或联系人已变化，请重新预览。")
            if row_d and row_d.get("person_id") is not None:
                if person_id and _confirmed_owner(conn, person_id) != _confirmed_owner(conn, row_d["person_id"]):
                    raise CardConflict("资料卡关联人冲突，请人工核对。")
                person_id = row_d["person_id"]
                if any(r[1] == "wechat_id" for r in conn.execute("pragma table_info(people)")):
                    linked = conn.execute("select wechat_id from people where id=?", (person_id,)).fetchone()
                    if linked and linked[0] and linked[0].strip().casefold() != (snap.get("wechat_id") or "").strip().casefold():
                        raise CardConflict("联系人微信号冲突，请人工核对。")
            if automatic and not still_allowed():
                conn.rollback()
                return {"cancelled": True}
            if row_d and (row_d.get("wechat_id") or "").strip().casefold() != (snap.get("wechat_id") or "").strip().casefold():
                raise CardConflict("资料卡微信号冲突，请人工核对。")

            tags_json = json.dumps(snap["tags"], ensure_ascii=False)
            extra_json = json.dumps(snap["extra"], ensure_ascii=False)
            evidence_json = json.dumps(parsed.get("field_evidence", {}), ensure_ascii=False)
            conf_json = json.dumps(parsed.get("field_confidence", {}), ensure_ascii=False)

            # Preserve non-OCR/manual fields on re-import; fill OCR fields only when present or placeholder explicit.
            preserved = {
                "relationship": row_d.get("relationship", "") if row_d else "",
                "memo": row_d.get("memo", "") if row_d else "",
                "ai_summary": row_d.get("ai_summary", "") if row_d else "",
                "summary_source": row_d.get("summary_source", "") if row_d else "",
                "summary_updated_at": row_d.get("summary_updated_at") if row_d else None,
                "summary_basis_json": row_d.get("summary_basis_json", "{}") if row_d else "{}",
            }
            phone_val = snap["phone"] or (row_d.get("phone") or "" if row_d else "")
            sig_val = snap["signature"] or (row_d.get("signature") or "" if row_d else "")
            src_val = snap["source_info"] or (row_d.get("source_info") or "" if row_d else "")
            reg_val = snap["region"] or (row_d.get("region") or "" if row_d else "")
            perm_val = snap["permission"] or (row_d.get("permission") or "" if row_d else "")
            if not snap["tags"] and row_d and json.loads(row_d.get("tags_json") or "[]"):
                tags_json = row_d["tags_json"]

            if row_d is None:
                card_id = "fc_" + hashlib.sha256(("fc1\x00" + dedupe_key).encode()).hexdigest()[:20]
                mapping = dict(
                    card_id=card_id, dedupe_key=dedupe_key, person_id=person_id,
                    nickname=snap["nickname"], display_name=snap["display_name"], wechat_id=snap["wechat_id"],
                    remark=snap["remark"], region=reg_val or None, phone=phone_val or None, signature=sig_val or None,
                    tags_json=tags_json, common_groups_count=snap["common_groups_count"],
                    common_groups_text=snap["common_groups_text"], added_date=snap["added_date"] or None,
                    moments_section=int(snap["moments_section"]), source_info=src_val or None, description=snap["description"] or None,
                    permission=perm_val, extra_json=extra_json, evidence_json=evidence_json, confidence_json=conf_json,
                    photo_mime=photo_mime if photo_bytes else None, photo_sha256=photo_sha, photo_blob=photo_bytes,
                    source_image_sha256=image_sha, source_image_name=image_name,
                    source_kind="wechat_friend_profile_auto" if automatic else "wechat_friend_profile_screenshot", format_version=1,
                    imported_at=stamp, updated_at=stamp,
                )
                mapping.update(preserved)
                keys = [k for k in _CARD_COLUMNS if k in mapping]
                vals = [mapping[k] for k in keys]
                conn.execute("insert into contact_friend_cards(" + ",".join(keys) + ") values(" + ",".join("?" * len(vals)) + ")", vals)
                _sync_person_wechat_id(conn, person_id, snap["wechat_id"])
                new_row = _row_dict(conn.execute("select * from contact_friend_cards where card_id=?", (card_id,)).fetchone())
                conn.execute("""insert into contact_friend_card_events
                    (card_id,changed_at,action,changed_fields,before_json,after_json,source_image_sha256)
                    values(?,?,'create',?,?,?,?)""",
                    (card_id, stamp, json.dumps(["card"], ensure_ascii=False), "{}", json.dumps(_audit_snapshot(new_row), ensure_ascii=False), image_sha))
                conn.commit()
                return dict(card_id=card_id, created=True, updated=False, changed_fields=["create"],
                            card=_card_public_dict(new_row))

            card_id = row_d["card_id"]
            before_pub = _card_public_dict(row_d, include_photo=False)
            old_photo_sha = row_d.get("photo_sha256") or ""
            eff_photo_bytes = photo_bytes if photo_bytes is not None else row_d.get("photo_blob")
            eff_photo_mime = (photo_mime if photo_bytes is not None else row_d.get("photo_mime"))
            eff_photo_sha = photo_sha if photo_bytes is not None else old_photo_sha

            mapping = dict(
                person_id=person_id or row_d.get("person_id"),
                nickname=snap["nickname"], display_name=snap["remark"] or snap["nickname"],
                wechat_id=snap["wechat_id"] or None, remark=snap["remark"], region=reg_val or None,
                phone=phone_val or None, signature=sig_val or None, tags_json=tags_json,
                common_groups_count=snap["common_groups_count"], common_groups_text=snap["common_groups_text"],
                added_date=snap["added_date"] or None, moments_section=int(snap["moments_section"]),
                source_info=src_val or None, description=snap["description"] or None,
                permission=perm_val, extra_json=extra_json, evidence_json=evidence_json, confidence_json=conf_json,
                photo_mime=eff_photo_mime, photo_sha256=eff_photo_sha, photo_blob=eff_photo_bytes,
                source_image_sha256=image_sha, source_image_name=image_name, updated_at=stamp,
            )
            if automatic:
                # Background OCR can fill blanks only. Never replace reviewed values or the avatar.
                prior_changes = set()
                for event in conn.execute(
                        "select changed_fields from contact_friend_card_events where card_id=? and action='update'",
                        (card_id,)):
                    fields = set(json.loads(event[0]))
                    # An OCR reimport may change both avatar and nickname. Manual edits
                    # cannot change the photo hash in the same update.
                    if "photo_sha256" in fields:
                        fields -= {"nickname","name","display_name"}
                    prior_changes.update(fields)
                for key in list(mapping):
                    if (key not in {"region", "phone", "signature", "source_info", "added_date", "person_id"}
                            or row_d.get(key) or key in prior_changes or not mapping[key]):
                        mapping[key] = row_d.get(key)
                corrected = _badge_patch(row_d, parsed, prior_changes)
                if corrected:
                    mapping.update(corrected)
            # A collapsed card must not erase previously observed group names.
            previous_extra = json.loads(row_d.get("extra_json") or "{}")
            prior_names = previous_extra.get("common_group_names", [])
            names = snap["common_group_names"]
            count = snap["common_groups_count"]
            if names or prior_names or (automatic and snap["common_groups_count"] is not None
                                       and row_d.get("common_groups_count") is None):
                if count is None:
                    count = row_d.get("common_groups_count")
                    mapping["common_groups_text"] = row_d.get("common_groups_text")
                if count != row_d.get("common_groups_count"):
                    prior_names = []
                merged = _merge_group_names(prior_names, names, count)
                extras = json.loads(mapping["extra_json"] or "{}")
                if merged:
                    extras["common_group_names"] = merged
                else:
                    extras.pop("common_group_names", None)
                mapping["extra_json"] = json.dumps(extras, ensure_ascii=False)
                mapping["common_groups_count"] = count
                if snap["common_groups_count"] is not None:
                    mapping["common_groups_text"] = snap["common_groups_text"]
            if automatic:
                if corrected or mapping["person_id"] != row_d.get("person_id") or mapping["extra_json"] != row_d.get("extra_json"):
                    mapping["updated_at"] = stamp
                if all(mapping[k] == row_d.get(k) for k in mapping):
                    conn.rollback()
                    return dict(card_id=card_id, created=False, updated=False, changed_fields=[], version=row_d["updated_at"])
            new_row = dict(row_d, **mapping)
            before_audit = _audit_snapshot(row_d)
            after_audit = _audit_snapshot(new_row)
            changed = sorted(k for k in set(before_audit) | set(after_audit)
                             if before_audit.get(k) != after_audit.get(k) and k not in ("summary_meta", "field_confidence", "source"))

            set_keys = [k for k in mapping if k != "updated_at"] + ["updated_at"]
            conn.execute("update contact_friend_cards set " + ",".join(f"{k}=?" for k in set_keys) + " where card_id=?",
                         [mapping[k] for k in set_keys[:-1]] + [stamp, card_id])
            if not automatic or mapping["person_id"] != row_d.get("person_id"):
                _sync_person_wechat_id(conn, mapping["person_id"], mapping["wechat_id"])

            if changed:
                conn.execute("""insert into contact_friend_card_events
                    (card_id,changed_at,action,changed_fields,before_json,after_json,source_image_sha256)
                    values(?,?,'update',?,?,?,?)""",
                    (card_id, stamp, json.dumps(changed, ensure_ascii=False),
                     json.dumps({k: before_audit.get(k) for k in changed}, ensure_ascii=False),
                     json.dumps({k: after_audit.get(k) for k in changed}, ensure_ascii=False),
                     image_sha))
            new_row = _row_dict(conn.execute("select * from contact_friend_cards where card_id=?", (card_id,)).fetchone())
            conn.commit()
            return dict(card_id=card_id, created=False, updated=bool(changed), changed_fields=changed,
                        card=_card_public_dict(new_row))
        except BaseException:
            conn.rollback()
            raise


def _normalize_tags(value) -> list[str]:
    if isinstance(value, str):
        value = re.split(r"[,，、;；\n\s]+", value)
    if not isinstance(value, list):
        raise ValueError("标签须为列表。")
    out = []
    for item in value:
        if not isinstance(item, str) or len(item.strip()) > 30:
            raise ValueError("单个标签长度不能超过 30 字。")
        t = re.sub(r"\s+", " ", item).strip()
        if any(ch in t for ch in (",", "，", "、", ";", "；")):
            raise ValueError("单个标签内请勿包含分隔符。")
        if t and t not in out:
            out.append(t)
    if len(out) > 50:
        raise ValueError("每位联系人最多 50 个标签。")
    return out


def update_friend_card(db, *, card_id, patch, expected_updated_at=None,
                       summary_source=None, summary_basis=None,
                       confirmed: bool = False, confirmation_text: str = "") -> dict:
    """Confirmed manual/AI update of friend card fields."""
    if confirmed is not True or confirmation_text != UPDATE_CONFIRM:
        raise ValueError("请先确认本次资料卡字段更新。")
    if not isinstance(card_id, str) or not 4 <= len(card_id) <= 64 or not isinstance(patch, dict):
        raise ValueError("资料卡编号或更新内容格式不正确。")
    allowed = {"name", "nickname", "wechat_id", "remark", "phone", "relationship", "tags", "memo",
               "permission", "signature", "source_info", "region", "ai_summary"}
    if set(patch) - allowed:
        raise ValueError("不支持更新的资料卡字段。")

    str_limits = {"wechat_id": 64, "remark": 80, "phone": 40, "relationship": 40, "memo": 2000, "permission": 80,
                  "signature": 200, "source_info": 120, "region": 80, "ai_summary": 2000}
    norm_patch = {}
    for k, v in patch.items():
        if k in ("name", "nickname"):
            if k == "nickname" and "name" in patch and patch["name"] != v:
                raise ValueError("name 与 nickname 不能给出不同值。")
            if not isinstance(v, str) or not v.strip() or len(v.strip()) > 80:
                raise ValueError("名字不能为空且不超过 80 字。")
            norm_patch["nickname"] = _clean_text(v, 80)
        elif k == "tags":
            norm_patch["tags"] = _normalize_tags(v)
        elif k in str_limits:
            if not isinstance(v, str) or len(v) > str_limits[k] or any(ord(ch) < 32 and ch not in "\n\r\t" for ch in v):
                raise ValueError(f"字段 {k} 格式或长度不正确。")
            norm_patch[k] = v.strip()

    if summary_source is not None and summary_source not in ("workbuddy_ai", "local_model", "manual"):
        raise ValueError("摘要来源标识无效。")
    basis_clean = {}
    if summary_basis is not None:
        if not isinstance(summary_basis, dict) or set(summary_basis) - {"message_count", "capture_ids", "note"}:
            raise ValueError("摘要依据字段格式不正确。")
        if "message_count" in summary_basis:
            mc = summary_basis["message_count"]
            if type(mc) is not int or not 0 <= mc <= 1000000:
                raise ValueError("摘要依据消息数无效。")
            basis_clean["message_count"] = mc
        if "capture_ids" in summary_basis:
            cids = summary_basis["capture_ids"]
            if not isinstance(cids, list) or len(cids) > 50 or any(type(x) is not int or x < 1 for x in cids):
                raise ValueError("摘要依据采集编号无效。")
            basis_clean["capture_ids"] = sorted(set(cids))
        if "note" in summary_basis:
            if not isinstance(summary_basis["note"], str) or len(summary_basis["note"]) > 120:
                raise ValueError("摘要依据说明过长。")
            basis_clean["note"] = summary_basis["note"]

    from .store import connect
    with connect(db) as conn:
        conn.execute("begin immediate")
        try:
            if not _tables_exist(conn):
                raise ValueError("资料库尚无朋友资料卡表。")
            _ensure_card_columns(conn)
            row = conn.execute("select * from contact_friend_cards where card_id=?", (card_id,)).fetchone()
            if not row:
                raise ValueError("未找到该朋友资料卡。")
            row_d = _row_dict(row)
            stamp = _next_stamp(row_d.get("updated_at"))
            if expected_updated_at is not None and expected_updated_at != row_d["updated_at"]:
                raise ValueError("资料卡已被其他操作更新，请刷新后重试。")

            after_row = dict(row_d)
            if "nickname" in norm_patch:
                after_row["nickname"] = norm_patch["nickname"]
            for k, v in norm_patch.items():
                if k in ("nickname",):
                    continue
                if k == "tags":
                    after_row["tags_json"] = json.dumps(v, ensure_ascii=False)
                else:
                    after_row[k] = v
            if "ai_summary" in norm_patch:
                s_val = norm_patch["ai_summary"]
                after_row["summary_source"] = (summary_source or "workbuddy_ai") if s_val else ""
                after_row["summary_updated_at"] = stamp if s_val else None
                if summary_basis is not None or not basis_clean:
                    after_row["summary_basis_json"] = json.dumps(basis_clean if s_val else {}, ensure_ascii=False)
            elif summary_basis is not None:
                after_row["summary_basis_json"] = json.dumps(basis_clean, ensure_ascii=False)

            if "remark" in norm_patch or "nickname" in norm_patch:
                after_row["display_name"] = after_row.get("remark") or after_row["nickname"]

            before_pub = _card_public_dict(row_d, include_photo=False)
            after_pub = _card_public_dict(after_row, include_photo=False)
            cmp_keys = sorted((set(before_pub) | set(after_pub)) - {"source", "field_confidence", "summary_meta"})
            changed = sorted(k for k in cmp_keys if before_pub.get(k) != after_pub.get(k))
            if summary_basis is not None and after_row["summary_basis_json"] != row_d["summary_basis_json"]:
                changed.append("summary_basis")

            if changed:
                upd_keys = ("nickname", "display_name", "wechat_id", "remark", "phone", "relationship", "tags_json", "memo",
                            "permission", "signature", "source_info", "region", "ai_summary", "summary_source",
                            "summary_updated_at", "summary_basis_json")
                vals = [after_row[k] for k in upd_keys] + [stamp, card_id]
                conn.execute("update contact_friend_cards set " + ",".join(f"{k}=?" for k in upd_keys) +
                             ", updated_at=? where card_id=?", vals)
                if "wechat_id" in changed:
                    _sync_person_wechat_id(conn, after_row.get("person_id"), after_row.get("wechat_id"))
                conn.execute("""insert into contact_friend_card_events
                    (card_id,changed_at,action,changed_fields,before_json,after_json,source_image_sha256)
                    values(?,?,'update',?,?,?,?)""",
                    (card_id, stamp, json.dumps(changed, ensure_ascii=False),
                     json.dumps({k: before_pub.get(k) for k in changed if k in before_pub}, ensure_ascii=False),
                     json.dumps({k: after_pub.get(k) for k in changed if k in after_pub}, ensure_ascii=False),
                     row_d.get("source_image_sha256") or ""))
                conn.commit()
            else:
                conn.commit()

            final_row = _row_dict(conn.execute("select * from contact_friend_cards where card_id=?", (card_id,)).fetchone())
            return dict(card_id=card_id, updated=bool(changed), changed_fields=changed,
                        card=_card_public_dict(final_row, include_photo=True))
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
                hay = " ".join([pub["nickname"], pub["display_name"], pub["remark"], pub["wechat_id"] or "", pub["region"] or "", " ".join(pub["tags"]),
                                " ".join(pub["common_group_names"])]).casefold()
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


def match_friend_cards_to_contacts(cards: list[dict], contacts_info: list[dict]) -> dict[str, str]:
    """Return {card_id: contact_name} for confirmed/unambiguous 1-to-1 assignments only.

    A card with explicit person_id binds only to the group containing that person
    identity. Unbound cards match by name/remark aliases, and must have exactly one
    matching contact AND that contact must have exactly one candidate card;
    ambiguous cards are never auto-attached to multiple people.
    """
    # Prefer an unambiguous account ID over a changed display name. Never guess
    # between two contacts or cards sharing an identifier.
    by_wx = {}
    for info in contacts_info or ():
        key = (info.get("wechat_id") or "").strip().casefold()
        if key:
            by_wx.setdefault(key, set()).add(info["name"])
    card_to_contacts: dict[str, set[str]] = {}
    contact_to_cards: dict[str, set[str]] = {}
    for c in cards or ():
        cid = c.get("card_id")
        if not cid:
            continue
        aliases = {v.strip() for v in (c.get("name"), c.get("nickname"), c.get("display_name"), c.get("remark"))
                   if isinstance(v, str) and v.strip()}
        pid = c.get("person_id")
        wx = (c.get("wechat_id") or "").strip().casefold()
        for info in contacts_info or ():
            gname = info.get("name")
            if not gname or info.get("id_conflict"):
                continue
            other = (info.get("wechat_id") or "").strip().casefold()
            if pid is None and (c.get("source") or {}).get("kind") == "wechat_friend_profile_auto" and not (wx and wx == other):
                continue
            if wx and other and wx != other:
                continue
            if pid is None and wx in by_wx and (len(by_wx[wx])!=1 or gname not in by_wx[wx]):
                continue
            if pid is not None:
                ok = (pid in info.get("person_ids", set())) or (pid in info.get("resolved_person_ids", set()))
            else:
                cal = {str(x).strip() for x in (info.get("remark") or "", gname) if str(x or "").strip()}
                cal.update(info.get("source_chats", ()))
                ok = bool((wx and wx == other) or (aliases and (cal & aliases)))
            if ok:
                card_to_contacts.setdefault(cid, set()).add(gname)
                contact_to_cards.setdefault(gname, set()).add(cid)
    out: dict[str, str] = {}
    for cid, names in card_to_contacts.items():
        if len(names) != 1:
            continue
        gname = next(iter(names))
        if len(contact_to_cards.get(gname, ())) == 1:
            out[cid] = gname
    return out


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
