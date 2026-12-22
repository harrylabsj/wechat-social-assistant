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
            old,version,_=_load(conn,name)
            if patch.pop("version",None)!=version:
                raise ValueError("档案已有变化，请重新核对。")
            new=_patch(old,patch)
            changed=sorted(k for k in set(old)|set(new) if old.get(k)!=new.get(k))
            if changed:
                stamp=now_iso()
                conn.execute("""insert into contact_enrichments(person_name,source,fields_json,raw_text,imported_at,updated_at)
                        values(?,'workbuddy',?,'',?,?) on conflict(person_name) do update set
                        fields_json=excluded.fields_json,updated_at=excluded.updated_at""",
                        (name,json.dumps(new,ensure_ascii=False),stamp,stamp))
                values=[json.dumps({k:fields.get(k) for k in changed},ensure_ascii=False) for fields in (old,new)]
                conn.execute("""insert into contact_profile_events(person_name,changed_at,before_json,after_json)
                                values(?,?,?,?)""",(name,stamp,*values))
            results.append(dict(name=name,changed=changed,version=_load(conn,name)[1]))
    return dict(items=results)


def suggestions(card):
    recommendations={}
    current={_key(t) for t in card["tag_list"]}
    for event in reversed(card["timeline"]):
        text=event["summary"]
        for category,clues,topics in RULES:
            if not card["category"] and any(k in text for k in clues):
                recommendations.setdefault(("category",category),event)
            for topic in topics:
                if topic in text and _key(topic) not in current:
                    recommendations.setdefault(("tag",topic),event)
        for topic in TOPICS:
            if topic in text and _key(topic) not in current:
                recommendations.setdefault(("tag",topic),event)
    return [dict(field=k,value=v,excerpt=e["summary"][:100],captured_at=e["captured_at"])
            for (k,v),e in recommendations.items()][:8]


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
        result["suggestions"]=suggestions(card)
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
    if set(data)-{"view","category","tag","incomplete","status","actor","page","name_query"}:
        raise ValueError("不支持的筛选条件。")
    view=data.get("view","contacts")
    page=data.get("page",1)
    if view not in ("contacts","categories","tags","tasks") or type(page) is not int or page<1:
        raise ValueError("视图或页码不正确。")
    if type(data.get("incomplete",False)) is not bool:
        raise ValueError("incomplete 必须为布尔值。")
    if any(not isinstance(v,str) for k,v in data.items() if k not in ("page","incomplete")):
        raise ValueError("筛选值须为文字。")
    if data.get("actor","all") not in ("me","other","unknown","all") or data.get("status","all") not in ("candidate","open","done","ignored","today","overdue","all"):
        raise ValueError("待办筛选值无效。")
    if view!="tasks" and ("actor" in data or "status" in data):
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
               and data.get("actor",t["actor"]) in (t["actor"],"all")]
    else:
        items=dimensions(cards)[view]
    return dict(view=view,total=len(items),page=page,more=len(items)>page*20,items=items[(page-1)*20:page*20])


def task_view(conn, groups, messages, today):
    by_capture={r["cid"]: name for name, rows in groups.items() for r in rows}
    result=[]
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
        due=row["due"]
        stage=row["status"]
        if stage=="open" and due:
            stage="overdue" if due<today else "today" if due==today else "open"
        result.append(dict(task_id=row["id"],revision=row["revision"],name=by_capture[cid],
                           title=redact_text(row["title"]),evidence=evidence,actor=row["actor"],
                           suggested_actor=hint,status=row["status"],stage=stage,due=due,
                           captured_at=row["captured_at"],capture_id=cid))
    order=["overdue","today","open","candidate","done","ignored"]
    result.sort(key=lambda t:(order.index(t["stage"]),t["due"] or "9999-12-31",-t["task_id"]))
    return result


def scan(db):
    """Add candidates from permitted evidence only. Preserve all past decisions."""
    from .contact_directory import _eligible
    from . import commitments
    if not db.is_file():
        raise ValueError("资料库尚未初始化。")
    with connect(db) as conn:
        conn.execute("begin immediate")
        with closing(direct.connect(db.as_uri()+"?mode=ro",uri=True)) as reader:
            reader.row_factory=sqlite3.Row
            reader.execute("pragma query_only=on")
            ids=[r["cid"] for r in _eligible(reader,db)]
        before=conn.execute("select count(*) from commitments").fetchone()[0]
        for cid in sorted(ids):
            commitments.sync(conn,cid,add_only=True)
        return dict(scanned=len(ids),added=conn.execute("select count(*) from commitments").fetchone()[0]-before)
