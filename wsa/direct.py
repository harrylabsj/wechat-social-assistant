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
          "filetransfer", "wechat", "contacts", "settings", "subscriptions"}


def acceptable(name):
    if not isinstance(name, str) or not clean_title(name):
        return False
    t = "".join(unicodedata.normalize("NFKC", name).split()).casefold()
    return (name not in UNASSIGNED and t not in SYSTEM and not t.isdigit()
            and not re.search(r"群|[（(\[【]\d+|\d+[人位)）\]】]|聊天室|聊天记录|公众号|订阅号|groupchat", t))


def group_header(rows):
    # Vision can split "标题", "（", "１２", "）" into separate observations.
    text = "".join(r.text for r in sorted((r for r in rows if r.bbox), key=lambda r:r.bbox_x)
                   if r.bbox and .16 <= r.bbox_x < .94 and r.bbox_y >= .94)
    text = "".join(unicodedata.normalize("NFKC", text).split())
    return bool(re.search(r"\(\d+\)|群聊|群公告|群成员", text))


def header(rows):
    """A regular Mac chat must have search and one unambiguous, high-confidence title."""
    top = [r for r in rows if r.bbox and r.bbox_y >= .94]
    if group_header(top):
        return None
    if not any(r.bbox_x < .2 and ("搜索" in r.text or r.text.lower().endswith("search")) for r in top):
        return None
    candidates = []
    for r in top:
        if not .16 <= r.bbox_x < .88 or "搜索" in r.text:
            continue
        if re.search(r"[()（）群]|\d+[人位]|聊天记录", r.text):
            return None
        if not clean_title(r.text):
            continue
        if not acceptable(r.text) or not .19 <= r.bbox_x <= .46 or (r.confidence or 0) < .7:
            return None
        candidates.append(r)
    return candidates[0] if len(candidates) == 1 else None


def visible(conn):
    """Read only names and top-bar observations to classify legacy rows."""
    titles = {}
    for cid, text, conf, x, y, w, h in conn.execute("""
            select capture_id,text,confidence,bbox_x,bbox_y,bbox_width,bbox_height
            from main.ocr_observations where bbox_y>=.94 and bbox_x is not null"""):
        titles.setdefault(cid, []).append(OCRObservation(text,conf,x,y,w,h))
    for cid, owner, name, source in conn.execute("""
            select c.id,p.id,p.name,c.source from main.captures c join main.people p on p.id=c.person_id"""):
        if source.startswith("pending:"):
            continue
        if group_header(titles.get(cid, [])) or (name not in UNASSIGNED and not acceptable(name)):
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
        conn.execute("begin")
        conn.execute("create temp table allowed(cid integer primary key,owner integer,title text)")
        conn.executemany("insert into allowed values(?,?,?)", visible(conn))
        # Freeze a positive list. Do not let older sidebar labels, corrected private
        # screen previews, or group-derived tasks leak through a secondary query.
        tables = {r[0] for r in conn.execute("select name from main.sqlite_master where type='table'")}
        for table, where in {
            "captures": "id in (select cid from allowed)",
            "library_documents": "capture_id in (select cid from allowed) and zone!='左栏'",
            "ocr_observations": "capture_id in (select cid from allowed)",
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
