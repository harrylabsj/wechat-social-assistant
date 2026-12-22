"""Cooperative local draft queue. Agent labels are routing identities, not a security sandbox."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, date
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from . import direct

from . import local_model
from .commitments import OBJECTS, _completion_hint
from .layout import UNASSIGNED
from .memory_cards import _evidence, _key
from .outreach import _insert_draft
from .privacy import redact_payload
from .profiles import is_group_chat_name
from .store import connect, init_db, now_iso
from .timefmt import parse_datetime

CONFIRM = "change relationship handoff"
TONES = {"concise": "简洁自然", "warm": "温和友好", "formal": "正式礼貌"}
STEPS = {
    "claim": ("assignee", ("assigned",), "claimed"),
    "submit": ("assignee", ("claimed",), "submitted"),
    "return": ("requester", ("submitted",), "assigned"),
    "accept": ("requester", ("submitted",), "accepted"),
    "cancel": ("requester", ("assigned","claimed","submitted"), "cancelled"),
}


def identity(value):
    if not isinstance(value,str) or not re.fullmatch("[a-z][a-z0-9_-]{0,47}",value):
        raise ValueError("Agent 标识须以小写字母开头，只包含小写字母、数字、短横线或下划线。")
    return value


def _read(db):
    path=Path(db).resolve()
    if not path.is_file():
        raise ValueError("尚未创建主库。")
    conn=direct.connect(path.as_uri()+"?mode=ro",uri=True,timeout=3)
    conn.row_factory=sqlite3.Row
    conn.execute("pragma trusted_schema=off")
    conn.execute("pragma query_only=on")
    conn.execute("begin")
    return closing(conn)


def _context(conn, name):
    if not isinstance(name,str) or not name.strip() or name in UNASSIGNED or is_group_chat_name(name):
        raise ValueError("请选择明确的私聊联系人。")
    if not conn.execute("select 1 from sqlite_master where name='contact_memories'").fetchone():
        raise ValueError("请先使用 upgrade-copy 创建新版资料库副本。")
    contact=conn.execute("""select coalesce(l.primary_id,p.id) from people p
          left join contact_links l on l.member_id=p.id where p.name=?""",(name,)).fetchone()
    if not contact:
        raise ValueError("请核对联系人完整名称。")
    members=conn.execute("""select p.id,p.name from people p left join contact_links l on l.member_id=p.id
        where coalesce(l.primary_id,p.id)=? order by p.id""",(contact[0],)).fetchall()
    owners={r[0]:r[1] for r in members}
    if any(v in UNASSIGNED or is_group_chat_name(v) for v in owners.values()):
        raise ValueError("存在群聊或未确认的联系人归属，无法生成跟进计划。")
    ids=",".join(str(int(x)) for x in owners)
    for row in conn.execute(f"""select action,until_at from contact_feedback f join people p on p.name=f.person_name
                         where p.id in ({ids}) and action in ('do_not_contact','snooze')"""):
        if row[0]=="do_not_contact" or not row[1] or parse_datetime(row[1])>datetime.now().astimezone():
            raise ValueError("该联系人已设置不联系或仍在暂缓期。")
    # Only reviewed tasks or notes are eligible. No chat transcript goes to the model.
    task=conn.execute(f"""select * from commitments where owner_id in ({ids}) and status='open'
                           order by due is null,due,id limit 1""").fetchone()
    if task:
        if _completion_hint(conn,task):
            raise ValueError("存在可能已完成的线索，请先核对待办。")
        if task["actor"]=="other" and task["due"] and task["due"]>date.today().isoformat():
            raise ValueError("对方的承诺尚未到期，请先等待。")
        kind,row,body="task",task,task["title"]
        goal="同步进展" if row["actor"]=="me" else "询问进展"
    else:
        for fact in conn.execute(f"""select * from contact_memories where owner_id in ({ids}) and archived=0
                and category='next' and (expires_on is null or expires_on>=?) order by updated_at desc,id desc""",
                (date.today().isoformat(),)):
            if fact["capture_id"]:
                evidence=_evidence(conn,fact["capture_id"],fact["owner_id"])
                if not evidence or _key(evidence)!=fact["evidence_key"]:
                    continue
            kind,row,body,goal="memory",fact,fact["content"],"继续交流"
            break
        else:
            raise ValueError("请先确认一项待办，或在记忆卡片保存有效的下次交流计划。")
    match=OBJECTS.search(body)
    topic=match[0] if match else "上次的事"
    seed={"同步进展":f"关于{topic}，我想和你同步一下进展。",
          "询问进展":f"关于{topic}，方便时能否同步一下进展？",
          "继续交流":f"关于{topic}，方便时想听听你的想法。"}[goal]
    signature=[contact[0],owners,kind,row["id"],row["revision"],body,goal]
    return dict(owner_id=contact[0],name=owners[contact[0]],source=kind,source_id=row["id"],goal=goal,
                context_key=hashlib.sha256(json.dumps(signature,sort_keys=True).encode()).hexdigest(),
                seed=seed,topic=topic)


def propose(db, name, provider="rules", tone="concise"):
    if not isinstance(tone,str) or tone not in TONES:
        raise ValueError("请选择简洁、温和或正式语气。")
    with _read(db) as conn:
        context=_context(conn,name)
    output=local_model.draft(provider,context["seed"],TONES[tone],context["topic"])
    with _read(db) as conn:
        if _context(conn,name)["context_key"]!=context["context_key"]:
            raise ValueError("生成期间联系人依据发生变化，请刷新。")
    return redact_payload({**context,**output})


def _summary(row):
    return {k:row[k] for k in ("id","state","revision","outreach_id")}


def jobs(db, agent):
    agent=identity(agent)
    if not Path(db).is_file():
        return {"agent":agent,"items":[]}
    result=[]
    with _read(db) as conn:
        if not conn.execute("select 1 from sqlite_master where name='relationship_jobs'").fetchone():
            return {"agent":agent,"items":[]}
        for row in conn.execute("""select j.*,p.name from relationship_jobs j join people p on p.id=j.owner_id
                      where requester=? or assignee=? order by state in ('accepted','cancelled'),updated_at desc,j.id desc
                      limit 100""",(agent,agent)):
            item=dict(_summary(row),name=row["name"],requester=row["requester"],assignee=row["assignee"],
                      updated_at=row["updated_at"],goal=row["goal"],stale=False)
            if row["state"] not in ("accepted","cancelled"):
                try:
                    context=_context(conn,row["name"])
                    if context["context_key"]!=row["context_key"]:
                        raise ValueError("依据变化")
                    item.update(seed=context["seed"],draft=row["draft"],source=context["source"],
                                source_id=context["source_id"])
                except ValueError:
                    item["stale"]=True
            item["events"]=[dict(e) for e in conn.execute(
                "select action,agent,revision,at from relationship_events where job_id=? order by revision",
                (row["id"],))]
            result.append(item)
    return redact_payload(dict(agent=agent,items=result))


def change(db, agent, *, action, confirmed=False, confirmation_text="", **args):
    if confirmed is not True or confirmation_text!=CONFIRM:
        raise ValueError("请先明确确认本次协作变更。")
    agent=identity(agent)
    if not isinstance(action,str) or action not in ("create",*STEPS) or not Path(db).is_file():
        raise ValueError("无效的协作操作或资料库。")
    expected={"name","assignee","request_id","context_key"} if action=="create" else {"job_id","revision"}
    if action=="submit":
        expected.add("draft")
    if set(args)!=expected:
        raise ValueError("协作参数与操作不匹配。")
    init_db(db)
    with connect(db) as conn:
        conn.execute("begin immediate")
        now=now_iso()
        if action=="create":
            target=identity(args["assignee"])
            request=args["request_id"]
            if target==agent or not isinstance(request,str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,80}",request):
                raise ValueError("请选择另一位 Agent 并提供唯一请求编号。")
            ctx=_context(conn,args["name"])
            if ctx["context_key"]!=args["context_key"]:
                raise ValueError("资料已变化，请重新生成计划。")
            prior=conn.execute("select * from relationship_jobs where requester=? and request_id=?",
                               (agent,request)).fetchone()
            if prior:
                if prior["context_key"]!=ctx["context_key"] or prior["assignee"]!=target:
                    raise ValueError("该请求编号已用于另一项协作。")
                return _summary(prior)
            if conn.execute("""select 1 from relationship_jobs where owner_id=? and context_key=?
                    and state in ('assigned','claimed','submitted')""",
                    (ctx["owner_id"],ctx["context_key"])).fetchone():
                raise ValueError("已有 Agent 在跟进同一事项，请先查看或撤销原任务。")
            refs={ctx["source"]:ctx["source_id"]}
            job=conn.execute("""insert into relationship_jobs
                (owner_id,requester,assignee,request_id,context_key,goal,state,task_id,memory_id,updated_at)
                values(?,?,?,?,?,?,'assigned',?,?,?)""",
                (ctx["owner_id"],agent,target,request,ctx["context_key"],ctx["goal"],
                 refs.get("task"),refs.get("memory"),now)).lastrowid
            revision=0
        else:
            job=args["job_id"]
            if type(job) is not int or type(args["revision"]) is not int:
                raise ValueError("协作编号和版本必须为整数。")
            row=conn.execute("""select j.*,p.name from relationship_jobs j join people p on p.id=j.owner_id
                                where j.id=?""",(job,)).fetchone()
            role,allowed,state=STEPS[action]
            if not row or row[role]!=agent or row["state"] not in allowed or row["revision"]!=args["revision"]:
                raise ValueError("协作已变化或当前 Agent 无权执行该步骤。")
            if action!="cancel" and _context(conn,row["name"])["context_key"]!=row["context_key"]:
                raise ValueError("联系人依据已变化，请撤销后重新发起。")
            draft=row["draft"]
            outreach=None
            if action=="submit":
                draft=local_model.check_text(args["draft"])
            elif action=="accept":
                outreach=_insert_draft(conn,row["name"],"协作草稿",row["goal"],draft,"manual",now).lastrowid
            if action in ("return","cancel","accept"):
                draft=None
            revision=row["revision"]+1
            conn.execute("update relationship_jobs set state=?,draft=?,outreach_id=?,revision=?,updated_at=? where id=?",
                         (state,draft,outreach,revision,now,job))
        conn.execute("insert into relationship_events(job_id,revision,agent,action,at) values(?,?,?,?,?)",
                     (job,revision,agent,action,now))
        return _summary(conn.execute("select * from relationship_jobs where id=?",(job,)).fetchone())
