"""Direct-contact memory: explicit facts, unverified excerpts and confirmed actions."""
from __future__ import annotations

from contextlib import closing
from datetime import date
import hashlib
import json
from pathlib import Path
import sqlite3
from . import direct

from .layout import UNASSIGNED
from .privacy import redact_payload
from .profiles import is_group_chat_name
from .timefmt import parse_datetime

CATEGORIES = {"background":"认识背景", "preference":"沟通偏好", "progress":"合作进展", "next":"下次交流", "other":"其他"}
CONFIRM = "update contact memory"


def install(conn):
    conn.execute("""create table if not exists contact_memories(
        id integer primary key autoincrement, owner_id integer not null references people(id) on delete cascade,
        category text not null, content text not null, expires_on text,
        capture_id integer references captures(id) on delete cascade, evidence_key text,
        archived integer not null default 0,revision integer not null default 0,
        created_at text not null,updated_at text not null)""")
    conn.execute("create index if not exists memory_owner on contact_memories(owner_id,archived)")


def _person(conn, name):
    if not isinstance(name,str) or not name.strip() or name in UNASSIGNED or is_group_chat_name(name):
        raise ValueError("请选择具体的私聊联系人。")
    row = conn.execute("""select p.id,coalesce(l.primary_id,p.id) as contact_id from people p
                        left join contact_links l on l.member_id=p.id where p.name=?""",(name,)).fetchone()
    if not row:
        raise ValueError("找不到该联系人，请核对完整名称和区分备注。")
    from . import crm
    hidden = crm.hidden_names(conn)
    if hidden:
        names = {r[0] for r in conn.execute("""select p.name from people p
                    left join contact_links l on l.member_id=p.id
                    where coalesce(l.primary_id,p.id)=?""", (row["contact_id"],))} | {name}
        if names & hidden:
            raise ValueError("该联系人已隐藏，不再参与专家操作；如需恢复可在对话中取消隐藏。")
    return row


def _key(row):
    return hashlib.sha256(row["body"].encode()).hexdigest()


def _evidence(conn, cid, owner_id):
    return conn.execute("""select d.body,c.captured_at from captures c join library_documents d
        on c.id=d.capture_id and d.zone='正文' where c.id=? and c.person_id=?
        and not exists(select 1 from library_dirty where capture_id=c.id)""",(cid,owner_id)).fetchone()


def _check(conn):
    if not conn.execute("select 1 from sqlite_master where type='table' and name='contact_memories'").fetchone():
        raise ValueError("请先通过 upgrade-copy 创建 v1.8 资料库副本。")


