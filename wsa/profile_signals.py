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


_DIRECT_INTEREST = re.compile(r"我(?:最近|一直|也)?对([^，,。；;？?\n]{1,20})(?:很|特别|比较)?(?:感兴趣|有兴趣)")
_INTRO = re.compile(r"(?:^|[，,。；;\n])(?:我(?:们)?(?:公司|团队)?(?:目前|现在)?(?:主做|主营|主要做)|主做)([^。；;！!？?\n]{2,48})")
_INVITE = re.compile(r"邀请|报名|举办|出席|参会|参加.{0,10}(?:会|沙龙|活动)|想了解.{0,30}[?？].{0,6}\d+月\d+日",re.S)
_ARTICLE = re.compile(r"公众号|阅读原文|笔记侠|点击查看|文章来源|点击蓝字|转自|全文阅读")
_LIMITS = re.compile(r"别再|不要联系|不用联系|没兴趣|不感兴趣|先不聊|不方便|已离职|已转行")


def _identity_facts(card):
    # Values explicitly recorded in the profile outrank name-derived suggestions.
    return [redact_text(card[k])[:36] for k in ("company","role","industry","region")
            if card.get(k) and redact_text(card[k])==card[k] and not task_extract.INJECTION.search(card[k])]


def _specific(text, labels):
    if "人工智能" in labels and re.search(r"跨境|出海",text):
        return "AI 在跨境业务中的应用"
    if "人工智能" in labels and re.search(r"动漫|漫剧|短剧",text):
        return "AI 与短剧制作"
    if "人工智能" in labels and re.search(r"模型|Claude|GPT|DeepSeek",text,re.I):
        return "AI 模型的实际使用"
    if "电商" in labels and "办公" in text:
        return "办公电商"
    return "、".join(labels[:2])


def insight(card, signals, opportunities=()):
    """One evidence-linked observation and at most one next step per person."""
    if not business.eligible(card):
        return {}
    private = sorted([e for e in card["timeline"] if _safe(e)],key=_order)
    by_id = {e["evidence_id"]: e for e in private}
    facts = _identity_facts(card)
    latest = private[-1]["summary"] if private else ""
    stopped = bool(business.STOP.search(latest) or _LIMITS.search(latest))
    blocked = stopped or any(t.get("lifecycle_hint") or t.get("review_warning")
                              for t in card.get("tasks",[]) if not t.get("group_name"))
    active = next((o for o in opportunities if o["active"] and not o.get("requires_review")
                   and o["primary_signal"]["evidence_id"] in by_id),None)

    def result(kind, summary, ref=None, suggestion=None, cooperation=False):
        info = dict(kind=kind, portrait=summary, evidence_id=ref if ref in by_id else None)
        if facts:
            info["identity"] = " · ".join(facts)
        later = [e for e in private if ref in by_id and _order(e)>_order(by_id[ref])]
        if suggestion and not blocked and not any(
                business.STOP.search(e["summary"]) or _LIMITS.search(e["summary"]) or
                _WITHDRAW.search(e["summary"]) for e in later):
            info["suggestion"] = suggestion
            info["advice_kind"] = "合作推进" if cooperation else "交流切入"
        return info

    if signals.get("changes"):
        item=signals["changes"][0]
        return result("资料待核对",f"{item['label']}有变化线索：{item['prior']} → {item['value']}。",item["evidence_id"],
                      "先向本人核实这项变化，再讨论合作。")
    if active and not stopped:
        proof = active["primary_signal"]
        text = by_id[proof["evidence_id"]]["summary"]
        labels = business.topics(text)
        if not _REPORTED.search(text) and not _ARTICLE.search(text) and not _INVITE.search(text):
            subject = _specific(text,labels)
            about = "围绕"+subject if subject else ""
            phrase = {"询价":"询问了价格","采购需求":"表达了采购或选型需求","演示试用":"提出演示或试用意向",
                      "合作":"提出合作意向","转介绍":"提到资源对接"}[active["kind"]]
            next_step = active["next_step"]
            if active["due"]:
                next_step = "跟进日 "+active["due"]+" · "+next_step
            return result("合作线索",f"对方{about}{phrase}。",proof["evidence_id"],next_step,True)

    for key in ("needs","offers","interests","relationship","topics"):
        rows=signals.get(key)
        if not rows:
            continue
        ref=rows[0]["evidence_id"]
        text=by_id.get(ref,{}).get("summary","")
        labels=[r["label"] for r in rows if r["evidence_id"]==ref]
        subject=_specific(text,labels)
        if _INVITE.search(text):
            return result("活动交流",f"对方分享过与{subject}有关的活动。",ref,
                          "如果想参与，先核实活动是否还开放报名，再问能否获取议程或回顾。")
        if _ARTICLE.search(text):
            return result("内容分享",f"对方分享过关于{subject}的内容。",ref,
                          "问问对方最认同文章中的哪一点，再了解有没有实际应用场景。")
        if key=="needs":
            return result("需求线索",f"对方曾主动了解{subject}。",ref,
                          f"先问{subject}目前卡在哪一步，再决定是否安排一次演示。",True)
        if key=="offers":
            return result("本人自述",f"对方自述有{subject}方面的业务或经验。",ref,
                          f"先问对方做过哪些{subject}项目，确认服务范围后再谈转介。",True)
        interest = _DIRECT_INTEREST.search(text)
        if key=="interests" or (interest and not re.search("[?？]",text)
                                and set(business.topics(interest[1])).intersection(labels)):
            if subject=="AI 模型的实际使用":
                return result("本人关注","对方明确表示对 AI 感兴趣，提到了具体模型。",ref,
                              "问问对方常用哪种模型、解决什么问题，再交换一个实际案例。")
            return result("本人关注",f"对方曾主动关注{subject}。",ref,
                          f"问问对方在{subject}方面做过哪些尝试，交换一个实用案例。")
        if key=="relationship":
            return result("关系自述",f"对方提到你们是{subject}。",ref,"从共同经历聊起，先了解对方最近在做什么。")
        intro=_INTRO.search(text)
        if intro and not re.search("[？?]",text) and business.topics(intro[1]):
            line=re.split(r"[，,](?:请|欢迎|希望|有需要|谢谢)",intro[1])[0]
            if redact_text(line)!=line or "[" in line or re.search(r"\d{6}",line):
                line=subject
            return result("业务自述",f"对方介绍的主营业务是{redact_text(line)}。",ref,
                          f"先核实{subject}的服务对象和交付范围，再判断是否有互补客户。",True)
        if subject=="AI 在跨境业务中的应用":
            return result("交流背景","对方谈过 AI 对跨境业务的影响。",ref,
                          "先问对方更关注选品、获客还是客服，再分享相应的 AI 案例。")
        return result("交流背景",f"对方在私聊中提到过{subject}。",ref,
                      f"从{subject}聊起，问对方是在了解行情，还是有具体项目。")
    if facts:
        return dict(kind="已确认档案", portrait=" · ".join(facts), evidence_id=None)
    return {}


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
        if signals or _identity_facts(card):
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
