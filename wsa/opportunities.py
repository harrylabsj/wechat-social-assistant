"""Evidence-scoped commercial signals, resource matching and relationship paths."""
from datetime import date, timedelta
import re
from . import task_extract
from .governance import digest
from .privacy import redact_text

DOMAINS = {
    "人工智能": r"人工智能|智能体|大模型|智能助手|(?:^|[^a-z])AI(?![a-z])",
    "零售": r"连锁|便利店|门店|零售|商超",
    "经营报表": r"数据分析|经营分析|报表|BI系统|数据看板",
    "医疗": r"医疗|医院|医药|药店|健康管理",
    "企业软件": r"企业软件|数字化|信息化|ERP|SaaS|CRM|管理系统",
    "电商": r"电商|直播带货|跨境|网店",
    "物流": r"物流|仓储|配送|货运|供应链",
    "招聘": r"招聘|人才|猎头",
    "教育": r"教育|培训|课程",
    "财税": r"财税|财务|会计|审计",
    "法律": r"律所|律师|法律|法务",
    "营销": r"品牌|营销|广告|获客",
    "生产制造": r"工厂|制造|工业|生产线",
}
SIGNALS = [
    ("询价", r"报价|报个价|报一下价|询价|怎么收费|多少钱|费用多少|什么价格|价格表|价格如何|预算多少", 85, "先确认数量、范围和预算，再决定是否报价"),
    ("演示试用", r"演示|试用|体验一下|看看产品|安排.{0,5}介绍", 82, "核实使用场景和参与人，再商定演示时间"),
    ("转介绍",r"介绍.{0,9}(?:给你|客户|资源)|我认识.{0,15}(?:需要|找|想)|推荐.{0,8}(?:供应商|客户)|帮你对接",68,"先征得双方同意，再交换必要信息"),
    ("合作", r"一起做|一起推进|合作|联合开发|渠道代理|共同拓展|找合伙人",64,"核对合作目标、分工和决策人"),
    ("采购需求", r"需要|想上|想找|计划上|正在找|在找|想采购|要采购|打算买|有需求|有没有.{0,15}(?:工具|系统|服务|方案)",55,"确认需求是否仍有效及预期时间"),
]
SUPPLY = re.compile(r"(?:我|我们|本人|本公司|团队).{0,16}(?:擅长|专注|从事|负责|主营|提供|做了|做过|在做|是做|可以做|能做|有.{0,4}经验|经营(?!报表|分析|数据)|能帮|可以帮)")
STOP = re.compile(r"不再需要|不需要|不用了|暂时不用|先不用|不用联系|不要联系|不感兴趣|已找到|不采购|先不做|不考虑|没有需求|没需求|不想|取消|放弃|别联系|暂缓|暂停|已解决|已经采购|已成交|已签约|不合作|暂时不|无需")
SKIP = re.compile(r"如果|假如|转发|群发|广告推广|扫码|加群|拉票|求助力|验证码|银行卡|住院|病情|诊断|手术|[“「]|他说|她说|听说|我不是|不做|不提供")
def _moment(e):
    return date.fromisoformat(e.get("message_date") or e.get("estimated_date") or e["capture_date"])


def topics(text):
    return [k for k,p in DOMAINS.items() if re.search(p,text,re.I)]


def eligible(card):
    return not (card.get("outreach_paused") or card.get("identity_warning") or card.get("alias_candidates")
                or card.get("maintenance",{}).get("health_state")=="exempt")


def incoming(card):
    return [e for e in card["timeline"] if e["direction"]=="incoming" and not e.get("group_name")
            and e["kind"]=="text" and e["extractable"] and not task_extract.INJECTION.search(e["summary"])
            and not SKIP.search(e["summary"])]


def proof(event, trigger=None):
    text=redact_text(event["summary"])
    start=max(0, trigger.start()-40) if trigger else 0
    return dict(evidence_id=event["evidence_id"],capture_id=event["capture_id"],
                excerpt=("…" if start else "")+text[start:start+120],date=event["message_date"],
                estimated_date=event["estimated_date"],observed=event["capture_date"])


