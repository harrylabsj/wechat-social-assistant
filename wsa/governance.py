"""Auditable view corrections and reviewed local imports. No edits to original OCR text."""
from __future__ import annotations
import hashlib
import json
import re
import secrets
from contextlib import closing
from datetime import datetime
from pathlib import Path

from . import crm, crm_review, direct, speech_time, store
from .privacy import redact_text

CONFIRM = "apply reviewed workspace changes"
STAGES = ("待核实","已确认","沟通中","已报价","试用中","已成交","已关闭")
DDL = """create table if not exists workspace_events(
    id integer primary key, batch text not null, target text not null,
    capture_id integer not null references captures(id) on delete cascade,
    kind text not null, value_json text not null, created_at text not null)"""


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def ledger(conn, *, through=None):
    if not conn.execute("select 1 from sqlite_master where name='workspace_events'").fetchone():
        return {}
    sql = "select * from workspace_events"
    args = ()
    if through is not None:
        sql += " where substr(created_at,1,10)<=?"
        args = (through.isoformat(),)
    return {(cid,ref,kind):dict(id=i,batch=batch,value=json.loads(value),at=stamp)
            for i,batch,ref,cid,kind,value,stamp in conn.execute(sql+" order by id",args)}


def apply_overlays(conn, messages):
    edits = ledger(conn)
    for cid,batch in messages.items():
        keep=[]
        for e in batch:
            def value(kind):
                return edits.get((cid,e["evidence_id"],kind),{}).get("value")
            if value("exclude"):
                continue
            if value("text"):
                e.update(summary=value("text"),body=value("text"),corrected=True)
            if value("time"):
                speech_time.apply_confirmation(e, value("time"))
            keep.append(e)
        messages[cid]=keep


def _stamp(raw):
    if not isinstance(raw,str) or not re.fullmatch(r"\d{4}-\d\d-\d\d(?:[ T]\d\d:\d\d(?::\d\d)?(?:Z|[+-]\d\d:\d\d)?)?",raw):
        raise ValueError("请提供日期或完整的本地消息时间。")
    dt=datetime.fromisoformat(raw).astimezone()
    if dt>datetime.now().astimezone():
        raise ValueError("发言日期不能在未来。")
    return raw if len(raw)==10 else dt.isoformat(timespec=speech_time.precision(raw)+"s")


def _clean(text,limit):
    if not isinstance(text,str) or not text.strip() or len(text)>limit or any(ord(c)<32 for c in text):
        raise ValueError("请提供一条非空、长度合适的单行文字。")
    return text.strip()


