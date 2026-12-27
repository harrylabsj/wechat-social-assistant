"""Recompute private, attributed evidence without persisting profile guesses."""
from collections import defaultdict
import re

from . import opportunities as business, task_extract
from .privacy import redact_text

_REPORTED = re.compile(r"转发|引用|代发|代问|广告|根据报道|他说|她说|听说|[「“”」]|(?:朋友|客户|同事|老板|他|她)(?:说|在|要|想|需要|负责|做)|假如|如果|https?://")
_PAST = re.compile(r"以前|之前|曾经|原来|过去|打算|计划转|准备转|即将|可能|已经离开")
_OWNER = r"(?:^|[，,：:\s])(?:我(?:们(?:的?(?:公司|团队))?)?|本人|本公司)(?:现在|目前|最近|主要|已经|正在|这边|一直|长期|也|刚刚|刚)?"
_SUPPLY = re.compile(_OWNER+r"(?:擅长|专注|从事|主营|负责|经营|在做|是做|可以(?:提供|做|帮)|能(?:提供|做|帮)|提供|做过|有.{0,5}经验)")
_DEMAND = re.compile(_OWNER+r"(?:有需求|需要|想找|想采购|在找|找一家|正在找|想了解|想试用|想买|要采购|希望采购|想上|打算买|想看看|想合作)")
_RELATION = re.compile(r"(?:^|[，,])(?:我们是|咱们是|我是你(?:的)?|我是您(?:的)?|我和你是|我跟你是)(?:以前的|老|大学|高中|初中|小学)?(同事|同学|校友|合作伙伴|客户|供应商|朋友)(?:[，,。！!\s]|$)")
_WITHDRAW = re.compile(r"不再(?:做|负责|提供|从事|经营)|已经离职|已离职|已转行|停止提供|不做了|不接了|没在做")
_DENY = re.compile(r"没有|暂不|不做|不负责|不能|不是|不提供|不擅长|并非|无法|不再|没做|不想|不需要|无需|尚未|还没|不确定")
_INTEREST = re.compile(_OWNER+r"(?:对.{1,22}感兴趣|关注|在研究|想学习|在学习|比较喜欢)")
_SWITCH = re.compile(r"^(?:我|本人)(?:最近|现在|目前|已|已经|刚)?(?:跳槽到|转到|转入|换到|入职了?|加入了?)([\w·（）()]{2,38}?(?:有限公司|公司|集团|银行|大学|研究院|医院|科技|事务所))(?=担任|做|负责|[，,。\s]|$)")
_POSITION = re.compile(r"^(?:我|本人)(?:目前|现在|最近|已|已经|刚)?(?:转任|升任|调任|晋升为|改任|转岗为)([\w]{1,16}(?:经理|总监|负责人|工程师|顾问|主管|总裁|主任|合伙人))(?=[，,。\s]|$)")


def _safe(event):
    return (event.get("direction") == "incoming" and not event.get("group_name")
            and event.get("kind") == "text" and event.get("extractable", True)
            and event.get("evidence_id") and event.get("summary")
            and not task_extract.INJECTION.search(event["summary"]))


def _order(event):
    return (event.get("message_date") or event.get("estimated_date") or event.get("capture_date") or "",
            event.get("message_at") or event.get("captured_at") or "")


def career_updates(events):
    for event in events:
        if not _safe(event):
            continue
        text = event["summary"].strip()
        if _REPORTED.search(text) or _PAST.search(text) or _DENY.search(text) or re.search("[？?]",text):
            continue
        for field, pattern in (("company",_SWITCH),("role",_POSITION)):
            m = pattern.search(text)
            if m:
                yield field, m[1], event["evidence_id"], event.get("captured_at"), "本人变更自述"


def derive(card):
    """Separate actual skills, expressed demand, relationships and mere mentions."""
    if card.get("identity_warning") or card.get("alias_candidates"):
        return {}
    rows = sorted((e for e in card.get("timeline",()) if _safe(e)),key=_order)
    groups = defaultdict(dict)
    mentions = defaultdict(set)
    for event in rows:
        text = event["summary"].strip()
        if len(text) > 600 or _REPORTED.search(text):
            continue
        labels = business.topics(text)
        if _WITHDRAW.search(text):
            for key in labels or list(groups["offers"]):
                groups["offers"].pop(key,None)
            continue
        if business.STOP.search(text):
            for key in labels or list(groups["needs"]):
                groups["needs"].pop(key,None)
            continue
        if _PAST.search(text) or _DENY.search(text) or business.SKIP.search(text):
            continue
        def note(kind, label):
            groups[kind][label] = dict(label=label, evidence_id=event["evidence_id"],
                excerpt=redact_text(text)[:100], date=event.get("message_date"),
                estimate=event.get("estimated_date"), observed=event.get("capture_date"))
        if not re.search("[?？]",text):
            if relation := _RELATION.search(text):
                note("relationship",relation[1])
        for part in re.split(r"[，,。；;！!\n]", text):
            domains = business.topics(part)
            for domain in domains:
                mentions[domain].add(re.sub(r"[\s，。!?？]+","",part).casefold())
                note("topics",domain)
                if _DEMAND.search(part):
                    note("needs",domain)
                elif _INTEREST.search(part):
                    note("interests",domain)
                elif _SUPPLY.search(part) and not re.search(r"需求|找人|需要|招聘|能否|想找|[？?]",part):
                    note("offers",domain)
    for label, row in groups["topics"].items():
        row["distinct_mentions"] = len(mentions[label])
    return {k:sorted(v.values(),key=lambda x:(x.get("date") or x.get("estimate") or x.get("observed") or "",
                                             x.get("distinct_mentions",0)),reverse=True)[:5]
            for k,v in groups.items() if v}


def inventory(cards):
    results=[]
    for card in cards:
        if not business.eligible(card):
            continue
        signals = derive(card)
        changes = [dict(field=p["field"],label=p["label"],value=p["value"],
                        evidence_id=p.get("evidence_id"),prior=p.get("current") or p["history"][-1]["value"])
                   for p in card.get("profile_candidates",()) if p.get("current") or p.get("history")]
        if changes:
            signals["changes"] = changes
        if signals:
            results.append(dict(name=card["name"],signals=signals))
    return results


def related(cards, query):
    """Low-confidence search supplements. These never enter business.pairings."""
    requested = set(business.topics(query))
    results=[]
    for entry in inventory(cards):
        signals=entry["signals"]
        for key,label in (("offers","本人能力自述"),("interests","本人关注"),("needs","对方有需求"),("topics","仅聊过此话题")):
            hits=[r for r in signals.get(key,[]) if r["label"] in requested or query.casefold() in r["excerpt"].casefold()]
            if hits:
                results.append(dict(name=entry["name"],matched=[h["label"] for h in hits],
                                    evidence=hits[:3],priority=label,reason="仅作检索参考，未核实当前能力",level=key))
                break
    return results