def signal_strength(kind, text, trigger):
    """A word in a quote, promotion or status update is not a buying request."""
    left=max(text.rfind(c,0,trigger.start()) for c in "。！？!?；;\n")+1
    right=re.search(r"[。！？!?；;\n]",text[trigger.end():])
    clause=text[left:trigger.end()+right.end() if right else None]
    if re.search(r"限时|原价|特价|欢迎咨询|扫码|加盟热线|招商|优惠价|仅售|立即报名", text):
        return False
    if re.search(r"(?:无需|不再|没有|并非|不是|不用|不想|暂不).{0,6}(?:询价|报价|合作|试用|演示|采购)", clause):
        return False
    if re.search(r"(?:朋友|同事|客户|他们|别人|对方)(?:说|问|在找|需要|想买|想采购|要买)|(?:这顿饭|打车|车票|午饭|晚饭|房租|红包|电影票|外卖).{0,12}(?:多少钱|费用|价格)",clause):
        return False
    if kind=="采购需求":
        return bool(re.search(r"(?:我们?|本人|本公司|团队|这边).{0,10}(?:需要|想上|想找|在找|想采购|要采购|打算买|计划上|有需求)|(?:^|[，,])(?:需要|想找|想采购|求购|有没有|正在找)|请问.{0,12}有没有",clause))
    if kind=="询价":
        if re.search(r"(?:给[你您]|帮[你您]|我来|我可以|我可以给您).{0,8}报(?:个|一下)?价",clause):
            return False
        if re.search(r"报价(?:已|发给|给你|给您)|报价单.{0,8}(?:发|收|附件)|已.{0,5}报价|报过价|我们的报价|我方报价|按报价|收到.{0,5}报价|报价含税|报价如下",clause):
            return False
        return bool(re.search(r"怎么收费|多少钱|费用多少|什么价格|价格如何|预算多少|询价|(?:请|帮我|麻烦|能否|能不能|方便|给我).{0,10}报(?:个|一下)价|"
                              r"(?:请|想要|希望|能否|需要|麻烦|给我|给我们|提供一下|发我).{0,16}(?:报价|价格表)|"
                              r"(?:报价|价格表).{0,10}(?:多少|怎么|发我|给我|能否|可以发|方便发|能发|有吗)",clause))
    if kind=="合作":
        return bool(re.search(r"想|希望|有意|能否|可以|一起推进|我们一起做|共同拓展|找合伙人|寻求|要不要|怎么合作|谈谈合作",clause))
    if kind=="演示试用":
        return bool(re.search(r"想|能|请|安排|希望|看看产品|申请|需要|方便|可以|体验一下|给我",clause))
    return True


def explicit_signal(kind,text):
    pattern=next(s[1] for s in SIGNALS if s[0]==kind)
    return any(signal_strength(kind,text,m) for m in re.finditer(pattern,text))


class DiscoveryCache:
    """Desk-local only. Validate all inputs, then reuse unchanged commercial threads."""
    def __init__(self):
        self.entries = {}

    def discover(self,cards,history,*,all_signals=False):
        from copy import deepcopy
        decisions = {}
        for key, value in history.items():
            if key[2]=="opportunity":
                decisions.setdefault(key[0],[]).append((key,value))
        result=[]
        for card in cards:
            if not eligible(card):
                continue
            events=incoming(card)
            if not events:
                continue
            fingerprint=digest([card["name"],card.get("company"),events,all_signals,
                                any(t.get("lifecycle_hint") for t in card.get("tasks",())),
                                [decisions.get(e["capture_id"]) for e in events]])
            if fingerprint not in self.entries:
                if len(self.entries)>=512:
                    self.entries.pop(next(iter(self.entries)))
                self.entries[fingerprint]=discover([card],history,all_signals=all_signals)
            result.extend(deepcopy(self.entries[fingerprint]))
        return sorted(result,key=lambda r:(not r["active"],r["due"] or "9999",-r["score"],r["name"]))


