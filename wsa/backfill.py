"""Read-time archive inventory. Candidates never silently overwrite confirmed CRM data."""
from __future__ import annotations

from collections import Counter, defaultdict
import re
import unicodedata

from . import task_extract
from .privacy import redact_text

LABELS = {"company":"公司", "role":"职务", "industry":"行业", "region":"地区", "context":"认识渠道"}
_SEP = re.compile(r"[｜|·•/／,，;；()（）_—\s-]+")
_ORG = re.compile(r"[\w·（）()]{2,40}(?:公司|集团|银行|大学|研究院|医院|事务所|工作室|科技|网络|商贸|实业|协会|传媒|学校|酒店|律所|基金|药房|超市|便利店)")
_ROLE = re.compile(r"(?:[\u4e00-\u9fff]{0,7}(?:经理|总监|工程师|负责人|合伙人|创始人|董事长|设计师|主管|顾问|主任|总裁|教授|律师|医生|老师|会计师|店长|校长|总编|运营官|执行官)|CEO|CTO|CIO|COO|CFO)", re.I)
_BAD = re.compile(r"我们|他人|以前|原来|曾经|朋友|客户|准备|即将|推荐|如果|希望|想要|听说|已经离|不再|不是|引荐|介绍一下|[?？“”「」]|转发|招聘|候选人")
_DECL = re.compile(r"(?:^|[，,；;。\n])\s*(?:我的|本人|我所在的)?(任职公司|公司|单位|职位|职务|行业|常驻地|工作地|所在地|地区)\s*[:：]\s*([^,，;；。\n]{2,44})")
_FIELDS = {"任职公司":"company","公司":"company","单位":"company","职务":"role","职位":"role",
           "行业":"industry","所在地":"region","工作地":"region","常驻地":"region","地区":"region"}


def _safe(value):
    return (2<=len(value)<=44 and redact_text(value)==value and
            not re.search(r"\d{6}|[<>\[\]{}@]|https?://|[\x00-\x1f]",value)
            and not _BAD.search(value) and not task_extract.INJECTION.search(value))


def _from_label(text):
    pieces=_SEP.split(unicodedata.normalize("NFKC",text or "").strip())
    if len(pieces)<2 or len(pieces)>6:
        return
    for token in pieces:
        if not _safe(token):
            continue
        if _ORG.fullmatch(token):
            yield "company",token
        elif _ROLE.fullmatch(token) and not _ORG.search(token):
            yield "role",token


def claims(card,events):
    """Separate lower-confidence name clues from explicit self descriptions."""
    name=card["name"]
    for field,value in _from_label(name):
        yield field,value,"name",None,"会话名称线索"
    fc=card.get("friend_card") or {}
    if fc:
        stamp=fc["source"].get("updated_at")
        for key in ("remark","nickname"):
            for field,value in _from_label(fc.get(key)):
                yield field,value,fc["card_id"],stamp,"资料卡名称线索"
        source=(fc.get("source_info") or "").strip()
        from .crm import safe_origin
        if safe_origin(source):
            yield "context",source,fc["card_id"],stamp,"资料卡添加来源"
    for e in events:
        text=e["summary"]
        if _BAD.search(text) or len(text)>240:
            continue
        ref=e["evidence_id"]
        at=e.get("message_at") or e.get("message_date") or e.get("estimated_date") or e["captured_at"]
        # A forwarded third-party business card must not become an employment fact.
        own=bool(re.search(r"我是|我叫|本人|我的(?:公司|单位|职位|职务|行业|工作地)|我所在的",text))
        if own:
            for label,val in _DECL.findall(text):
                field=_FIELDS[label]
                val=val.strip()
                if _safe(val) and (field not in ("industry","region") or len(val)<=16):
                    yield field,val,ref,at,"私聊自述字段"
        for m in re.finditer(r"(?:^|[，,。；;])(?:我(?:目前|现在)?(?:在|就职于|任职于|供职于|加入了?)|我的单位是)([\w·（）()]{2,36})(?:任职|上班|工作|担任|，|。|$)",text):
            val=m[1].removesuffix("工作").removesuffix("上班").removesuffix("任职")
            if _safe(val) and _ORG.fullmatch(val):
                yield "company",val,ref,at,"私聊任职自述"
        for m in re.finditer(r"(?:^|[，,。；;])我(?:目前|现在)?(?:主要)?(?:做的是|从事的是|从事|是做)([\u4e00-\u9fffA-Za-z]{2,12}?)(?:这一行|行业|领域|的[，,。]|的$)",text):
            val=m[1]
            if _safe(val) and not re.search("介绍|工作|发给|项目|负责|安排|培训班",val):
                yield "industry",val,ref,at,"私聊行业自述"


def stats(events):
    from .opportunities import topics
    rows=[e for e in events if not e.get("group_name") and e["direction"]=="incoming"]
    counts=Counter()
    days=set()
    themes=defaultdict(list)
    for e in rows:
        counts["exact" if e["message_at"] else "day" if e["message_date"] else
               "estimated" if e["estimated_date"] else "unknown"]+=1
        if e["message_date"]:
            days.add(e["message_date"])
        if e["kind"]!="text" or not e.get("extractable") or task_extract.INJECTION.search(e["summary"]):
            continue
        for label in topics(e["summary"]):
            themes[label].append(e["evidence_id"])
    return dict(incoming=len(rows),exact=counts["exact"],date_only=counts["day"],estimated=counts["estimated"],
                unknown=counts["unknown"],first_date=min(days,default=None),last_date=max(days,default=None),
                observed_days=len({e["capture_date"] for e in rows}),
                topics=[dict(label=k,count=len(v),evidence_id=v[-1]) for k,v in
                        sorted(themes.items(),key=lambda pair:-len(pair[1]))[:5]])


