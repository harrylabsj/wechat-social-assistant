"""Direct conversation policy. Decide from header evidence before reading the body."""
from contextvars import ContextVar
from contextlib import closing
import re
import sqlite3
import unicodedata

from .layout import clean_title, UNASSIGNED
from .observations import OCRObservation

ACTIVE = ContextVar("direct_only", default=False)
SYSTEM = {"文件传输助手", "公众号", "服务号", "微信团队", "微信支付", "折叠的群聊", "服务通知",
          "订阅号", "订阅号消息", "公众号消息", "通讯录", "朋友圈", "收藏", "设置", "视频号",
          "搜索", "搜索结果", "聊天记录", "切换账号", "进入微信", "登录", "小程序", "群发助手",
          "filetransfer", "wechat", "contacts", "settings", "subscriptions", "账号"}


def acceptable(name):
    if not isinstance(name, str) or not clean_title(name):
        return False
    t = "".join(unicodedata.normalize("NFKC", name).split()).casefold()
    return (name not in UNASSIGNED and t not in SYSTEM and not t.isdigit()
            and not re.search(r"群|[（(\[【]\d+|\d+[人位)）\]】]|聊天室|聊天记录|公众号|订阅号|groupchat", t))


def group_header(rows):
    # Vision can split "标题", "（", "１２", "）" into separate observations.
    text = "".join(r.text for r in sorted((r for r in rows if r.bbox), key=lambda r:r.bbox_x)
                   if r.bbox and 0.0 <= r.bbox_x < .96 and r.bbox_y >= .94 and not search_anchor(r))
    text = "".join(unicodedata.normalize("NFKC", text).split())
    return bool(re.search(r"\(\d+\)|群聊|群公告|群成员", text))


_GROUP_AT = re.compile(r"(?:^|[\s，。！？、；：(\[（【])@(?![A-Za-z0-9._-]+\.[A-Za-z]{2,})[\u4e00-\u9fffA-Za-z0-9_-]{2,24}")
_TIME_LINE = re.compile(r"^(?:昨天|前天|今天|星期[一二三四五六日天]|周[一二三四五六日天]|\d{1,2}月\d{1,2}日|\d{4}[年/-]\d{1,2}[月/-]\d{1,2}|\d{1,2}[:：]\d{2}|上午|下午|凌晨|晚上)+$")


def body_looks_like_group(title_text, rows, *, pane_left: float | None = None):
    """Detect unmistakable group-chat cues in body OCR when header count was missed."""
    norm_title = "".join(unicodedata.normalize("NFKC", title_text or "").split()).casefold()
    pane_w = max(0.2, 1.0 - pane_left) if pane_left is not None else None
    left_rows = []
    for r in rows:
        text = (r.text or "").strip()
        if not text:
            continue
        if _GROUP_AT.search(text):
            return True
        if r.bbox:
            if pane_left is not None and pane_w is not None:
                rel_x = (r.bbox_x - pane_left) / pane_w
                if -0.01 <= rel_x <= 0.35:
                    left_rows.append(r)
            elif r.bbox_x <= .45:
                left_rows.append(r)

    # In 1-on-1 chats WeChat never renders sender nicknames above left bubbles.
    # Detect distinct short sender-label lines aligned just above left bubbles.
    left_rows.sort(key=lambda r: -r.bbox_y)
    nicknames = []
    for idx, r in enumerate(left_rows):
        text = " ".join(unicodedata.normalize("NFKC", r.text).split())
        if not 1 <= len(text) <= 16 or _TIME_LINE.fullmatch(text):
            continue
        if re.search(r"[。！？!?，,；;：:…]", text):
            continue
        max_nick_w = 0.35 * pane_w if pane_w is not None else 0.22
        if r.bbox_height > .022 or r.bbox_width > max_nick_w:
            continue
        # Must sit directly above a following left-aligned bubble row.
        has_bubble_below = False
        for nxt in left_rows[idx + 1:]:
            dy = r.bbox_y - nxt.bbox_y
            if dy < .014:
                continue
            if dy > .13 or (pane_left is not None and dy > 2.7 * nxt.bbox_height):
                break
            # A name belongs to the very next line; do not search through
            # other messages or cross a centered separator.
            if pane_left is not None and any(
                    a.bbox and nxt.bbox_y < a.bbox_y < r.bbox_y
                    and _TIME_LINE.fullmatch(a.text.strip()) for a in rows):
                break
            # Require a smaller sender label or a visible indent. Ordinary
            # consecutive lines in a private bubble share the same left edge.
            dx = nxt.bbox_x - r.bbox_x
            if (-.006 <= dx <= .025 and nxt.bbox_height >= r.bbox_height
                    and (r.bbox_height <= .82 * nxt.bbox_height or dx >= .005)):
                has_bubble_below = True
            break
        if has_bubble_below:
            key = text.casefold()
            if key != norm_title:
                nicknames.append(key)
    return len(set(nicknames)) >= 2