def card(db, name):
    path = Path(db).resolve()
    if not path.is_file():
        raise ValueError("主库尚未建立。")
    with closing(direct.connect(path.as_uri()+"?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("pragma trusted_schema=off")
        conn.execute("pragma query_only=on")
        conn.execute("begin")
        _check(conn)
        primary = _person(conn,name)["contact_id"]
        members = conn.execute("""select p.id,p.name,p.last_interaction_at,e.fields_json,e.source
             from people p left join contact_links l on l.member_id=p.id
             left join contact_enrichments e on e.person_name=p.name
             where coalesce(l.primary_id,p.id)=? order by p.id=? desc,p.id""",(primary,primary)).fetchall()
        if is_group_chat_name(members[0]["name"]):
            raise ValueError("群资料不能作为个人长期记忆。")
        owners = {r["id"]:r["name"] for r in members if r["name"] not in UNASSIGNED and not is_group_chat_name(r["name"])}
        ids = ",".join(str(int(i)) for i in owners)
        meta, clocks = [], []
        for row in members:
            if row["id"] not in owners:
                continue
            try:
                if row["last_interaction_at"]:
                    clocks.append(parse_datetime(row["last_interaction_at"]))
                fields = json.loads(row["fields_json"] or "{}")
                fields = {k:fields[k] for k in ("category","tags","company","role","context","notes","next_followup")
                          if isinstance(fields,dict) and fields.get(k)}
                if fields:
                    meta.append(dict(owner=row["name"],source=row["source"],fields=fields))
            except (ValueError,TypeError):
                continue
        facts, inactive = [], []
        for row in conn.execute(f"select * from contact_memories where owner_id in ({ids}) order by updated_at desc,id desc"):
            fact = dict(row)
            fact["owner"] = owners[row["owner_id"]]
            stored = fact.pop("evidence_key")
            state = "confirmed"
            if row["capture_id"] is not None:
                evidence = _evidence(conn,row["capture_id"],row["owner_id"])
                if not evidence or _key(evidence)!=stored:
                    state = "changed"
                else:
                    fact["excerpt"] = evidence["body"][:180]
            if row["archived"]:
                state = "archived"
            elif state == "confirmed" and row["expires_on"] and row["expires_on"] < date.today().isoformat():
                state = "expired"
            fact["state"] = state
            (facts if state=="confirmed" else inactive).append(fact)
        recent = []
        for row in conn.execute(f"""select c.id as capture_id,p.name as owner,c.captured_at,
                d.message_at,d.speaker,d.body,d.zone
            from library_documents d join captures c on c.id=d.capture_id join people p on p.id=c.person_id
            where p.id in ({ids}) and (d.zone='消息' or (d.zone='正文' and not exists(
                select 1 from library_documents m where m.capture_id=c.id and m.zone='消息')))
            and not exists(select 1 from library_dirty where capture_id=c.id)
            order by julianday(coalesce(d.message_at,c.captured_at)) desc,c.id desc,d.slot limit 8"""):
            recent.append(dict(capture_id=row["capture_id"],owner=row["owner"],at=row["captured_at"],
                               message_at=row["message_at"],speaker=row["speaker"],excerpt=row["body"][:180]))
        tasks = [dict(r) for r in conn.execute(f"""select t.id,p.name as owner,t.actor,t.due,t.title,
             (select max(capture_id) from commitment_sources where task_id=t.id) as capture_id
             from commitments t join people p on p.id=t.owner_id where t.owner_id in ({ids}) and t.status='open'
             order by t.due is null,t.due,t.id""")]
        blocked = bool(conn.execute(f"""select 1 from contact_feedback f join people p on p.name=f.person_name
                    where p.id in ({ids}) and f.action='do_not_contact' limit 1""").fetchone())
        suggestion = None
        if not blocked:
            if tasks:
                suggestion = "优先核对待办进展：" + tasks[0]["title"]
            else:
                suggestion = next((r["content"] for r in facts if r["category"]=="next"),None)
        return redact_payload(dict(name=owners[primary],members=list(owners.values()),profile=meta,
            last_interaction_at=max(clocks).isoformat() if clocks else None,confirmed=facts,
            inactive=inactive,recent=recent,open_tasks=tasks,do_not_contact=blocked,suggestion=suggestion))


def update(db, *, name, action, confirmed=False, confirmation_text="", category=None, content=None,
           expires_on=None, capture_id=None, memory_id=None, revision=None):
    from .store import connect, now_iso
    if confirmed is not True or confirmation_text != CONFIRM:
        raise ValueError("请明确确认本次长期记忆修改。")
    if not Path(db).is_file() or action not in ("add","archive","restore","remove","edit"):
        raise ValueError("无效的记忆操作或资料库。")
    if action in ("add","edit"):
        if not isinstance(category,str) or category not in CATEGORIES or not isinstance(content,str) or not 1 <= len(content.strip()) <= 500:
            raise ValueError("请选择分类并填写 1 至 500 字的内容。")
        if expires_on not in (None,""):
            if not isinstance(expires_on,str) or date.fromisoformat(expires_on).isoformat()!=expires_on:
                raise ValueError("有效期格式为 YYYY-MM-DD。")
    if action != "add" and capture_id is not None:
        raise ValueError("不能改绑原始证据。")
    if action not in ("add","edit") and any(v is not None for v in (category, content, expires_on)):
        raise ValueError("该操作不能同时修改记忆内容。")
    with connect(db) as conn:
        conn.execute("begin immediate")
        _check(conn)
        owner = _person(conn,name)["id"]
        now = now_iso()
        if action == "add":
            key = None
            if capture_id is not None:
                if type(capture_id) is not int:
                    raise ValueError("采集编号无效。")
                evidence = _evidence(conn,capture_id,owner)
                if not evidence:
                    raise ValueError("证据不属于此联系人或尚未核对。")
                key = _key(evidence)
            memory_id = conn.execute("""insert into contact_memories
               (owner_id,category,content,expires_on,capture_id,evidence_key,created_at,updated_at)
               values(?,?,?,?,?,?,?,?)""",(owner,category,content.strip(),expires_on or None,capture_id,key,now,now)).lastrowid
        else:
            if type(memory_id) is not int or type(revision) is not int:
                raise ValueError("需要记忆编号和最新版本。")
            row = conn.execute("select * from contact_memories where id=? and owner_id=? and revision=?",
                               (memory_id,owner,revision)).fetchone()
            if not row:
                raise ValueError("记忆已更改或归属不匹配，请刷新。")
            if action == "remove":
                conn.execute("delete from contact_memories where id=?", (memory_id,))
            elif action == "edit":
                conn.execute("""update contact_memories set category=?,content=?,expires_on=?,
                    revision=revision+1,updated_at=? where id=?""",
                    (category,content.strip(),expires_on or None,now,memory_id))
            else:
                conn.execute("update contact_memories set archived=?,revision=revision+1,updated_at=? where id=?",
                             (int(action=="archive"),now,memory_id))
        return dict(id=memory_id,action=action)


def dispatch(db, payload):
    if set(payload) == {"name"}:
        return card(db, payload["name"])
    allowed = {"name","action","confirmed","confirmation_text","category","content","expires_on",
               "capture_id","memory_id","revision"}
    if set(payload)-allowed or not {"name","action"} <= set(payload):
        raise ValueError("长期记忆参数无效。")
    return update(db, **payload)