def archive(db,args,*,directory=None):
    from .contact_directory import read_directory
    from . import profile_advisor
    from contextlib import closing
    import sqlite3
    from pathlib import Path
    data=(directory or read_directory(db,full=True))["crm"]
    # Only pass private, attributed messages to the existing suggestion engine.
    proposals=defaultdict(list)
    with closing(sqlite3.connect(Path(db).resolve().as_uri()+"?mode=ro",uri=True)) as conn:
        conn.row_factory=sqlite3.Row
        conn.execute("pragma query_only=on")
        conn.execute("begin")
        ready=[dict(c,timeline=[dict(e,summary=e["summary"][:240]) for e in c["timeline"]])
               for c in data["contacts"] if not c["identity_warning"] and not c["alias_candidates"]]
        valid_evidence={c["name"]:{e["evidence_id"] for e in c["timeline"] if not e.get("group_name")
                        and e["direction"]!="unknown" and e["kind"]=="text"
                        and not task_extract.INJECTION.search(e["summary"])} for c in ready}
        for hint in profile_advisor.directory_suggestions(db,conn=conn,cards=ready,provider="rules"):
            if not set(hint["all_evidence_ids"]) <= valid_evidence[hint["name"]]:
                continue
            if hint["field"] not in ("category","tag") or hint["conflicts"]:
                continue
            if hint["field"]=="tag" and "tags" in profile_advisor.cleared_fields(conn,hint["name"]):
                continue
            proposals[hint["name"]].append(dict(field=hint["field"],value=hint["value"],
                label="分类" if hint["field"]=="category" else "标签",source="历史私聊规则",
                confidence="待核实",evidence_id=hint["evidence_refs"][-1],
                suggestion_id=hint["suggestion_id"]))
    linked=set()
    rows=[]
    for c in data["contacts"]:
        fc=c.get("friend_card") or {}
        if fc:
            linked.add(fc["card_id"])
        conflict=bool(c.get("identity_warning") or c.get("alias_candidates"))
        changes=[] if conflict else [*c["profile_candidates"],*proposals[c["name"]]]
        conflicts = [x for x in changes if x.get("conflict")]
        state=("conflict" if conflict else "review" if conflicts else
               "partial" if any(c.get(k) for k in LABELS) or c.get("tag_list") or c.get("category") else "missing")
        record=dict(name=c["name"],person_ref=profile_advisor.person_ref(c["name"]),state=state,card_id=fc.get("card_id"),
                    confirmed={k:c[k] for k in (*LABELS,"category","tag_list") if c.get(k)},candidates=changes,
                    missing=[k for k in LABELS if not c.get(k)],history=stats(c["timeline"]),
                    warning=c["identity_warning"] or ("有别名线索，先核实身份" if conflict else ""))
        rows.append(record)
    for fc in data["friend_cards"]:
        if fc["card_id"] in linked:
            continue
        rows.append(dict(name=fc["display_name"] or fc["nickname"],state="independent",card_id=fc["card_id"],
                         confirmed={},candidates=[],missing=[],history=None,
                         card_fields=[k for k in ("region","source_info","added_date","tags","phone","wechat_id","signature")
                                      if fc.get(k)],warning="未唯一关联私聊，保留独立资料卡"))
    counts=Counter(r["state"] for r in rows)
    summary=dict(contacts=len(data["contacts"]),cards=len(data["friend_cards"]),linked=len(linked),
                 independent=counts["independent"],review=counts["review"],conflict=counts["conflict"],
                 partial=counts["partial"],missing=counts["missing"],
                 candidates=sum(len(r["candidates"]) for r in rows),
                 fields=dict(Counter(x["field"] for r in rows for x in r["candidates"])),
                 with_topics=sum(bool(r["history"] and r["history"]["topics"]) for r in rows),
                 incoming=sum(r["history"]["incoming"] for r in rows if r["history"]))
    if args["view"]=="archive_summary":
        return summary
    state=args.get("state","all")
    order=("conflict","review","partial","missing","independent")
    if state not in (*order,"all","topics"):
        raise ValueError("建档筛选条件无效。")
    if args.get("field") and args["field"] not in (*LABELS,"category","tag"):
        raise ValueError("请核对建档字段。")
    if state=="topics":
        rows=[r for r in rows if r["history"] and r["history"]["topics"]]
    elif state!="all":
        rows=[r for r in rows if r["state"]==state]
    if state == "review":
        for row in rows:
            row["candidates"] = [x for x in row["candidates"] if x.get("conflict")]
    if args.get("field"):
        rows=[r for r in rows if any(x["field"]==args["field"] for x in r["candidates"])]
    if args.get("name"):
        rows=[r for r in rows if r["name"]==args["name"]]
    rows.sort(key=lambda r:(order.index(r["state"]),-len(r["candidates"]),r["name"]))
    page=args.get("page",1)
    return dict(view="archive",summary=summary,items=rows[(page-1)*20:page*20],page=page,
                total=len(rows),more=len(rows)>page*20)