def search_anchor(row):
    return (row.bbox and row.bbox_x < .65 and row.bbox_y >= .94
            and ("搜索" in row.text or row.text.lower().endswith("search")))


def _right_header(rows):
    """Only native right-panel passes vote. Never infer a name from sidebar text."""
    from dataclasses import replace
    scans = {}
    for row in rows:
        label, _, left = row.source.partition("@")
        try:
            boundary = float(left)
        except ValueError:
            return None, "missing_divider"
        if not row.bbox or not 0.0 <= boundary <= .80 or row.bbox_x < boundary-.001:
            return None, "missing_divider"
        scans.setdefault(label, []).append(row)
    votes = {}
    for label, lines in scans.items():
        lines.sort(key=lambda r:r.bbox_x)
        text = "".join(unicodedata.normalize("NFKC", r.text) for r in lines)
        if re.search(r"\(\d+\)|群聊|群公告|群成员", "".join(text.split())):
            return None, "group"
        left = float(lines[0].source.partition("@")[2])
        pane_w = max(0.2, 1.0 - left)
        # Keep toolbar glyphs out of the name, while a count anywhere still vetoes it.
        # Use right-pane relative margin so ultra-wide and narrow windows behave identically.
        near = [r for r in lines if (r.bbox_x - left) / pane_w < .18]
        if not near:
            continue
        first = near[0]
        if re.search(r"[()（）群]|\d+[人位]|聊天记录", first.text):
            return None, "ambiguous_marker"
        name = clean_title(first.text)
        if not name:
            continue
        if not acceptable(name):
            return None, "system"
        if any(re.search(r"[()（）群]|\d+[人位]", r.text)
               and r.bbox_x < first.bbox_x + first.bbox_width + max(.04, .08 * pane_w) for r in lines[1:]):
            return None, "ambiguous_marker"
        if len(near) > 1 and any(clean_title(r.text) for r in near[1:]):
            continue
        key = "".join(unicodedata.normalize("NFKC", name).casefold().split())
        votes.setdefault(key, {})[label] = first
    if not votes:
        return None, "missing_title"
    ranked = sorted(votes.values(), key=len, reverse=True)
    winner = ranked[0]
    if len(winner) < 2 or not ({"right-wide","right-title","right-strip","right-widezoom"} & winner.keys()):
        return None, "no_wide_match"
    if any(len(v) == len(winner) or any((r.confidence or 0) >= .7 for r in v.values()) for v in ranked[1:]):
        return None, "conflicting_title"
    has_confidence = any(r.confidence is not None for r in winner.values())
    if has_confidence:
        best = max(winner.values(), key=lambda r: (r.confidence or 0, len(r.text)))
        if (best.confidence or 0) < .3:
            return None, "weak_title"
    else:
        # Engines without per-line confidence (e.g. Windows WinRT OcrEngine) rely on
        # multi-pass vote consensus plus horizontal bbox stability near the pane edge.
        xs = [r.bbox_x for r in winner.values() if r.bbox]
        if len(xs) < 2 or (max(xs) - min(xs)) > .05:
            return None, "weak_title"
        best = max(winner.values(), key=lambda r: (len(r.text), -(r.bbox_x or 0)))
    name = " ".join(unicodedata.normalize("NFKC", clean_title(best.text)).split())
    return replace(best, source="vision-right-validated", text=name), "consensus"


