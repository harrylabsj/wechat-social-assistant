"""Optional derived index. Only the writer populates it, never dashboard reads."""
from collections import defaultdict
from contextlib import closing
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3

from . import direct, store

VERSION = "frames-3141-edge"


def _digest(value):
    return hashlib.sha256(json.dumps(value, separators=(",",":"), ensure_ascii=False).encode()).hexdigest()


def _meta(conn):
    # Compare the complete scoped input set before reusing the calibration.
    # Observation and layout edits invalidate their rows via triggers below.
    return [tuple(r) for r in conn.execute("""
        select c.id,c.person_id,p.name,c.captured_at,c.source,a.title
        from captures c join people p on p.id=c.person_id join allowed a on a.cid=c.id
        where c.source in ('watch','workbuddy-watch','ocr','reprocess') and c.corrected_text is null
        and exists(select 1 from ocr_observations o where o.capture_id=c.id and o.bbox_x is not null)
        and not exists(select 1 from library_dirty where capture_id=c.id)
        and not exists(select 1 from library_documents d where d.capture_id=c.id
                       and (d.zone in ('消息','待确认') or d.reviewed=1))
        order by julianday(c.captured_at),c.id""")]


def _scope(conn, meta):
    links = []
    if conn.execute("select 1 from sqlite_master where name='contact_link_confirmations'").fetchone():
        links = [tuple(x) for x in conn.execute("""select l.member_id,l.primary_id,p.name
            from contact_links l join contact_link_confirmations v using(member_id,primary_id)
            join people p on p.id=l.primary_id order by 1,2""")]
    return _digest([VERSION,meta,links])


def _schema(c):
    c.execute("""create table if not exists parsed_frames(
        capture_id integer primary key references captures(id) on delete cascade,
        signature text not null, payload text not null, stream_key text not null)""")
    c.execute("""create table if not exists frame_terms(
        term text not null,capture_id integer not null references parsed_frames(capture_id)
        on delete cascade, primary key(term,capture_id)) without rowid""")
    c.execute("create index if not exists frame_terms_capture on frame_terms(capture_id)")
    c.execute("create table if not exists frame_generation(id integer primary key, signature text not null)")
    for table in ("ocr_observations","capture_bubble_layouts"):
        for op, refs in (("insert","new.capture_id"),("delete","old.capture_id"),
                         ("update","old.capture_id,new.capture_id")):
            c.execute(f"""create trigger if not exists invalidate_{table}_{op} after {op} on {table}
                begin delete from parsed_frames where capture_id in ({refs}); end""")


def _exists(conn):
    if not direct.ACTIVE.get() or not conn.execute("select 1 from sqlite_temp_master where name='allowed'").fetchone():
        return False
    return conn.execute(
        "select 1 from sqlite_master where type='table' and name='frame_generation'").fetchone()


def _pack(frame):
    cid,owner,name,at,batch = frame
    return json.dumps([owner,name,at.isoformat(),[vars(b) for b in batch]],ensure_ascii=False,separators=(",",":"))


def _unpack(cid, payload):
    from .timeline import Bubble
    owner,name,stamp,batch = json.loads(payload)
    for b in batch:
        for key in ("slots","position","anchor"):
            if b[key] is not None:
                b[key] = tuple(b[key])
    return cid,tuple(owner),name,datetime.fromisoformat(stamp),[Bubble(**b) for b in batch]


def cached(conn):
    if not _exists(conn):
        return None
    generation = conn.execute("select signature from frame_generation where id=1").fetchone()
    if not generation:
        return None
    meta = _meta(conn)
    if generation[0] != _scope(conn,meta):
        return None
    rows = dict(conn.execute("select capture_id,payload from parsed_frames join allowed on cid=capture_id"))
    if not all(row[0] in rows for row in meta):
        return None
    try:
        return [_unpack(row[0],rows[row[0]]) for row in meta]
    except (KeyError,TypeError,ValueError):
        return None


def _grams(text):
    return {text[i:i+2] for i in range(len(text)-1)}


def candidates(conn, key, groups):
    """Use a bigram as a prefilter only. The caller rechecks the full substring."""
    frames = cached(conn) if len(key)>=2 else None
    if frames is None:
        return None
    matched = {r[0] for r in conn.execute("select capture_id from frame_terms where term=?", (key[:2],))}
    owners = {owner for cid,owner,*_ in frames if cid in matched or cid in groups}
    return [f for f in frames if f[1] in owners]


