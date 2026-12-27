"""Derived desktop indexes. Only the authorized refresh operation may write them."""
from contextlib import closing
from array import array
from collections import defaultdict
import re
import sys
import zlib
from pathlib import Path
import sqlite3

from . import direct, store, timeline, crm, group_friends

VERSION = 6
COMPACT_AFTER = 256


_RUN = re.compile(r"[一-鿿]{4,}|[0-9]{4,}")


def _quadgrams(text):
    for run in _RUN.findall(text):
        for i in range(len(run)-3):
            yield run[i:i+4]


def large(conn):
    return (conn.execute("select 1 from people limit 1 offset 999").fetchone() is not None or
            conn.execute("select 1 from library_documents where zone='消息' limit 1 offset 49999").fetchone() is not None)


def valid(c):
    if not c.execute("select 1 from sqlite_master where name='directory_generation'").fetchone():
        return False
    if not c.execute("select 1 from directory_generation where version=?", (_version(c),)).fetchone():
        return False
    # Profile edits do not affect postings unless visibility changes.
    if c.execute("select 1 from directory_profile_dirty").fetchone():
        return crm.hidden_names(c) == {r[0] for r in c.execute("select name from directory_hidden")}
    return True


def needs_rebuild(c):
    return not valid(c) or c.execute(
        "select 1 from directory_delta limit 1 offset ?", (COMPACT_AFTER - 1,)).fetchone() is not None


def _version(c):
    return VERSION*2**32 + c.execute("pragma main.schema_version").fetchone()[0]


def install(c):
    c.execute("create index if not exists wsa_sources on captures(source,id)")
    c.execute("create index if not exists wsa_capture_scope on captures(id,person_id,source,captured_at)")
    c.execute("create index if not exists wsa_zone_capture on library_documents(capture_id,zone,slot)")
    c.execute("create index if not exists wsa_body on library_documents(capture_id) where zone='正文' and trim(body)!=''")
    c.execute("create table if not exists directory_generation(version integer primary key)")
    c.execute("""create table if not exists directory_search(
        ordinal integer primary key, doc integer unique not null references library_documents(id) on delete cascade,
        words blob not null)""")
    c.execute("""create table if not exists directory_terms(
        token text primary key, hits integer not null, postings blob not null) without rowid""")
    c.execute("""create table if not exists directory_scope(
        cid integer primary key references captures(id) on delete cascade, owner integer not null,title text not null)""")
    c.execute("""create table if not exists directory_roster(
        cid integer primary key references captures(id) on delete cascade,title text,captured_at text,source text,
        owner text,person_id integer,display_name text,resolved_person_id integer,link_member_id integer,
        link_primary_id integer,interaction_at text,exact_message_at text,preview text)""")
    tables={r[0] for r in c.execute("select name from sqlite_master where type='table'")}
    c.execute("create table if not exists directory_delta(cid integer primary key references captures(id) on delete cascade)")
    c.execute("create table if not exists directory_profile_dirty(id integer primary key)")
    c.execute("create table if not exists directory_hidden(name text primary key)")
    children = {"ocr_observations","library_documents","library_dirty","workspace_events",
                "capture_group_sources","message_times","capture_interactions"}
    for table in sorted((children | {"captures","people","contact_enrichments","contact_links",
                                     "contact_link_confirmations"}) & tables):
        for op in ("insert","delete","update"):
            name = f"directory_dirty_{table}_{op}"
            c.execute(f"drop trigger if exists {name}")
            condition = "exists(select 1 from directory_generation)"
            action = "delete from directory_generation"
            if table == "captures" and op == "insert":
                action = "insert into directory_delta values(new.id)"
                # A previously invisible link endpoint can change other display names.
                if "contact_links" in tables:
                    action += "; delete from directory_generation where exists(select 1 from contact_links where primary_id=new.person_id or member_id=new.person_id)"
            elif table in children or table == "captures":
                field = "id" if table == "captures" else "capture_id"
                refs = {"insert":["new"],"delete":["old"],"update":["new","old"]}[op]
                checks = [f"{ref}.{field} not in (select cid from directory_delta)" for ref in refs]
                condition += " and (" + " or ".join(checks) + ")"
            elif table == "people":
                if op == "insert":
                    continue
                if op == "update":
                    condition += " and (old.name is not new.name or old.id is not new.id)"
            elif table == "contact_enrichments":
                action = "insert into directory_profile_dirty select 1 where not exists(select 1 from directory_profile_dirty)"
            c.execute(f"create trigger {name} after {op} on {table} when {condition} begin {action}; end")


def _interruptible(conn, cancel):
    if cancel is not None:
        conn.set_progress_handler(cancel.is_set, 5000)


def rebuild(db, *, cancel=None):
    try:
        return _rebuild(db, cancel)
    except sqlite3.OperationalError:
        if cancel is None or not cancel.is_set():
            raise
        return False