def resolve_header(rows):
    """Group evidence always vetoes the frame, even from a weaker pass."""
    from dataclasses import replace
    panel = [r for r in rows if r.source.startswith("right-")]
    if panel:
        return _right_header(panel)
    verified = [r for r in rows if r.source=="vision-right-validated" and r.bbox]
    if verified:
        if len(verified) != 1 or not acceptable(verified[0].text):
            return None, "ambiguous_title"
        return verified[0], "validated"
    top = [r for r in rows if r.bbox and r.bbox_y >= .94]
    if not top:
        return None, "empty_header"
    scans = {}
    for row in top:
        scans.setdefault(row.source, []).append(row)
    if any(group_header(part) for part in scans.values()) or group_header(top):
        return None, "group"
    # The original full-width pass must see the title area. A narrow crop
    # alone cannot rule out a count suffix on a long group name.
    native = any(k.startswith(("vision-wide", "vision-title", "vision-focus", "vision-strip")) for k in scans if any(not search_anchor(r) for r in scans[k]))
    search_rows = [r for r in top if search_anchor(r)]
    min_title_x = max((r.bbox_x + r.bbox_width for r in search_rows), default=0.0)
    candidates = []
    uncertain = []
    for row in top:
        if not 0.0 <= row.bbox_x < .96 or search_anchor(row):
            continue
        if re.search(r"[()（）群]|\d+[人位]|聊天记录", row.text):
            if not native or (row.confidence or 0) >= .5 or re.search(r"群|聊天记录|\d+[人位]", row.text):
                return None, "ambiguous_marker"
            uncertain.append(row)
            continue
        if not min_title_x <= row.bbox_x <= .82 or not clean_title(row.text):
            continue
        if not acceptable(row.text):
            return None, "system"
        candidates.append(row)
    if not candidates:
        return None, "ambiguous_marker" if uncertain else "missing_title"
    # Detached overlays are not conversation titles. Never ignore a nearby
    # second candidate or use a later candidate to rescue a weak first one.
    left = min(r.bbox_x for r in candidates)
    cluster = [r for r in candidates if r.bbox_x-left <= .018]
    edge = max(r.bbox_x+r.bbox_width for r in cluster)
    if any(r not in cluster and (not native or r.bbox_x-edge < .06) for r in candidates):
        return None, "ambiguous_title"
    for weak in uncertain:
        # An isolated tooltip can look like a lone bracket in the narrow strip.
        # Require two independently matching non-numeric readings at its position.
        corroborating = {}
        for other in top:
            if (abs(other.bbox_x-weak.bbox_x)<.012 and (other.confidence or 0) >= .7
                    and other.bbox_y > max(r.bbox_y for r in cluster) + .007
                    and other.text.isalpha() and len(other.text)>1):
                corroborating.setdefault(other.text, set()).add(other.source)
        if weak.bbox_x-edge < .06 or not any(len(v)>=2 for v in corroborating.values()):
            return None, "ambiguous_marker"
    search = any(search_anchor(r) for r in top)
    if not native:
        if len(cluster) != 1:
            return None, "ambiguous_title"
        best = cluster[0]
        if best.source == "vision-direct-validated":
            return best, "validated"
        if not search:
            return None, "missing_search"
        return (best, "single") if (best.confidence or 0) >= .7 else (None, "weak_title")
    matches = {}
    for row in cluster:
        key = unicodedata.normalize("NFKC", clean_title(row.text)).casefold()
        matches.setdefault(key, {})[row.source] = row
    votes = max(matches.values(), key=len)
    best = max(votes.values(), key=lambda r:r.confidence or 0)
    if any(r not in votes.values() and (r.confidence or 0) >= .7 for r in cluster):
        return None, "conflicting_title"
    wide = any(k.startswith(("vision-wide", "vision-strip")) for k in votes)
    if not wide:
        return None, "no_wide_match"
    if not search and not (len(votes) >= 2 and any(k.endswith("-layout") for k in votes)):
        return None, "missing_search"
    confidence = best.confidence or 0
    if confidence < .7 and not (len(votes) >= 2 and confidence >= .5):
        return None, "weak_title"
    return replace(best, source="vision-direct-validated"), "consensus" if len(votes)>1 else "single"


def header(rows):
    return resolve_header(rows)[0]


