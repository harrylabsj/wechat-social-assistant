"""Derived, rebuildable search documents. Capture ownership stays authoritative."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import re
import sqlite3
import unicodedata

from .layout import UNASSIGNED, history_messages, split_window, uncertain_window
from .observations import OCRObservation

CODES = re.compile(r"(验证码|校验码|动态码|短信码|一次性密码)([^\d\n]{0,12})\d{4,8}(?!\d)")


def display(value):
    return CODES.sub(r"\1\2〔已遮盖〕", value or "")


def key(value):
    return "".join(unicodedata.normalize("NFKC", value).casefold().split())


def history_time(stamp):
    """Full timestamps from the history window are local wall times."""
    try:
        return datetime(*map(int, re.findall(r"\d+", stamp))).astimezone().isoformat(timespec="seconds")
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def install(conn):
    # Called inside the schema migration transaction. Do not use executescript
    # here: it would commit changes before the backfill succeeds.
    conn.execute("""create table library_documents(
        id integer primary key, capture_id integer not null references captures(id) on delete cascade,
        slot integer not null, zone text not null, title text not null, body text not null,
        message_at text, speaker text not null, stamp text not null, occurrence integer not null,
        reviewed integer not null, terms text not null, unique(capture_id,slot))""")
    conn.execute("create index library_zone_time on library_documents(zone, message_at, capture_id)")
    conn.execute("create index library_month on captures(substr(captured_at,1,7))")
    conn.execute("create index library_history on library_documents(capture_id) where stamp!=''")
    conn.execute("create index library_event on library_documents(zone,julianday(message_at) desc,capture_id desc,slot)")
    conn.execute("""create view message_records as
        select d.capture_id,d.slot,c.person_id as owner_id,coalesce(l.primary_id,c.person_id) as contact_id,
               c.captured_at,d.message_at,d.speaker,d.body,d.reviewed,d.occurrence,d.stamp
        from library_documents d join captures c on c.id=d.capture_id
        left join contact_links l on l.member_id=c.person_id where d.zone='消息'""")
    _install_fts(conn)
    conn.execute("""update relation_events set occurred_at=(
        select message_at from message_times where capture_id=relation_events.capture_id)
        where status='candidate' and capture_id in (select capture_id from message_times)""")
    # A legacy writer may change raw evidence without using this API. Fall
    # back to the original projection until the affected capture is rebuilt.
    conn.execute("""create table library_dirty(
        capture_id integer primary key references captures(id) on delete cascade)""")
    for action, ref in (("insert", "new"), ("update", "new"), ("delete", "old")):
        conn.execute(f"""create trigger library_observation_{action} after {action} on ocr_observations
            when exists(select 1 from captures where id={ref}.capture_id)
            begin insert or ignore into library_dirty values({ref}.capture_id); end""")
    rebuild(conn)


def _install_fts(conn):
    try:
        conn.execute("create virtual table library_fts using fts5(terms, tokenize='trigram case_sensitive 1')")
    except sqlite3.OperationalError as exc:
        if "no such module" not in str(exc) and "tokenizer" not in str(exc):
            raise
    else:
        conn.execute("""create trigger library_add after insert on library_documents
            when new.terms != '' begin
            insert into library_fts(rowid,terms) values(new.id,new.terms); end""")
        conn.execute("""create trigger library_remove after delete on library_documents
            when old.terms != '' begin
            delete from library_fts where rowid=old.id; end""")


def rebuild(conn):
    conn.execute("delete from library_documents")
    count = 0
    for row in conn.execute("select id from captures order by id"):
        refresh(conn, row[0], new=True, sync_tasks=False)
        count += 1
    return count


def refresh(conn, capture_id, *, new=False, sync_tasks=True):
    """Replace only this capture's derived rows inside the caller's write transaction."""
    row = conn.execute("""select p.name,c.clean_text,c.corrected_text,c.source,m.message_at
            from captures c join people p on p.id=c.person_id
            left join message_times m on m.capture_id=c.id where c.id=?""", (capture_id,)).fetchone()
    if not new:
        conn.execute("delete from library_documents where capture_id=?", (capture_id,))
    conn.execute("delete from library_dirty where capture_id=?", (capture_id,))
    if row is None:
        return
    owner, clean, corrected, source, manual_time = row
    pending = source.startswith("pending:")
    body = corrected if corrected is not None else clean
    edits, speakers = {}, {}
    reviewed = corrected is not None
    boxes = []
    if not pending and not source.startswith("verified:"):
        for r in conn.execute("""select o.text,o.confidence,o.bbox_x,o.bbox_y,o.bbox_width,o.bbox_height,
                o.source,o.sequence,o.role,o.subrole,r.status,r.corrected_text,r.corrected_speaker
                from ocr_observations o left join ocr_reviews r on r.observation_id=o.id
                where o.capture_id=? order by o.sequence""", (capture_id,)):
            if r[10]:
                reviewed = True
                if r[10] in ("rejected", "corrected"):
                    edits[r[7]] = (r[11] or "") if r[10] == "corrected" else ""
            if r[10] == "corrected" and r[12]:
                speakers[r[7]] = r[12]
            if r[2] is not None:
                boxes.append(OCRObservation(*r[:7], sequence=r[7], role=r[8], subrole=r[9]))
    layout = split_window(boxes)
    title = sidebar = ""
    if not reviewed:
        if layout:
            title = layout.title if owner in UNASSIGNED else ""
            body = layout.transcript
            sidebar = "\n".join(o.text for o in layout.sidebar)
        elif uncertain_window(boxes):
            pending = True
        elif owner == "微信会话列表":
            sidebar, body = body, ""
    documents = []

    def add(zone, text, when=None, speaker="", stamp="", occurrence=0):
        rendered = f"{speaker} · {stamp}\n{text}" if stamp else text
        terms = key(display(rendered))
        if title and zone in ("正文", "消息"):
            terms += "\n" + key(display(title))
        documents.append((capture_id, len(documents), zone, title, text, when, speaker,
                          stamp, occurrence, int(reviewed), terms))

    if pending:
        # No mixed OCR in the index. Only the explicit pending view reads it.
        add("待确认", "")
    else:
        if body:
            add("正文", body, manual_time)
            if manual_time:
                add("消息", body, manual_time)
            elif layout and layout.history:
                seen = Counter()
                for stamp, speaker, text in history_messages(layout, edits, speakers):
                    when = history_time(stamp)
                    if when:
                        seen[when, speaker, text] += 1
                        add("消息", text, when, speaker, stamp, seen[when, speaker, text])
        if sidebar:
            add("左栏", sidebar)
    conn.executemany("""insert into library_documents
        (capture_id,slot,zone,title,body,message_at,speaker,stamp,occurrence,reviewed,terms)
        values(?,?,?,?,?,?,?,?,?,?,?)""", documents)
    if sync_tasks:
        from .speech_time import record
        record(conn,capture_id,manual_time,documents,layout,reviewed)
        from .commitments import sync
        sync(conn, capture_id)


def _matching_owners(conn, query):
    """Resolve notes and reversible links at query time, without reindexing messages."""
    import json
    people = {}
    targets = {}
    for pid, name, aliases, notes, fields, target in conn.execute("""
        select p.id,p.name,p.aliases_json,p.notes,e.fields_json,l.primary_id
        from people p left join contact_enrichments e on e.person_name=p.name
        left join contact_links l on l.member_id=p.id"""):
        try:
            extra = " ".join(map(str, json.loads(fields).values())) if fields else ""
        except (ValueError, AttributeError):
            extra = ""
        people[pid] = key(display(" ".join((name, aliases or "", notes or "", extra))))
        if target:
            targets[pid] = target
    hits = {pid for pid, words in people.items() if query in words}
    return hits | {pid for pid, target in targets.items() if target in hits}


def page(conn, *, zone, query, month, sort_time, limit, offset):
    """Query one read transaction. Rank overlapping screenshots before pagination."""
    tables = {r[0] for r in conn.execute("select name from sqlite_master where type='table'")}
    if "library_documents" not in tables or conn.execute("select 1 from library_dirty limit 1").fetchone():
        return None
    params = {}
    where = ["d.zone in ('正文','左栏')"] if not zone else ["d.zone=:zone"]
    params["zone"] = zone
    if month:
        where.append("substr(c.captured_at,1,7)=:month")
        params["month"] = month
    engine = "sqlite"
    if query:
        params["q"] = query
        owners = _matching_owners(conn, query) if zone != "左栏" else set()
        if len(query) >= 3 and "\x00" not in query and "library_fts" in tables:
            params["phrase"] = '"' + query.replace('"', '""') + '"'
            engine = "fts5"
            hits = "select rowid from library_fts where library_fts match :phrase"
        else:
            hits = "select id from library_documents where instr(terms,:q)>0"
        if owners:
            # Only numeric IDs obtained from SQLite are interpolated.
            ids = ",".join(str(int(pid)) for pid in owners)
            hits += f""" union select s.id from captures a join library_documents s on s.capture_id=a.id
                        where a.person_id in ({ids}) and s.zone!='左栏'"""
        # MATCH supplies candidate rowids. Do not scan the entire zone index.
        where[0] = where[0].replace("d.zone", "+d.zone")
        where.append(f"d.id in ({hits})")
    sql = f"""select d.id as doc, c.captured_at as at, c.id as capture, d.slot,d.zone,
                    d.reviewed,d.message_at,d.speaker,d.stamp,d.body,d.occurrence,
                    p.name as owner,p.id as owner_id,coalesce(l.primary_id,0) as target_id,
                    coalesce(t.name,nullif(d.title,''),p.name) as name
              from library_documents d join captures c on c.id=d.capture_id
              join people p on p.id=c.person_id left join contact_links l on l.member_id=p.id
              left join people t on t.id=l.primary_id
              where {" and ".join(where)}"""
    overlap = zone == "消息" and conn.execute("select 1 from library_documents where stamp!='' limit 1").fetchone()
    if overlap:
        # Manual --distinct records never collapse. Repeated identical messages
        # in the same screenshot retain separate occurrence numbers.
        sql = f"""select * from (select *,row_number() over (
                  partition by case when stamp='' then doc end,owner_id,name,message_at,speaker,body,occurrence
                  order by at desc,capture desc,slot) as n from ({sql})) where n=1"""
    order = ("julianday(message_at) desc," if sort_time else "") + "at desc,capture desc,slot"
    if not query and not month and not overlap:
        total = conn.execute(f"select count(*) from library_documents d where {where[0]}", params).fetchone()[0]
    else:
        total = conn.execute(f"select count(*) from ({sql})", params).fetchone()[0]
    rows = conn.execute(f"select * from ({sql}) order by {order} limit :lim offset :start",
                        dict(params, lim=limit, start=offset)).fetchall()
    count = conn.execute("select count(*) from captures").fetchone()[0]
    months = [r[0] for r in conn.execute("select distinct substr(captured_at,1,7) from captures")]
    waiting = conn.execute("select count(*) from library_documents where zone='待确认'").fetchone()[0]
    return rows, total, count, months, waiting, engine
