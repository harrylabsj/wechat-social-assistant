"""Private contact profiles and follow-up views. All mutations are user-approved."""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from hashlib import sha256
import json
import re
import sqlite3
import unicodedata

from . import direct
from .privacy import redact_text
from .store import PROFILE_SCHEMA, connect, now_iso

CONFIRM = "update contact profiles"
FIELDS = {"category":40, "notes":2000, "company":100, "role":80, "context":160, "priority":8, "next_followup":160}
PRIORITIES = ("核心", "重要", "普通")
MANUAL = ("manual", "dashboard-text")
RULES = (
    ("客户", ("客户", "采购订单", "采购需求"), ("采购", "报价", "订单")),
    ("合作伙伴", ("合作伙伴", "合作协议", "合作项目"), ("合作", "方案", "合同")),
    ("同事", ("同事", "部门例会", "团队周报"), ("例会", "周报")),
    ("同学", ("同学会", "老同学", "校友会"), ("同学", "校友")),
)
TOPICS = ("投资", "融资", "电商", "人工智能", "合同", "报价", "发票", "会议", "项目", "供应商")


def _key(s):
    return unicodedata.normalize("NFKC", s).strip().casefold()


def _text(s, n, *, multiline=False):
    if not isinstance(s, str) or len(s)>n or any(ord(c)<32 and not (multiline and c in "\r\n\t") for c in s):
        raise ValueError("档案字段格式或长度不正确。")
    return s.strip() if multiline else " ".join(s.split())


def tags(value):
    if isinstance(value, str):
        value = re.split(r"[,，、;；\n]", value)
    if not isinstance(value, list):
        raise ValueError("标签须为列表。")
    result = {}
    for raw in value:
        item = _text(raw, 60)
        if re.search(r"[,，、;；]",item):
            raise ValueError("请将多个标签分开提供。")
        if item:
            result.setdefault(_key(item),item)
    return list(result.values())


def _patch(old, change):
    if not change or set(change)-set(FIELDS)-{"tags","add_tags","remove_tags","append_notes"}:
        raise ValueError("请核对要更新的档案字段。")
    result = dict(old)
    for field,limit in FIELDS.items():
        if field not in change:
            continue
        value = _text(change[field],limit,multiline=field=="notes")
        if field=="priority" and value and value not in PRIORITIES:
            raise ValueError("重要程度须为核心、重要或普通。")
        if field=="category" and re.search(r"[,，、;；]",value):
            raise ValueError("每位联系人仅可设置一个分类。")
        if value:
            result[field]=value
        else:
            result.pop(field,None)
    if "append_notes" in change:
        addition=_text(change["append_notes"],2000,multiline=True)
        if "notes" in change or not addition:
            raise ValueError("请单独指定要追加的备注。")
        result["notes"]=_text("\n".join(filter(None,[old.get("notes"),addition])),2000,multiline=True)
    if {"tags","add_tags","remove_tags"} & change.keys():
        if "tags" in change and ("add_tags" in change or "remove_tags" in change):
            raise ValueError("替换和增删标签不能混用。")
        for key in ("tags","add_tags","remove_tags"):
            if key in change and not isinstance(change[key],list):
                raise ValueError("标签须为列表。")
        added=tags(change.get("add_tags",[]))
        removed={_key(t) for t in tags(change.get("remove_tags",[]))}
        if removed & {_key(t) for t in added}:
            raise ValueError("同一标签不能同时增加和移除。")
        values=tags(tags(change.get("tags",old.get("tags","")))+added)
        values=[v for v in values if _key(v) not in removed]
        if len(values)>50:
            raise ValueError("每人最多 50 个标签。")
        if values:
            result["tags"]=", ".join(values)
        else:
            result.pop("tags",None)
    return result


def _version(name, fields, last_id):
    raw=json.dumps([name,fields,last_id],ensure_ascii=False,sort_keys=True)
    return sha256(raw.encode()).hexdigest()[:24]