def discover(cards,history, *, all_signals=False):
    found=[]
    for c in cards:
        if not eligible(c):
            continue
        groups={}
        context=[]
        previous=None
        for e in sorted(incoming(c),key=_moment):
            current=_moment(e)
            if previous and current-previous>timedelta(days=7):
                context=[]
            previous=current
            text=e["summary"]
            tags=topics(text)
            if STOP.search(text):
                for row in groups.values():
                    if not tags or set(tags)&set(row["topics"]):
                        row.update(suspended=True,stop_evidence=proof(e))
                context=[]
                continue
            if tags:
                context=tags
            if re.search(r"做过|曾经|当年|以前|已合作|过去合作|过去曾|签过|已试用|试用过|已经演示",text):
                continue
            if SUPPLY.search(text) and not re.search(r"请|能否|想找|采购|一起做|合作|[?？]",text):
                continue
            hit=next((s for s in SIGNALS if re.search(s[1],text)),None)
            if not hit:
                continue
            kind,pattern,score,step=hit
            triggers=list(re.finditer(pattern,text))
            trigger=next((m for m in triggers if signal_strength(kind,text,m)),None)
            if not trigger:
                trigger=triggers[0]
                score=20
                step="仅有关键词，先核实需求方和意向"
            if kind=="采购需求" and not tags and not re.search(r"供应商|系统|产品|采购|工具|业务|软件",text):
                continue
            if kind=="询价" and re.search(r"(?:我|我们).{0,6}(?:给你|发你|提供|已发|做好).{0,6}报价",text):
                continue
            direct_topics = list(tags)
            tags=tags or context
            oid="opp_"+digest([c["name"],e["capture_id"],e["evidence_id"]])[:18]
            saved=history.get((e["capture_id"],oid,"opportunity"),{})
            # A prior user decision is a durable boundary. Never fold it into
            # another record, even when both opportunities have the same topic.
            related = []
            if not saved.get("value"):
                for key, candidate in groups.items():
                    if candidate["suspended"] or candidate["stage"] in ("已关闭","已成交"):
                        continue
                    last = candidate["last_date"] or candidate["last_estimate"] or candidate["last_observed"]
                    if not 0 <= (current - date.fromisoformat(last)).days <= 30:
                        continue
                    if tags:
                        if set(tags) & set(candidate["topics"]):
                            related.append(key)
                    elif (not candidate["topics"] and kind == candidate["kind"]
                          and score < 50 and candidate["score"] < 50 and not candidate["reviewed_at"]):
                        # Generic mentions are one weak thread, never one inferred deal per line.
                        related.append(key)
            key = related[0] if len(related)==1 else oid
            if key not in groups:
                override=saved.get("value") or {}
                groups[key]=dict(id=oid,name=c["name"],company=c.get("company",""),topics=tags,
                    kind=kind,stage=override.get("stage","待核实"),score=score,suspended=False,
                    evidence_id=e["evidence_id"],capture_id=e["capture_id"],signals=[],
                    next_step=override.get("next_step") or step,due=override.get("due"),
                    reviewed_at=saved.get("at"),created_date=e["message_date"],first_observed=e["capture_date"])
                found.append(groups[key])
            row=groups[key]
            signal = dict(signal=kind, **proof(e,trigger))
            if score>=row["score"]:
                row["primary_signal"] = signal
            if score>=50:
                references = row.setdefault("demand_evidence", {})
                for label in direct_topics:
                    references[label] = signal
                row["demand_topics"] = sorted(references)
            if score>=row["score"]:
                row["kind"],row["score"]=kind,score
                if not row["reviewed_at"]:
                    row["next_step"]=step
            row["topics"]=sorted(set(row["topics"])|set(tags))
            row["signals"].append(signal)
            row["last_date"]=e["message_date"]
            row["last_estimate"]=e["estimated_date"]
            row["last_observed"]=e["capture_date"]
        for row in groups.values():
            if any(t.get("lifecycle_hint") for t in c.get("tasks",())):
                row["requires_review"]=True
    for row in found:
        row["signal_count"]=len(row["signals"])
        row.setdefault("demand_topics", [])
        row["last_evidence"] = row["signals"][-1]
        row["weak_signal"]=row["score"]<50 and row["stage"]=="待核实"
        row["active"]=not row["weak_signal"] and not row["suspended"] and row["stage"] not in ("已成交","已关闭")
        if not row["active"]:
            row["next_step"]=("仅有关键词，先核实需求方和意向" if row["weak_signal"] and not row["suspended"]
                              else "已暂停推进，需复核原话及阶段")
        elif row.get("requires_review"):
            row["next_step"]="先核实相关待办进展，避免重复联系"
        row["intent"]="高" if row["score"]>=80 else "中" if row["score"]>=60 else "待核实"
        row["reason"]=("关键词线索" if row["weak_signal"] else row["kind"]+"信号")+"，依据 "+str(len(row["signals"]))+" 条对方私聊"
        if not all_signals:
            row["signals"]=row["signals"][-5:]
    return sorted(found,key=lambda r:(not r["active"],r["due"] or "9999",-r["score"],r["name"]))