def _snapshot(db,conn,items):
    from .contact_directory import read_directory
    from .opportunities import discover
    cards=read_directory(db,full=True,maintenance_at=datetime.now().astimezone())["crm"]["contacts"]
    by_name={c["name"]:c for c in cards}
    events={(c["name"],e["evidence_id"]):e for c in cards for e in c["timeline"]}
    history=ledger(conn)
    hidden=crm.hidden_names(conn)
    opportunities={o["id"]:o for o in discover(cards,history)}
    out=[]
    seen=set()
    for item in items:
        if not isinstance(item,dict) or not isinstance(item.get("kind"),str):
            raise ValueError("变更项格式无效。")
        kind=item.get("kind")
        if kind=="undo" and set(item)=={"kind","batch"}:
            if len(items)!=1 or not isinstance(item["batch"],str):
                raise ValueError("撤销需按批次单独执行。")
            if not history:
                raise ValueError("没有可撤销的记录。")
            rows=conn.execute("select id,target,capture_id,kind from workspace_events where batch=? order by id",(item["batch"],)).fetchall()
            if not rows:
                raise ValueError("没有可撤销的记录。")
            visible={r[0] for r in conn.execute("select cid from allowed")}
            for i,ref,cid,key in rows:
                if history[cid,ref,key]["id"]!=i:
                    raise ValueError("记录已变化，不能覆盖后续修改。")
                if key == "group_exclude" and history[cid,ref,key]["value"] is True:
                    # The excluded capture is absent from allowed. Resolve its
                    # owner only for this exact, still-current undo receipt.
                    record=conn.execute("""select p.name from main.captures c
                            join main.people p on p.id=c.person_id
                            join main.capture_group_sources g on g.capture_id=c.id
                            where c.id=? and c.source='manual'""",(cid,)).fetchone()
                    if not record or not direct.acceptable(record[0]):
                        raise ValueError("原群聊记录不可用。")
                    owner=record[0]
                else:
                    if cid not in visible:
                        raise ValueError("记录不可见。")
                    owner=conn.execute("select title from allowed where cid=?",(cid,)).fetchone()[0]
                if owner in hidden:
                    raise ValueError("联系人不可见。")
                prev=conn.execute("select value_json from workspace_events where capture_id=? and target=? and kind=? and id<? order by id desc limit 1",(cid,ref,key,i)).fetchone()
                out.append(dict(name=owner,kind=key,capture_id=cid,target=ref,revision=i,
                                before=history[cid,ref,key]["value"],value=json.loads(prev[0]) if prev else None))
            continue
        name=_clean(item.get("name"),80)
        if (name in hidden or not direct.acceptable(name) or name in ("我","对方")
                or (kind=="import" and re.search(r"[:：]",name))):
            raise ValueError("请核实私聊联系人。")
        if kind=="import":
            if set(item)!={"kind","name","message_at","direction","text"} or item["direction"] not in ("incoming","outgoing"):
                raise ValueError("每条导入记录需要姓名、方向、发言日期及内容。")
            stamp=_stamp(item["message_at"])
            text=_clean(item["text"],500)
            line=("我" if item["direction"]=="outgoing" else name)+"："+text
            fingerprint=digest([name,stamp,line])
            if fingerprint in seen or conn.execute("""select 1 from captures c join people p on p.id=c.person_id
                join message_times m on m.capture_id=c.id where p.name=? and c.raw_text=? and m.message_at=?""",
                (name,line,stamp)).fetchone():
                raise ValueError("已存在相同导入记录，请去重。")
            seen.add(fingerprint)
            out.append(dict(kind=kind,name=name,at=stamp,direction=item["direction"],value=line))
            continue
        if name not in by_name or by_name[name].get("identity_warning"):
            raise ValueError("联系人不可见或身份待核实。")
        basis=None
        if kind=="opportunity":
            if not isinstance(item.get("id"),str):
                raise ValueError("机会编号无效。")
            o=opportunities.get(item.get("id"))
            if not o or o["name"]!=name or set(item)-{"kind","name","id","stage","next_step","due"}:
                raise ValueError("请重新核对机会和归属。")
            if item.get("stage") not in STAGES:
                raise ValueError("未知机会阶段。")
            prior_settings=history.get((o["capture_id"],o["id"],"opportunity"),{}).get("value") or {}
            due=item.get("due",prior_settings.get("due"))
            if due:
                from datetime import date
                if not isinstance(due,str) or date.fromisoformat(due).isoformat()!=due:
                    raise ValueError("跟进日格式应为 YYYY-MM-DD。")
            step=item.get("next_step",prior_settings.get("next_step",""))
            value=dict(stage=item["stage"],due=due or None,next_step=_clean(step,140) if step else "")
            e=events[name,o["evidence_id"]]
            ref=o["id"]
            basis=digest(o)
        else:
            if kind=="draft_feedback":
                if set(item)!={"kind","name","evidence_id","result","text"} or item["result"] not in ("采用","修改"):
                    raise ValueError("请核实采用或修改后的草稿。")
                text=_clean(item["text"],500)
                # Preserve only a style label. The supplied draft never goes into the ledger.
                tone=("正式" if "您" in text else "温和" if re.search(r"有空|不着急|方便时|不急|慢慢",text)
                      else "简洁" if len(text)<=16 else "自然")
                kind="style"
                item=dict(kind=kind,name=name,evidence_id=item["evidence_id"],value=tone)
            if set(item)!={"kind","name","evidence_id","value"} or kind not in ("text","time","time_check","exclude","style","group_exclude"):
                raise ValueError("请核对操作和字段。")
            ref=item["evidence_id"]
            if not isinstance(ref,str):
                raise ValueError("证据引用无效。")
            e=events.get((name,ref))
            if not e or e["kind"]!="text" or bool(e.get("group_name")) != (kind=="group_exclude"):
                raise ValueError("消息不可见或与操作类型不匹配。")
            if kind == "group_exclude":
                matches = [m for m in by_name[name]["timeline"] if m["capture_id"] == e["capture_id"]]
                if (item["value"] is not True or len(matches)!=1 or e["direction"]!="incoming"
                        or not conn.execute("""select 1 from captures c join capture_group_sources g
                            on c.id=g.capture_id where c.id=? and g.group_name=? and c.source='manual'""",
                            (e["capture_id"],e["group_name"])).fetchone()):
                    raise ValueError("仅支持排除单条、来源明确的群聊文字。")
                basis=digest([e["summary"],e["group_name"],e["captured_at"],name])
            if kind=="style" and e["direction"]!="incoming":
                raise ValueError("偏好需关联该联系人收到的私聊依据。")
            value=item["value"]
            if kind=="exclude" and value is not True:
                raise ValueError("仅支持排除，恢复请按批次撤销。")
            if kind=="text":
                value=_clean(value,500)
                if redact_text(value)!=value:
                    raise ValueError("更正时请省略敏感标识。")
            if kind=="time":
                value=speech_time.reference_time(value,e["captured_at"])
            if kind=="time_check":
                if history.get((e["capture_id"],ref,kind),{}).get("value"):
                    raise ValueError("该消息已有核验记录，请先核对或撤销原批次。")
                value=speech_time.check_value(e,value)
            if kind=="style" and value not in ("简洁","温和","正式","自然"):
                raise ValueError("未知语气。")
        key=(e["capture_id"],ref,kind)
        if any(k[0:2]==key[0:2] and (kind=="exclude" or k[2]=="exclude") for k in seen if isinstance(k,tuple)):
            raise ValueError("排除消息与更正不能同时进行。")
        if key in seen:
            raise ValueError("同一字段不能重复修改。")
        seen.add(key)
        prior=history.get(key,{})
        before={"text":e["summary"],"group_exclude":dict(group=e.get("group_name"),excerpt=redact_text(e["summary"])[:90]),"time":e["message_at"] or e["message_date"]}.get(kind,prior.get("value"))
        out.append(dict(name=name,kind=kind,capture_id=e["capture_id"],target=ref,value=value,
                        before=before,revision=prior.get("id",0),basis=basis or digest([e["summary"],e["direction"],e["message_at"],e["message_date"]])))
    return out