def _load(conn,name):
    row=conn.execute("select fields_json from contact_enrichments where person_name=?",(name,)).fetchone()
    fields=json.loads(row[0]) if row else {}
    if not isinstance(fields,dict):
        raise ValueError("原有档案异常，未更改。")
    events=[]
    if conn.execute("select 1 from sqlite_master where name='contact_profile_events'").fetchone():
        events=conn.execute("""select id,changed_at,before_json,after_json from contact_profile_events
                           where person_name=? order by id desc limit 20""",(name,)).fetchall()
    return fields, _version(name,fields,events[0][0] if events else 0), events


def apply_profile_patch(conn, name, patch):
    """Shared-connection profile write. Caller owns transaction and version check."""
    patch = {k: v for k, v in patch.items() if k not in ("name", "version")}
    old, _, _ = _load(conn, name)
    new = _patch(old, patch)
    changed = sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))
    if changed:
        stamp = now_iso()
        conn.execute("""insert into contact_enrichments(person_name,source,fields_json,raw_text,imported_at,updated_at)
                values(?,'workbuddy',?,'',?,?) on conflict(person_name) do update set
                fields_json=excluded.fields_json,updated_at=excluded.updated_at""",
                (name, json.dumps(new, ensure_ascii=False), stamp, stamp))
        values = [json.dumps({k: fields.get(k) for k in changed}, ensure_ascii=False) for fields in (old, new)]
        conn.execute("""insert into contact_profile_events(person_name,changed_at,before_json,after_json)
                        values(?,?,?,?)""", (name, stamp, *values))
    _, version, _ = _load(conn, name)
    return dict(version=version, changed=changed)


def update(db, data):
    if (set(data)!={"changes","confirmed","confirmation_text"} or data["confirmed"] is not True
            or data["confirmation_text"]!=CONFIRM):
        raise ValueError("请先确认要修改的联系人和档案内容。")
    changes=data["changes"]
    if not isinstance(changes,list) or not 1<=len(changes)<=30:
        raise ValueError("每次请提供 1 至 30 位联系人。")
    from .contact_directory import _eligible
    seen=set()
    results=[]
    if not db.is_file():
        raise ValueError("资料库尚未初始化。")
    with connect(db) as conn:
        conn.execute("begin immediate")
        with closing(direct.connect(db.as_uri()+"?mode=ro",uri=True)) as reader:
            reader.row_factory=conn.row_factory
            reader.execute("pragma query_only=on")
            allowed={r["display_name"] for r in _eligible(reader,db)}
        if not conn.execute("select 1 from sqlite_master where name='contact_profile_events'").fetchone():
            for ddl in PROFILE_SCHEMA.split(";"):
                if ddl.strip():
                    conn.execute(ddl)
        for change in changes:
            if not isinstance(change,dict) or not isinstance(change.get("name"),str):
                raise ValueError("需要明确的联系人名称。")
            patch=change.copy()
            name=patch.pop("name")
            if name not in allowed or name in seen:
                raise ValueError("联系人不在有效私聊名单中或重复出现。")
            seen.add(name)
            _,version,_=_load(conn,name)
            if patch.pop("version",None)!=version:
                raise ValueError("档案已有变化，请重新核对。")
            saved = apply_profile_patch(conn, name, patch)
            results.append(dict(name=name,changed=saved["changed"],version=saved["version"]))
    return dict(items=results)


def suggestions(card):
    from . import profile_advisor
    fields = {k: card.get(k, "") for k in FIELDS}
    return profile_advisor.suggest_contact(card, fields, card.get("tag_list", []))