def visible(conn, *, delta=False):
    """Read only names and top-bar observations to classify legacy rows."""
    excluded = set()
    if conn.execute("select count(*) from main.sqlite_master where type='table' and name in "
                    "('workspace_events','capture_group_sources')").fetchone()[0] == 2:
        excluded = {r[0] for r in conn.execute("""
            select w.capture_id from main.workspace_events w
            join main.capture_group_sources g on g.capture_id=w.capture_id
            where w.value_json='true' and w.id in (
                select max(id) from main.workspace_events
                where kind='group_exclude' group by capture_id
            )
        """)}
    only = " and capture_id in (select cid from directory_delta)" if delta else ""
    titles = {}
    for cid, text, conf, x, y, w, h, origin in conn.execute("""
            select capture_id,text,confidence,bbox_x,bbox_y,bbox_width,bbox_height,source
            from main.ocr_observations where (bbox_y>=.94 or source='vision-right-validated') and bbox_x is not null""" + only):
        titles.setdefault(cid, []).append(OCRObservation(text,conf,x,y,w,h,origin))
    subset = " where c.id in (select cid from directory_delta)" if delta else ""
    for cid, owner, name, source in conn.execute("""
            select c.id,p.id,p.name,c.source from main.captures c join main.people p on p.id=c.person_id""" + subset):
        if cid in excluded or source.startswith("pending:"):
            continue
        if group_header([r for r in titles.get(cid, []) if r.source != "vision-right-body"]) or (name not in UNASSIGNED and not acceptable(name)):
            continue
        if source in ("manual", "dashboard-text") or (source == "ocr" and cid not in titles and
                not conn.execute("select 1 from main.ocr_observations where capture_id=? and bbox_x is not null limit 1", (cid,)).fetchone()):
            if acceptable(name):
                yield cid, owner, name
            continue
        top = header(titles.get(cid, []))
        if top and (name in UNASSIGNED or name == clean_title(top.text)):
            yield cid, owner, clean_title(top.text)


def connect(*args, **kwargs):
    """Scoped views on read-only connections; no change to the original database."""
    conn = sqlite3.connect(*args, **kwargs)
    if not ACTIVE.get():
        return conn
    try:
        conn.execute("pragma trusted_schema=off")
        conn.execute("pragma temp_store=memory")
        conn.execute("pragma mmap_size=268435456")
        conn.execute("begin")
        conn.execute("create temp table allowed(cid integer primary key,owner integer,title text)")
        from . import directory_index
        if directory_index.valid(conn):
            conn.execute("insert into allowed select cid,owner,title from main.directory_scope")
            if conn.execute("select 1 from directory_delta").fetchone():
                conn.executemany("insert into allowed values(?,?,?)", visible(conn, delta=True))
        else:
            conn.executemany("insert into allowed values(?,?,?)", visible(conn))
        # Freeze a positive list. Do not let older sidebar labels, corrected private
        # screen previews, or group-derived tasks leak through a secondary query.
        tables = {r[0] for r in conn.execute("select name from main.sqlite_master where type='table'")}
        for table, where in {
            "captures": "id in (select cid from allowed)",
            "library_documents": "capture_id in (select cid from allowed) and zone!='左栏'",
            "ocr_observations": "capture_id in (select cid from allowed)",
            "capture_bubble_layouts": "capture_id in (select cid from allowed)",
            "commitment_sources": "capture_id in (select cid from allowed)",
            "commitments": "id in (select task_id from commitment_sources) and owner_id in (select owner from allowed)",
            "contact_memories": "owner_id in (select owner from allowed) and (capture_id is null or capture_id in (select cid from allowed))",
            "relationship_jobs": "owner_id in (select owner from allowed)",
            "outreach_drafts": "person_name in (select title from allowed)",
            "contact_links": "member_id in (select owner from allowed) and primary_id in (select owner from allowed)",
        }.items():
            if table in tables:
                conn.execute(f"create temp view {table} as select * from main.{table} where {where}")
        conn.commit()
        return conn
    except BaseException:
        conn.close()
        raise


def guard(db, op, data):
    for k in ("name","person_name","assignee_name"):
        if data.get(k) and not acceptable(data[k]):
            raise ValueError("仅支持已识别的一对一私聊。")
    if op in ("get_reminder","probe","local_model_status","add_transcript") or not db.is_file():
        return
    if not any(k in data for k in ("name","person_name","job_id","capture_id","task_id","draft_id","memory_id")):
        return
    with closing(connect(db.as_uri()+"?mode=ro",uri=True)) as c:
        for key in ("name","person_name"):
            if data.get(key) and not c.execute("select 1 from allowed where title=?",(data[key],)).fetchone():
                raise ValueError("没有匹配的私聊证据。")
        for k, table in (("task_id","commitments"),("capture_id","captures"),("job_id","relationship_jobs"),
                         ("memory_id","contact_memories"),("draft_id","outreach_drafts")):
            if k in data and data[k] is not None and (type(data[k]) is not int or not c.execute(
                    f"select 1 from {table} where id=?", (data[k],)).fetchone()):
                raise ValueError("当前记录不在私聊范围内。")