def by_contact(rows):
    """Group already identity-checked directory entries before pagination."""
    contacts = {}
    for row in rows:
        entry = contacts.setdefault(row["name"], dict(name=row["name"], company=row["company"],
                                    opportunities=[], signal_count=0, latest=None))
        entry["opportunities"].append(row)
        entry["signal_count"] += row["signal_count"]
        entry["latest"] = max(entry["latest"] or "", row["last_observed"])
    summary = dict(contacts=len(contacts), active=sum(r["active"] for r in rows),
                   weak=sum(r["weak_signal"] for r in rows),
                   signals=sum(r["signal_count"] for r in rows))
    return list(contacts.values()), summary


def resources(cards):
    rows=[]
    for c in cards:
        if not eligible(c):
            continue
        fields={k:c.get(k) for k in ("industry","company","role","category") if c.get(k)}
        if c.get("tag_list"):
            fields["tags"]="、".join(c["tag_list"])
        confirmed=" ".join(fields.values())
        from .profile_signals import derive
        signals = derive(c)
        clues = {row["label"]: row for row in signals.get("offers", [])}
        tags=sorted(set(topics(confirmed))|set(clues))
        if fields or tags:
            rows.append(dict(name=c["name"],fields=fields,topics=tags,clues=clues,
                             priority=c["priority"],last_interaction=c.get("last_interaction_at")))
    return rows


def match(pool,query,exclude=None):
    q=query.strip().casefold()
    requested=set(topics(q))
    out=[]
    for r in pool:
        if r["name"]==exclude:
            continue
        shared=sorted(requested.intersection(r["topics"]))
        fields={k:v for k,v in r["fields"].items() if q in v.casefold() or set(topics(v))&requested}
        if not shared and not fields:
            continue
        score=30*len(shared)+15*len(fields)+{"核心":5,"重要":3}.get(r["priority"],0)
        out.append(dict(name=r["name"],score=score,matched=shared,confirmed=fields,
                        evidence=[r["clues"][k] for k in shared if k in r["clues"]][:3],
                        priority=r["priority"],last_interaction=r["last_interaction"],
                        reason="档案或自述与需求相关，需核实当前能力及介绍意愿"))
    return sorted(out,key=lambda r:(-r["score"],r["name"]))