def get(db,data):
    from .contact_directory import read_directory
    if set(data)-{"name","suggest","history"} or not isinstance(data.get("name"),str) or any(
            type(data[k]) is not bool for k in ("suggest","history") if k in data):
        raise ValueError("请指定一位联系人。")
    name=data["name"]
    card=read_directory(db,name=name)["contact"]
    if not card:
        raise ValueError("没有匹配的有效私聊档案。")
    with closing(direct.connect(db.as_uri()+"?mode=ro",uri=True)) as conn:
        conn.execute("begin")
        fields,version,events=_load(conn,name)
    result=dict(name=name,version=version,fields={k:fields.get(k,"") for k in FIELDS},
                tags=tags(fields.get("tags","")),tasks=card["tasks"])
    if data.get("suggest"):
        from . import profile_advisor
        with closing(direct.connect(db.resolve().as_uri()+"?mode=ro",uri=True)) as rconn:
            rconn.row_factory = sqlite3.Row
            rconn.execute("pragma query_only=on")
            rconn.execute("begin")
            s_items = profile_advisor.directory_suggestions(db, name=name, conn=rconn, cards=[card])
        result["suggestions"]=s_items
        result["topics"]=[dict(value=s["proposed_value"], last_evidence_at=s["last_evidence_at"],
                               evidence_refs=s["evidence_refs"]) for s in s_items if s["field"]=="topic"]
    if data.get("history"):
        result["history"]=[dict(at=at,before=json.loads(old),after=json.loads(new)) for _,at,old,new in events]
    return result


def dimensions(cards):
    groups={}
    for field in ("categories","tags"):
        buckets=defaultdict(list)
        for c in cards:
            values=[c["category"]] if field=="categories" else c["tag_list"]
            for value in values or [""]:
                buckets[_key(value)].append((value,c))
        groups[field]=[dict(value=items[0][0],label=items[0][0] or ("未分类" if field=="categories" else "无标签"),
                            count=len(items),members=[c["name"] for _,c in items],
                            open_count=sum(c["open_count"] for _,c in items))
                       for _,items in sorted(buckets.items(),key=lambda p:(bool(p[0]),-len(p[1]),p[0]))]
    return groups


def query(db,data):
    from .contact_directory import read_directory
    if set(data)-{"view","category","tag","incomplete","status","actor","page","name_query","assignee","joint"}:
        raise ValueError("不支持的筛选条件。")
    view=data.get("view","contacts")
    page=data.get("page",1)
    if view not in ("contacts","categories","tags","tasks") or type(page) is not int or page<1:
        raise ValueError("视图或页码不正确。")
    if type(data.get("incomplete",False)) is not bool:
        raise ValueError("incomplete 必须为布尔值。")
    if any(not isinstance(v,str) for k,v in data.items() if k not in ("page","incomplete","joint")):
        raise ValueError("筛选值须为文字。")
    if data.get("actor","all") not in ("me","other","unknown","all") or data.get("status","all") not in ("candidate","open","done","ignored","today","overdue","all"):
        raise ValueError("待办筛选值无效。")
    assignee = data.get("assignee", "all")
    if assignee not in ("me", "other", "unknown", "all") or ("joint" in data and type(data["joint"]) is not bool):
        raise ValueError("待办参与人或约见筛选值无效。")
    if view!="tasks" and ("actor" in data or "status" in data or "assignee" in data or "joint" in data):
        raise ValueError("请在待办视图筛选责任人和状态。")
    crm=read_directory(db)["crm"]
    cards=[c for c in crm["contacts"]
           if ("category" not in data or _key(c["category"])==_key(data["category"]))
           and ("tag" not in data or _key(data["tag"]) in {_key(t) for t in (c["tag_list"] or [""])})
           and (not data.get("incomplete") or c["missing_fields"])
           and _key(data.get("name_query","")) in _key(c["name"])]
    if view=="contacts":
        items=[{k:c[k] for k in ("name","category","tag_list","priority","missing_fields","open_count","candidate_count")} for c in cards]
    elif view=="tasks":
        names={c["name"] for c in cards}
        items=[t for t in crm["tasks"] if t["name"] in names
               and data.get("status","all") in (t["status"],t["stage"],"all")
               and data.get("actor",t["actor"]) in (t["actor"],"all")
               and (assignee == "all" or t.get("followup_actor") == assignee or (assignee != "unknown" and t.get("actor") == assignee and t["actor"] != "unknown"))
               and ("joint" not in data or t.get("joint", False) == data["joint"])]
    else:
        items=dimensions(cards)[view]
    return dict(view=view,total=len(items),page=page,more=len(items)>page*20,items=items[(page-1)*20:page*20])