def _rebuild(db, cancel):
    """Build in a separate staging database. Publish only after a stable reader generation."""
    path=Path(db).resolve()
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as check:
        if not large(check) or not needs_rebuild(check):
            return
    with store.connect(path) as writer:
        _interruptible(writer, cancel)
        # Do not invalidate a usable generation while compacting its delta.
        if not valid(writer):
            writer.execute("begin immediate")
            install(writer)
        writer.commit()
        writer.execute("pragma temp_store=file")
        writer.execute("create temp table staged(doc integer,words blob)")
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as reader:
            _interruptible(reader, cancel)
            version=reader.execute("pragma data_version").fetchone()[0]
            reader.execute("begin")
            allowed=list(direct.visible(reader))
            scope={cid:title for cid,_,title in allowed}
            hidden=crm.hidden_names(reader)
            groups=group_friends.group_source_map(reader)
            dirty={r[0] for r in reader.execute("select capture_id from library_dirty")}
            from .privacy import redact_text
            previews={}
            has_overlays=reader.execute("select 1 from sqlite_master where name='workspace_events'").fetchone()
            edited={r[0] for r in reader.execute("select distinct capture_id from workspace_events")} if has_overlays else set()
            postings=defaultdict(lambda:array("I"))
            def documents():
                rank=0
                for doc,cid,body,speaker in reader.execute("""
                    select d.id,d.capture_id,d.body,d.speaker from library_documents d
                    join captures c on c.id=d.capture_id where d.zone='消息'
                    order by coalesce(nullif(d.message_at,''),c.captured_at) desc,c.id desc,d.slot"""):
                    if cancel is not None and cancel.is_set():
                        raise sqlite3.OperationalError("index cancelled")
                    name=scope.get(cid)
                    if not name or name in hidden or cid in dirty:
                        continue
                    text=timeline.filter_file_fragment_lines(body)
                    if timeline.is_file_bubble_body(text):
                        continue
                    if cid not in previews and cid not in edited and cid not in groups and text:
                        previews[cid]=redact_text(text)[:160]
                    words="\0".join(timeline.normalized(x) for x in (text,name,speaker,groups.get(cid) or ""))
                    rank+=1
                    # A posting refers only to a sorted document ordinal, never a person.
                    grams=set(words)
                    grams.update(words[j:j+2] for j in range(len(words)-1))
                    grams.update(_quadgrams(words))
                    for token in grams:
                        if "\0" not in token:
                            postings[token].append(rank)
                    yield doc,words.encode()
            writer.executemany("insert into staged values(?,?)",documents())
            writer.commit()
            # Only qualified, non-pending records. Never read sidebar documents.
            records=[]
            links={i:(j,n) for i,j,n in reader.execute("""select l.member_id,l.primary_id,p.name
                    from contact_links l join people p on p.id=l.primary_id""")}
            owners={i for _,i,_ in allowed}
            for cid,owner,stamp,source,pname,interaction,exact in reader.execute("""
                select c.id,c.person_id,c.captured_at,c.source,p.name,i.interaction_at,m.message_at
                from captures c join people p on c.person_id=p.id
                left join capture_interactions i on i.capture_id=c.id
                left join message_times m on m.capture_id=c.id
                where exists(select 1 from library_documents d where d.capture_id=c.id and d.zone='正文' and trim(d.body)!='')
                and not exists(select 1 from library_documents x where x.capture_id=c.id and x.zone='待确认')
                and (c.source in ('manual','dashboard-text') or exists(
                    select 1 from ocr_observations o where o.capture_id=c.id and (o.bbox_y>=.94 or o.source='vision-right-validated')))"""):
                if cid not in scope or cid in dirty:
                    continue
                linked=owner in links and links[owner][0] in owners
                target,display=links[owner] if linked else (owner,scope[cid])
                records.append((cid,scope[cid],stamp,source,pname,owner,display,target,
                                owner if linked else None,target if linked else None,interaction,exact,previews.get(cid,"")))
            reader.commit()
            writer.execute("begin immediate")
            if reader.execute("pragma data_version").fetchone()[0]!=version:
                return False
            writer.execute("delete from directory_delta")
            writer.execute("delete from directory_profile_dirty")
            writer.execute("delete from directory_hidden")
            writer.executemany("insert into directory_hidden values(?)", ((name,) for name in hidden))
            writer.execute("delete from directory_terms")
            writer.executemany("insert into directory_terms values(?,?,?)",
                ((key,len(values),_encode(values)) for key,values in postings.items()))
            writer.execute("delete from directory_search")
            writer.execute("delete from directory_roster")
            writer.executemany("insert into directory_roster values(?,?,?,?,?,?,?,?,?,?,?,?,?)",records)
            writer.execute("delete from directory_scope")
            writer.executemany("insert into directory_scope values(?,?,?)",allowed)
            writer.execute("insert into directory_search(doc,words) select doc,words from staged order by rowid")
            writer.execute("delete from directory_generation")
            writer.execute("insert into directory_generation values(?)",(_version(writer),))


def _encode(values):
    if sys.byteorder!="little":
        values.byteswap()
    return zlib.compress(values.tobytes(),1)