def pairings(opps,pool):
    out=[]
    for o in opps:
        demand = o.get("demand_topics",o["topics"])
        if not o["active"] or not demand or o.get("requires_review"):
            continue
        count=0
        for r in match(pool," ".join(demand),o["name"]):
            specific=set(demand)-{"企业软件","人工智能"}
            if specific and not specific.intersection(r["matched"]):
                continue
            supplied = {hit["label"] for hit in r["evidence"]}
            supplied.update(topics(" ".join(v for k,v in r["confirmed"].items() if k in ("role","tags"))))
            shared = _specific_overlap(demand,supplied)
            if not shared:
                continue
            if count>=3:
                break
            count+=1
            proof_by_topic = o.get("demand_evidence",{})
            need_proof = proof_by_topic.get(shared[0]) or o.get("primary_signal") or o["signals"][-1]
            out.append(dict(need=o["name"],provider=r["name"],opportunity=o["id"],
                            matched=shared,reason=r["reason"],score=r["score"],
                            need_evidence=need_proof,provider_evidence=[e for e in r["evidence"] if e["label"] in shared],confirmed=r["confirmed"]))
    distinct={}
    for pair in sorted(out,key=lambda r:-r["score"]):
        key=(pair["need"],pair["provider"])
        if key in distinct:
            other=distinct[key]
            other["matched"]=sorted(set(other["matched"])|set(pair["matched"]))
            other["opportunities"].append(pair["opportunity"])
            other["links"].append(pair)
        else:
            distinct[key]=dict(pair,opportunities=[pair["opportunity"]],links=[pair])
    return list(distinct.values())


def pipeline(rows, today):
    """One bucket per opportunity. Past and declined items keep their evidence."""
    for row in rows:
        row["bucket"] = (
            "closed" if row["stage"] in ("已关闭","已成交") else
            "paused" if row["suspended"] or row.get("requires_review") else
            "weak" if row["weak_signal"] else
            "due" if row["due"] and row["due"] <= today.isoformat() else "active"
        )
    order = {"due":0,"active":1,"paused":2,"closed":3,"weak":4}
    return sorted(rows, key=lambda r:(order[r["bucket"]],r["due"] or "9999",-r["score"],r["name"]))


def _specific_overlap(terms, supplied):
    shared = set(terms) & set(supplied)
    specific = set(terms) - {"人工智能","企业软件"}
    return sorted(shared) if not specific or shared & specific else []


def personal(rows, pool, mode, query):
    """Queries describe the user's own need or offer for this request only."""
    terms = topics(query)
    if mode not in ("need","offer") or not terms or STOP.search(query) or task_extract.INJECTION.search(query):
        raise ValueError("请说明要找或能提供的具体领域，例如零售报表、物流或企业软件。")
    found = {}
    if mode == "need":
        for r in match(pool,query):
            eligible_fields = {k:v for k,v in r["confirmed"].items() if k in ("role","tags")}
            supplies = {e["label"] for e in r["evidence"]}
            supplies.update(topics(" ".join(eligible_fields.values())))
            shared = _specific_overlap(terms,supplies)
            if shared:
                found[r["name"]] = dict(name=r["name"],matched=shared,
                    evidence=r["evidence"],confirmed=eligible_fields,level="offers" if r["evidence"] else "confirmed")
    else:
        for o in rows:
            if not o["active"] or o.get("requires_review"):
                continue
            shared = _specific_overlap(terms,o["demand_topics"])
            if shared:
                item = found.setdefault(o["name"],dict(name=o["name"],matched=[],evidence=[],level="needs"))
                item["matched"] = sorted(set(item["matched"]) | set(shared))
                item["evidence"].append(o["demand_evidence"][shared[0]])
    for item in found.values():
        subject="、".join(item["matched"])
        item["draft"] = (f"我在找{subject}方面的支持，方便聊聊你目前能提供的服务吗？"
                         if mode=="need" else f"上次提到的{subject}需求现在还有吗？方便的话，想和你核对一下具体场景。")
        item["sent"] = False
    return list(found.values())


def introduction(pairs, need, provider):
    pair = next((p for p in pairs if p["need"]==need and p["provider"]==provider),None)
    if pair is None:
        raise ValueError("当前没有这组可核实的供需匹配，请刷新。")
    theme = "、".join(pair["matched"])
    return dict(view="introduction",sent=False,consent_required=True,
                need_draft=f"之前聊到的{theme}，你还需要支持吗？如果愿意，我可以先帮你问问，再征求双方意见。",
                provider_draft=f"有朋友在了解{theme}，你目前方便接洽吗？双方都同意后我再介绍。")