def task_view(conn, groups, messages, today):
    from . import crm22, task_extract, commitments as _cm
    from .commitments import due_date
    by_capture={r["cid"]: name for name, rows in groups.items() for r in rows}
    has_meta = crm22.has_tables(conn)
    meta_map = {r["task_id"]: r for r in conn.execute("select * from crm22_task_meta")} if has_meta else {}
    result=[]
    events_by_name = {}
    for _cid, _name in by_capture.items():
        events_by_name.setdefault(_name, []).extend(messages.get(_cid, []))
    seen=set()
    for row in conn.execute("""select t.id,t.revision,t.status,t.title,t.evidence,t.actor,t.due,
                      s.capture_id,c.captured_at,p.name as owner
             from commitments t join commitment_sources s on t.id=s.task_id
             join captures c on c.id=s.capture_id join people p on p.id=t.owner_id
             where c.person_id=t.owner_id order by t.id desc,c.captured_at desc"""):
        cid=row["capture_id"]
        if cid not in by_capture or row["id"] in seen:
            continue
        seen.add(row["id"])
        evidence=redact_text(row["evidence"])
        direction={m["direction"] for m in messages[cid] if evidence in m["summary"].replace("\n","")}
        hint="unknown"
        if len(direction)==1 and row["status"]=="candidate":
            side=next(iter(direction))
            request=bool(re.search(r"(?:^|[。！])(?:请|麻烦|劳烦|记得|别忘了)",evidence))
            if side in ("incoming","outgoing") and (request or re.search("我",evidence)):
                hint="me" if ((side=="incoming")==request) else "other"
        m = meta_map.get(row["id"])
        joint = bool(m["joint"]) if m else False
        hist = bool(m["historical_review"]) if m else False
        followup = m["followup_actor"] if m and m["followup_actor"] in ("me", "other") else hint
        if m and followup in ("me", "other"):
            hint = followup
        due=row["due"]
        stage=row["status"]
        if stage=="open" and due and not hist:
            stage="overdue" if due<today else "today" if due==today else "open"
        if hist and stage == "candidate":
            stage = "candidate"
        lifecycle = None
        if row["status"] in ("candidate", "open") and not hist:
            for e in sorted(events_by_name.get(by_capture[cid], []), key=lambda x: x.get("captured_at", "")):
                if e.get("captured_at", "") <= row["captured_at"] or e.get("kind", "text") != "text":
                    continue
                txt = e.get("summary", "")
                if task_extract.RESCHEDULE.search(txt) and task_extract.TIME_WORD.search(txt):
                    lifecycle = dict(action="suggest_reschedule", due=due_date(txt, e.get("captured_at")), evidence_ref=e.get("evidence_id"))
                    break
                objs = set(_cm.OBJECTS.findall(evidence)) & set(_cm.OBJECTS.findall(txt))
                if objs and task_extract.DONE_SIGNAL.search(txt) and "？" not in txt and "?" not in txt:
                    lifecycle = dict(action="suggest_complete", evidence_ref=e.get("evidence_id"))
                    break
        result.append(dict(task_id=row["id"],revision=row["revision"],name=by_capture[cid],
                           lifecycle_hint=lifecycle,
                           title=redact_text(row["title"]),evidence=evidence,actor=row["actor"],
                           suggested_actor=hint,status=row["status"],stage=stage,due=due,
                           joint=joint, historical_review=hist, followup_actor=followup,
                           due_basis=m["due_basis"] if m else "unknown",
                           primary_message=m["primary_message"] if m else None,
                           captured_at=row["captured_at"],capture_id=cid))
    order=["overdue","today","open","candidate","done","ignored"]
    result.sort(key=lambda t:(order.index(t["stage"]),t["due"] or "9999-12-31",-t["task_id"]))
    return result


