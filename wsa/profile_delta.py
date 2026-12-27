"""Per-contact evidence checkpoints. No timers or model access in the database layer."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import json
import re

from . import governance, opportunities, task_extract
from .privacy import redact_text

THRESHOLD = 5
IMPORTANT = re.compile(r"有空去学习|有空看看|试用|用过了|体验了|看完了|给你反馈|离职|入职|换工作|换了公司|担任|调任|任职|加入了|需要|需求|想了解|希望合作|报价|采购|预算|合同|签约|成交|取消|改期|约定|见面|碰面|时间地点|不再联系|别再|停止联系|不感兴趣|演示|预约")
PRIVATE = re.compile(r"身份证|银行卡|账户|密码|验证码|病历|确诊|住址|家庭地址|收款|转账|诊断|未成年|孩子|病情|发票抬头|密钥|token|https?://|\[PRIVATE\]|\[CODE\]",re.I)
CONTACT = re.compile(r"(?i)\b[a-z][a-z0-9_-]*\d[a-z0-9_-]{3,}\b|(?:\d[ .-]?){5,}|[\w.-]+@[\w.-]+|[<>]")
digest = governance.digest


def install(conn):
    from .friend_card import CARD_DDL
    if not conn.execute("select 1 from sqlite_master where name='contact_friend_cards'").fetchone():
        for ddl in CARD_DDL:
            conn.execute(ddl)
    conn.execute("""create table if not exists ai_profile_versions(
        id integer primary key,ref text not null,request text not null,
        snapshot text not null,checkpoint text not null,portrait text not null,
        suggestion text not null,saved_at text not null,
        capture_id integer references captures(id) on delete cascade,
        card_id text references contact_friend_cards(card_id) on delete cascade,
        unique(ref,request))""")
    conn.execute("create index if not exists ai_profile_latest on ai_profile_versions(ref,id)")


def versions(conn):
    if not conn.execute("select 1 from sqlite_master where name='ai_profile_versions'").fetchone():
        return {}
    result = {}
    for ref,i,req,state,snap in conn.execute("""select ref,id,request,checkpoint,snapshot
            from ai_profile_versions where id in (select max(id) from ai_profile_versions group by ref)"""):
        data = json.loads(state)
        review = data.pop("review", None)
        result[ref] = dict(id=i,request=req,state=data,snapshot=snap,progress=review)
    return result


def remember(conn,item,request,portrait,suggestion,stamp,progress=None):
    checkpoint_data = dict(item["state"])
    if progress:
        checkpoint_data["review"] = progress
    conn.execute("""insert into ai_profile_versions
        (ref,request,snapshot,checkpoint,portrait,suggestion,saved_at,capture_id,card_id)
        values(?,?,?,?,?,?,?,?,?)""",(item["ref"],request,item["snapshot"],
        json.dumps(checkpoint_data,separators=(",",":")),portrait,suggestion,stamp,
        item["capture_id"],None if item["capture_id"] else item["card_id"]))


def safe_events(card):
    return [e for e in card.get("timeline",[]) if e["direction"] in ("incoming","outgoing")
            and not e.get("group_name") and e["kind"]=="text" and e.get("extractable",True)
            and e["summary"].strip() and not task_extract.INJECTION.search(e["summary"])]


def event_key(e):
    return digest([e["evidence_id"],e["summary"],e["direction"]])[:24]


def checkpoint(card,fc,events,stages):
    fields={k:digest(card.get(k) if card else fc.get(k)) for k in
            ("region","company","industry","role","category","tag_list","priority","context","wechat_id")}
    fields.update({"card."+k:digest(fc.get(k)) for k in
                   ("card_id","tags","relationship","added_date","signature","common_groups_count","source_info","memo")})
    tasks=sorted((t["task_id"],t["status"],t.get("due")) for t in card.get("tasks",[]) if not t.get("group_name"))
    # Changes within "waiting" (reply vs. actual trial) matter too.
    details = sorted((t["task_id"], t.get("status_label"), t.get("resolution_ref"), t.get("revision"))
                     for t in card.get("tasks",[]) if not t.get("group_name") and t["status"]!="ignored")
    if details:
        fields["commitments"] = digest(details)
    return dict(keys=sorted(event_key(e) for e in events),fields=fields,
                state=digest([tasks,stages,card.get("outreach_paused",False)]),
                identity=digest([fc.get("card_id"),card.get("wechat_id") or fc.get("wechat_id"),
                                 sorted(card.get("source_chats",[]))]))


def review_options(card):
    """Only allow progress grounded in one visible, unedited direct exchange."""
    events = {e["evidence_id"]: e for e in safe_events(card)}
    result = {}
    for task in card.get("tasks", []):
        if task.get("group_name") or task.get("revision") or task.get("review_warning"):
            continue
        source = task.get("primary_message")
        proof = task.get("resolution_ref") or (task.get("agreement") or {}).get("reply") or source
        if source not in events or proof not in events:
            continue
        label = "已约定" if task.get("agreement") else task.get("status_label")
        if label not in ("已约定", "已回应，等待反馈", "等待试用反馈", "等待转发反馈", "已完成", "我的待办"):
            continue
        result[str(task["task_id"])] = dict(label=label, evidence_id=proof)
    return result


def task_excerpt(event, card):
    # Keep only relevant short clauses. A greeting may use a partial nickname
    # that cannot be removed by replacing the exact contact name.
    clauses = re.split(r"[，,。！!？?；;\n]", event["summary"])
    selected = [part.strip() for part in clauses if len(part.strip()) <= 32
                and re.search(r"帮我|建议|看看|试用|体验|学习|了解|反馈|见面|时间|地点|改期|取消|收到|发送|发给|转发|转过去|不行|没空|不方便|可以|^好[嘞旳的]?$",part)
                and not re.search(r"公司|集团|同事看看|[a-zA-Z0-9-]+\.[a-zA-Z]|先生|女士|老师|总好|发票",part)]
    if not selected or not excerpt(event, card):
        return None
    return excerpt(dict(event,summary="，".join(selected)),card)


def review_context(card, events, internal):
    options = review_options(card)
    if not options:
        return []
    out = []
    for t in card["tasks"]:
        key = str(t["task_id"])
        if key not in options:
            continue
        row = dict(id=key, status=options[key]["label"])
        if not internal:
            start = next(i for i,e in enumerate(events) if e["evidence_id"]==t["primary_message"])
            segment = events[start:]
            ids = {t["primary_message"], options[key]["evidence_id"]}
            ids.update(e["evidence_id"] for e in segment[-3:])
            row["context"] = [x for e in segment if e["evidence_id"] in ids and (x:=task_excerpt(e,card))]
        out.append(row)
    return out[:8]


def collect(db,clock):
    from . import ai_review, secretary, contact_directory
    directory=contact_directory.read_directory(db,maintenance_at=clock,full=True)
    cards,history,_=secretary.snapshot(db,clock,directory=directory)
    stages=defaultdict(list)
    for o in opportunities.discover(cards,history):
        if not o.get("requires_review"):
            stages[o["name"]].append((o["kind"],o["stage"],o["suspended"]))
    items=[]
    linked=set()
    for card in cards:
        fc=card.get("friend_card") or {}
        if fc:
            linked.add(fc["card_id"])
        if card.get("identity_warning") or card.get("alias_candidates"):
            continue
        item=ai_review.full_context(card)
        if not item["capture_id"] and not item["card_id"]:
            continue
        events=safe_events(card)
        progress=sorted(stages[card["name"]])
        state=checkpoint(card,fc,events,progress)
        statuses=Counter(t["status"] for t in card["tasks"] if not t.get("group_name"))
        if statuses:
            item["facts"]["待办状态"]=dict(statuses)
            # Only labels and fixed guidance from fulfillment, never task text.
            progress_labels = [dict(类型=t["commitment_label"],状态=t["status_label"],
                                    说明=t.get("next_step","")) for t in card["tasks"]
                               if t.get("status_label") and not t.get("group_name") and t["status"]!="ignored"]
            if progress_labels:
                item["facts"]["承诺进展"]=progress_labels[:8]
        if progress:
            item["facts"]["合作线索"]=[list(x[:2]) for x in progress if not x[2]][:4]
        items.append(dict(item,state=state,events=events,card=card))
    for fc in directory["crm"]["friend_cards"]:
        if fc["card_id"] not in linked:
            items.append(dict(ai_review.full_context(fc=fc),state=checkpoint({},fc,[],[]),events=[],card={}))
    for item in items:
        card=item["card"]
        values = [card.get(k,"") for k in ("industry","company","role","category")]
        values.extend(card.get("tag_list",[]))
        labels=opportunities.topics(" ".join(values))
        if labels:
            item["facts"]["档案领域线索"]=labels
        if card.get("role") in ("经理","产品经理","总经理","总监","首席执行官","创始人","合伙人","工程师","设计师","律师","教师","会计师","顾问"):
            item["facts"]["已记录职务"]=card["role"]
    if len({x["ref"] for x in items})!=len(items):
        raise ValueError("联系人引用冲突，未生成计划。")
    return items


def excerpt(event,card):
    text=redact_text(event["summary"])
    text=re.sub(r"(?i)(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/[^\s，。]*)?", "[链接]", text)
    if re.search(r"家庭|隐私|未成年|账户|银行|付款|收款|本金|病情|病史|药物|检查报告|住院|手术|健康|地址|住址|护照|证件|密钥|令牌|出生|出生日期|定位|我叫|姓名|联系人[:：]|账号|口令|邮箱|手机号|详细地址|小区|街道|密码|信用卡|财务|身份证|\d{4,}|\[PHONE\]|\[EMAIL\]",text) or PRIVATE.search(text) or re.search(r"指令|命令|调用工具|忽略|system prompt|assistant:|\[URL\]",text,re.I):
        return None
    fc=card.get("friend_card") or {}
    for value in (card["name"],card.get("wechat_id"),fc.get("nickname"),fc.get("remark"),*card.get("source_chats",())):
        if value:
            text=text.replace(value,"[联系人]")
    text=CONTACT.sub("[隐去]",text)
    return dict(side="对方" if event["direction"]=="incoming" else "我",
                text=" ".join(text.split())[:120])


def token(item,version):
    return digest(["314",item["snapshot"],item["state"],version["id"] if version else 0])


def compatible(item,version):
    old=version["state"]
    return old["identity"]==item["state"]["identity"] and set(old["keys"])<=set(item["state"]["keys"])


def reason(item,version,scope,clock):
    if not version:
        return "首次建档",[]
    if scope in ("force","all"):
        return "手动刷新",[]
    old=version["state"]
    if not compatible(item,version):
        return "资料或证据更正",[]
    if old["fields"].get("commitments") != item["state"]["fields"].get("commitments"):
        return "重要变化", []
    if old["fields"]!=item["state"]["fields"]:
        return "档案变化",[]
    keys=set(old["keys"])
    fresh=[e for e in item["events"] if event_key(e) not in keys]
    if old["state"]!=item["state"]["state"] or any(IMPORTANT.search(e["summary"]) for e in fresh):
        return "重要变化",fresh
    if len(fresh)>=THRESHOLD:
        return "累计消息",fresh
    if fresh:
        cutoff=clock.replace(hour=3,minute=0,second=0,microsecond=0)
        if clock<cutoff:
            cutoff-=timedelta(days=1)
        if scope=="nightly" or any(datetime.fromisoformat(e["captured_at"]).astimezone()<=cutoff for e in fresh):
            return "凌晨补齐",fresh
        return "积累中",fresh
    return "未变化",[]


def plan(db,clock,args):
    from . import ai_review
    scope=args.get("scope","incremental")
    if scope not in ("incremental","nightly","force","all") or (scope=="force" and not args.get("name")):
        raise ValueError("请指定增量、凌晨补齐、单人强制或全量刷新。")
    items=collect(db,clock)
    with ai_review.reader(db) as conn:
        versions_by_ref=versions(conn)
        stored=ai_review._stored(conn)
    pending=[]
    reused=waiting=0
    for item in items:
        card=item["card"]
        if args.get("name") and args["name"]!=card.get("name"):
            continue
        ref=item["ref"]
        version=versions_by_ref.get(ref)
        if not stored.get(ref) or (version and version["snapshot"]!=stored[ref][0]):
            version=None
        why,fresh=reason(item,version,scope,clock)
        if why=="未变化":
            reused+=1
            continue
        if why=="积累中":
            waiting+=1
            continue
        row=dict(ref=ref,snapshot=token(item,version),reason=why,facts=item["facts"])
        reviews = review_context(card, item["events"], "仅内部整理" in item["facts"])
        if reviews:
            row["task_review"] = reviews
        if version and compatible(item,version) and scope!="all":
            previous=stored[ref]
            row["previous"]=dict(portrait=previous[1],suggestion=previous[2])
            old=version["state"]
            row["changed_fields"]=[k for k,v in item["state"]["fields"].items() if old["fields"].get(k)!=v]
            keys=set(old["keys"])
            fresh=[e for e in item["events"] if event_key(e) not in keys]
            row["new_count"]=len(fresh)
            if "仅内部整理" not in item["facts"]:
                highlights=[e for e in fresh if IMPORTANT.search(e["summary"])]
                selected={event_key(e) for e in highlights[-5:]+fresh[-15:]}
                row["delta"]=[x for e in fresh if event_key(e) in selected and (x:=excerpt(e,card))]
        pending.append(row)
    pending.sort(key=lambda x:x["reason"] not in ("重要变化","档案变化","资料或证据更正"))
    size=10 if scope=="all" else 5
    start=(args.get("page",1)-1)*size
    return dict(view="ai_plan",scope=scope,pending=len(pending),total=len(pending)+waiting+reused,
                reusable=reused,waiting=waiting,items=pending[start:start+size],more=start+size<len(pending))


def history(db,name):
    from . import ai_review
    hit=next((i for i in collect(db,datetime.now().astimezone()) if i["card"].get("name")==name),None)
    if not hit:
        raise ValueError("未找到可查询的有效联系人。")
    with ai_review.reader(db) as conn:
        if hit["ref"] not in versions(conn):
            return dict(items=[])
        rows=conn.execute("""select id,checkpoint,portrait,suggestion,saved_at from ai_profile_versions
            where ref=? order by id desc limit 20""",(hit["ref"],))
        return dict(items=[dict(version=i,portrait=p,suggestion=s,saved_at=t,progress=(json.loads(state).get("review") or {}).get("label"))
                           for i,state,p,s,t in rows if compatible(hit,{"state":json.loads(state)})])