def refresh(db, *, cancel=None):
    from . import directory_index
    try:
        result = _refresh_frames(db, cancel)
    except sqlite3.OperationalError:
        if cancel is None or not cancel.is_set():
            raise
        return dict(indexed=0,changed=0,retry=True)
    if not result.get("retry"):
        if (cancel is not None and cancel.is_set()) or directory_index.rebuild(db, cancel=cancel) is False:
            result["retry"] = True
    return result


def _refresh_frames(db, cancel=None):
    """Recompute changed frames only. Never upgrade or create the source database."""
    from . import timeline
    path = Path(db).resolve()
    if not path.is_file():
        raise ValueError("资料库尚未初始化。")
    token = direct.ACTIVE.set(True)
    try:
        with closing(direct.connect(path.as_uri()+"?mode=ro",uri=True)) as reader:
            if cancel is not None:
                reader.set_progress_handler(cancel.is_set, 5000)
            version = reader.execute("pragma data_version").fetchone()[0]
            reader.execute("begin")
            if not reader.execute("select 1 from sqlite_master where name='capture_bubble_layouts'").fetchone():
                return dict(indexed=0,changed=0)
            meta = _meta(reader)
            generation = _scope(reader,meta)
            old = {}
            streams = {}
            if _exists(reader):
                if cached(reader) is not None:
                    return dict(indexed=len(meta),changed=0,complete=True)
                streams = dict(reader.execute("select capture_id,stream_key from parsed_frames join allowed on cid=capture_id"))
                old = {cid:(sig,payload) for cid,sig,payload in reader.execute(
                    "select capture_id,signature,payload from parsed_frames join allowed on cid=capture_id")}
            fresh = {}
            frames = list(timeline.frames(reader, build=(old,fresh)))
            # Frames relying on transient disk images cannot be reused after an image changes.
            complete = len(meta)==len(fresh)
            changed = {cid for cid in fresh if old.get(cid)!=fresh[cid]}
            rows = {}
            # A scroll, deletion or identity change can alter neighbouring bubbles.
            # Replay the affected conversation in order, never an isolated new frame.
            keys = {}
            if complete:
                sequences = defaultdict(list)
                for cid,owner,*_ in frames:
                    sequences[owner].append((cid,fresh[cid][0]))
                for sequence in sequences.values():
                    digest = _digest(sequence)
                    if any(streams.get(i)!=digest for i,_ in sequence):
                        keys.update((i,digest) for i,_ in sequence)
                for msg in timeline.reconstruct(reader, prepared=(f for f in frames if f[0] in keys)):
                    body = timeline.filter_file_fragment_lines(msg["body"])
                    terms = rows.setdefault(msg["capture_id"],set())
                    for value in (body,msg["name"],msg["speaker"]):
                        terms.update(_grams(timeline.normalized(value)))
            # Discard staged results if a source writer committed during the build.
            reader.commit()
            with store.connect(path) as writer:
                if cancel is not None:
                    writer.set_progress_handler(cancel.is_set, 5000)
                writer.execute("begin immediate")
                if reader.execute("pragma data_version").fetchone()[0] != version:
                    return dict(indexed=0,changed=0,retry=True)
                _schema(writer)
                for (cid,) in writer.execute("select capture_id from parsed_frames").fetchall():
                    if cid not in fresh or cid in changed:
                        writer.execute("delete from parsed_frames where capture_id=?",(cid,))
                writer.executemany("insert into parsed_frames values(?,?,?,?)",((i,*fresh[i],"") for i in changed))
                writer.execute("delete from frame_generation")
                if complete:
                    writer.executemany("update parsed_frames set stream_key=? where capture_id=?",
                                       ((v,k) for k,v in keys.items()))
                    for cid in keys:
                        terms = rows.get(cid,set())
                        existing = {r[0] for r in writer.execute("select term from frame_terms where capture_id=?",(cid,))}
                        if existing!=terms:
                            writer.execute("delete from frame_terms where capture_id=?",(cid,))
                            writer.executemany("insert into frame_terms values(?,?)",((t,cid) for t in terms))
                    writer.execute("insert into frame_generation values(1,?)",(generation,))
                return dict(indexed=len(fresh),changed=len(changed),complete=complete)
    finally:
        direct.ACTIVE.reset(token)