def _index_capture_messages(conn, cid):
    from . import structuring, crm22
    if not crm22.has_tables(conn):
        return {}
    row = conn.execute("""select c.person_id,p.name as name,c.captured_at from captures c
        join people p on p.id=c.person_id where c.id=?""", (cid,)).fetchone()
    if not row:
        return {}
    from .contact_directory import _message_text
    docs = conn.execute("""select d.body,d.speaker,d.message_at from library_documents d
        where d.capture_id=? and (d.zone='消息' or (d.zone='正文' and not exists(
            select 1 from library_documents m where m.capture_id=d.capture_id and m.zone='消息')))
        order by d.slot""", (cid,)).fetchall()
    items = []
    norm_map = {}
    owner = int(row["person_id"])
    title = row["name"]
    for body, spk, msg_at in docs:
        for line in (body or "").splitlines():
            cleaned = _message_text(line, title)
            if not cleaned:
                continue
            info = structuring.classify(cleaned)
            if info["kind"] == "system":
                continue
            direction = "unknown"
            m = re.match(r"^\s*(我|" + re.escape(title) + r")\s*[:：]\s*(.+)$", cleaned)
            text = cleaned
            if m:
                direction = "outgoing" if m.group(1) == "我" else "incoming"
                text = m.group(2)
                info = structuring.classify(text)
                if info["kind"] == "system":
                    continue
            summary = redact_text(info["summary"])
            mid = structuring.message_id(owner, info["kind"], summary, direction, None)
            items.append(dict(message_id=mid, owner_id=owner, kind=info["kind"], direction=direction,
                              confidence=None, anchor_raw=None, time_anchor=None, time_basis="unknown",
                              message_at=None))
            if info["kind"] in ("text", "quote"):
                norm_map.setdefault(re.sub(r"\s+", "", summary), mid)
    crm22.index_messages(conn, cid, items)
    return norm_map


def scan(db):
    """Add candidates from permitted evidence only. Preserve all past decisions."""
    from .contact_directory import _eligible
    from . import commitments, crm22
    if not db.is_file():
        raise ValueError("资料库尚未初始化。")
    with connect(db) as conn:
        conn.execute("begin immediate")
        with closing(direct.connect(db.as_uri()+"?mode=ro",uri=True)) as reader:
            reader.row_factory=sqlite3.Row
            reader.execute("pragma query_only=on")
            ids=[r["cid"] for r in _eligible(reader,db)]
        before=conn.execute("select count(*) from commitments").fetchone()[0]
        has_crm = crm22.has_tables(conn)
        if has_crm:
            marks = ",".join("?" for _ in ids) or "-1"
            conn.execute(f"delete from crm22_sources where extractor='v2.2.0' and capture_id not in ({marks})", ids)
        for cid in sorted(ids):
            commitments.sync(conn,cid,add_only=True)
            if has_crm:
                norm_map = _index_capture_messages(conn, cid)
                if norm_map:
                    for t in conn.execute("""select t.id,t.evidence from commitments t
                            join commitment_sources s on s.task_id=t.id
                            left join crm22_task_meta m on m.task_id=t.id
                            where s.capture_id=? and (m.primary_message is null)""", (cid,)).fetchall():
                        ne = re.sub(r"\s+", "", t["evidence"])
                        mid = norm_map.get(ne) or next((v for k, v in norm_map.items() if ne and ne in k), None)
                        if mid:
                            conn.execute("""insert into crm22_task_meta(task_id,primary_message) values(?,?)
                                on conflict(task_id) do update set primary_message=coalesce(crm22_task_meta.primary_message,excluded.primary_message)""",
                                (t["id"], mid))
        if has_crm:
            crm22.prune_orphans(conn)
        return dict(scanned=len(ids),added=conn.execute("select count(*) from commitments").fetchone()[0]-before)