def _decode(blob,size):
    values=array("I")
    if type(size) is not int or not 0<size<=100_000_000:
        raise ValueError("Invalid posting count")
    decoder=zlib.decompressobj()
    raw=decoder.decompress(blob,size*values.itemsize+1)
    if not decoder.eof or len(raw)!=size*values.itemsize:
        raise ValueError("Invalid posting size")
    values.frombytes(raw)
    if sys.byteorder!="little":
        values.byteswap()
    return values


def delta_previews(c):
    """Use the same exclusions and redaction as a full roster rebuild."""
    from .privacy import redact_text
    groups = group_friends.group_source_map(c)
    edited = set()
    if c.execute("select 1 from sqlite_master where name='workspace_events'").fetchone():
        edited = {r[0] for r in c.execute(
            "select capture_id from workspace_events where capture_id in (select cid from directory_delta)")}
    previews = {}
    for cid,body in c.execute("""
            select x.cid,d.body from directory_delta x cross join allowed a on a.cid=x.cid
            cross join main.captures c on c.id=x.cid
            cross join main.library_documents d on d.capture_id=x.cid and d.zone='消息'
            where not exists(select 1 from library_dirty where capture_id=x.cid)
            order by coalesce(nullif(d.message_at,''),c.captured_at) desc,c.id desc,d.slot"""):
        if cid in edited or cid in groups or cid in previews:
            continue
        text = timeline.filter_file_fragment_lines(body)
        if text and not timeline.is_file_bubble_body(text):
            previews[cid] = redact_text(text)[:160]
    return previews


def find(c,key,limit,offset=0):
    if not key or "\0" in key or not valid(c):
        return None
    if not c.execute("select 1 from directory_delta").fetchone():
        return _base_find(c, key, limit, offset)
    # The appended rows can have historical timestamps. Merge a bounded base
    # window rather than assuming they precede every indexed result.
    hidden = crm.hidden_names(c)
    groups = group_friends.group_source_map(c)
    extra = []
    for doc,cid,body,name,speaker,stamp,slot in c.execute("""
            select d.id,a.cid,d.body,a.title,d.speaker,coalesce(nullif(d.message_at,''),c.captured_at),d.slot
            from directory_delta x cross join allowed a on a.cid=x.cid cross join main.captures c on c.id=x.cid
            cross join main.library_documents d on d.capture_id=x.cid and d.zone='消息'
            where not exists(select 1 from library_dirty where capture_id=x.cid)"""):
        if name in hidden:
            continue
        text = timeline.filter_file_fragment_lines(body)
        if not timeline.is_file_bubble_body(text) and any(
                key in timeline.normalized(v) for v in (text,name,speaker,groups.get(cid) or "")):
            extra.append((stamp,cid,-slot,doc))
    if not extra:
        return _base_find(c,key,limit,offset)
    added = len(extra)
    begin = max(0, offset-added)
    base = _base_find(c,key,offset+limit-begin,begin)
    if base is None:
        return None
    ids,total = base
    if ids:
        marks = ",".join(map(str,ids))
        extra.extend(tuple(r) for r in c.execute(f"""
            select coalesce(nullif(d.message_at,''),c.captured_at),c.id,-d.slot,d.id
            from main.library_documents d join main.captures c on c.id=d.capture_id where d.id in ({marks})"""))
    extra.sort(reverse=True)
    return [r[3] for r in extra[offset-begin:offset-begin+limit]],total+added


def _base_find(c,key,limit,offset):
    tokens={key} if len(key)<=2 else {key[i:i+2] for i in range(len(key)-1)}
    tokens.update(_quadgrams(key))
    candidates=[]
    for term in tokens:
        row=c.execute("select hits from directory_terms where token=?",(term,)).fetchone()
        if not row:
            return [],0
        candidates.append((row[0],term))
    size,shortest=min(candidates,key=lambda pair:(pair[0],-len(pair[1])))
    if shortest==key or size<=15000:
        blob=c.execute("select postings from directory_terms where token=?",(shortest,)).fetchone()[0]
        try:
            ranks=_decode(blob,size)
        except (ValueError,zlib.error,TypeError):
            return None
        if shortest==key:
            ranks=ranks[offset:offset+limit]
        if not ranks:
            return [],size
        marks=",".join(map(str,ranks))
        hits=[r[0] for r in c.execute(
            f"select doc from directory_search where ordinal in ({marks}) and instr(words,?) order by ordinal",
            (key.encode(),))]
        if shortest==key:
            return hits,size
        return hits[offset:offset+limit],len(hits)
    # A long phrase made only of common bigrams can be cheaper to scan linearly.
    args=(key.encode(),limit+1,offset)
    rows=list(c.execute("""select ordinal,doc from directory_search
                         where instr(words,?) order by ordinal limit ? offset ?""",args))
    if not rows and offset:
        return [],c.execute("select count(*) from directory_search where instr(words,?)",(args[0],)).fetchone()[0]
    count=offset+len(rows)
    if len(rows)>limit:
        count+=c.execute("select count(*) from directory_search where ordinal>? and instr(words,?)",
                         (rows[-1][0],args[0])).fetchone()[0]
    return [row[1] for row in rows[:limit]], count