def review(db,data,*,apply=False):
    from .workbuddy import SESSION_SCOPE
    scope="workspace:"+SESSION_SCOPE.get()
    items=data.get("items")
    if set(data)!=({"items","preview_ref"} if apply else {"items"}) or not isinstance(items,list) or not 1<=len(items)<=30:
        raise ValueError("请提供 1 至 30 项变更。")
    kinds={item.get("kind") for item in items if isinstance(item,dict) and isinstance(item.get("kind"),str)}
    if "group_exclude" in kinds and len(kinds)>1:
        raise ValueError("群聊排除必须单独预览。")
    if "time_check" in kinds and len(kinds)>1:
        raise ValueError("独立日期核验不能和其他修改一起提交。")
    if "import" in kinds and len(kinds)>1:
        raise ValueError("聊天记录导入需单独预览确认。")
    if not apply:
        with closing(crm_review._ro_conn(db)) as conn:
            plan=_snapshot(db,conn,items)
        token,expires=crm_review._encode(db,scope,{"items":[digest(plan),digest(items),digest(str(db))]})
        # The token binds the full estimate, but previews must not reveal the prediction.
        if "time_check" in kinds:
            plan = [dict(kind="time_check",name=r["name"],target=r["target"],
                         value=r["value"]["reference"]) for r in plan]
        return dict(preview_ref=token,expires_at=expires,items=plan,written=0)
    signed=crm_review._decode_token(db,scope,data["preview_ref"])
    with store.connect(db) as writer:
        writer.execute("begin immediate")
        receipt_key=digest(data["preview_ref"])
        if not writer.execute("select 1 from sqlite_master where name='crm22_receipts'").fetchone():
            raise ValueError("请先升级兼容资料库。")
        receipt=writer.execute("select payload_digest,result_ref from crm22_receipts where session_scope=? and request_id=?",
                               (scope,receipt_key)).fetchone()
        if receipt:
            if receipt[0]!=digest(items):
                raise ValueError("该预览已使用，内容已变化。")
            return dict(json.loads(receipt[1]),duplicate=True)
        with closing(crm_review._ro_conn(db)) as reader:
            plan=_snapshot(db,reader,items)
        if signed["items"] != [digest(plan),digest(items),digest(str(db))]:
            raise ValueError("变更或证据已变化，请重新预览。")
        batch=secrets.token_hex(12)
        for row in plan:
            if row["kind"]=="import":
                result=store.ingest_capture(db,raw_text=row["value"],contact_hint=row["name"],
                    source="dashboard-text",interaction_at=None,message_at=row["at"],_transaction=writer)
                if not result.inserted or result.pending or result.contact_name!=row["name"]:
                    raise ValueError("导入存在重复或身份冲突，本批未写入。")
            else:
                writer.execute(DDL)
                writer.execute("create index if not exists idx_workspace_kind_capture on workspace_events(kind,capture_id)")
                writer.execute("insert into workspace_events(batch,target,capture_id,kind,value_json,created_at) values(?,?,?,?,?,?)",
                              (batch,row["target"],row["capture_id"],row["kind"],json.dumps(row["value"],ensure_ascii=False),store.now_iso()))
        result=dict(batch=batch,written=len(plan),undoable=all(r["kind"]!="import" for r in plan))
        writer.execute("insert into crm22_receipts(session_scope,request_id,payload_digest,result_ref,recorded_at) values(?,?,?,?,?)",
                       (scope,receipt_key,digest(items),json.dumps(result),store.now_iso()))
        return result
