"""Read-only milestones from private exchanges, separate from reviewed CRM stages."""
from datetime import date
import re

from . import opportunities as business, task_extract
from .privacy import redact_text

GUIDANCE = {
    "已回应": "对方已回复介绍，先看具体问题，不把回复当成试用。",
    "已介绍": "先等对方回应，避免重复发送介绍。",
    "有兴趣": "根据对方的问题准备一个贴近其场景的例子。",
    "同意试用": "等待实际体验反馈，不重复确认试用意愿。",
    "实际试用": "了解使用中最费时的一步，记录具体体验。",
    "已有反馈": "整理反馈，明确要解决的问题和回复时间。",
    "商务洽谈": "整理范围、报价和交付条件，明确尚未达成一致的条款。",
    "已合作": "记录交付节点和服务安排。",
    "已暂停": "暂停推进，等待对方重新表达需求。",
}
PRODUCT = re.compile(r"(?<![a-z0-9])(?:kiwi|workbuddy)(?![a-z0-9])",re.I)
TRIAL = re.compile(r"试用|体验|试一下|试试|试了|用过了|用了下|用了一下")
ACCEPT = re.compile(r"(?:我|咱|让|安排|明天|回头|愿意|可以|好的|好嘞|有空|同事|下周|准备).{0,22}(?:试用|体验|试一下|试试)|^(?:试用一下|试试看)")
USED = re.compile(r"(?:已经|正在|开始|刚刚|刚才|刚|在)(?:用上|试用|体验)|试用(?:过|了|中)|体验(?:过|了)|试了|用过了|用了下|用了一下")
FEEDBACK = re.compile(r"建议|不好用|好用|不错|方便|卡顿|太慢|有问题|报错|不支持|节省|不太|希望增加|体验反馈|试用反馈|用起来")
INTRO = re.compile(r"介绍|发给|发你|发您|链接|官网|可以使用|可以试|试用|体验|给你看|给您看|演示|推荐")
PAUSE = re.compile(r"不试了|不试用|停止试用|暂不考虑|不再合作|不用联系|不感兴趣|不需要|暂缓|暂停|别联系|不要联系|不合作|取消合作|取消试用|先不试|不考虑")
DEAL = re.compile(r"(?:双方|我们|合同|已|已经|正式)(?:正式)?(?:签约|签署合同|签了合同|达成合作)|合同已签|已达成合作")
NEGOTIATE = re.compile(r"请.{0,6}报价|报个价|发.{0,3}报价单给我|我.{0,6}要.{0,3}报价单|谈谈价格|商务条款|合同条款|采购预算|怎么收费|多少钱|什么价格")
INTEREST = re.compile(r"想了解|感兴趣|想看看|有兴趣|能否演示|可以演示|怎么使用|想试用|想体验|能试用吗|想看演示")
UNCERTAIN = re.compile(r"可能|考虑一下|也许|如果|假如|据说|听说|他说|她说|还没|尚未|没有试|没试|没用过|未签|没签|不确定|别的产品|另一款|[“「]")
FUTURE = re.compile(r"准备|打算|计划|明天|下周|之后|等.{0,10}再|改天|稍后|有空|将要|预计")
CONTEXT = re.compile(r"产品|软件|系统|工具|应用|智能体|方案|平台|小程序|项目")


def _step(text, side, previous):
    if side == "outgoing":
        if INTRO.search(text) and (PRODUCT.search(text) or CONTEXT.search(text)):
            return "已介绍"
        return None
    if re.search(r"(?:你|您)(?:们|是否|有)?(?:想了解|需要|感兴趣|想试用|想体验)|不确定|据说|听说|[“「]",text):
        return None
    if PAUSE.search(text):
        return "已暂停" if previous else None
    if UNCERTAIN.search(text):
        return None
    definitive = not FUTURE.search(text) and not re.search(r"[?？]|是否|了吗|了没|能否",text)
    if re.search(r"没签|未合作|尚未签|没达成|并未|不打算|未试用|没体验|不想|不愿|不方便试",text):
        return None
    if definitive and DEAL.search(text):
        return "已合作"
    if definitive and (USED.search(text) or previous in ("同意试用","实际试用","已有反馈")) and FEEDBACK.search(text):
        if USED.search(text) or re.search(r"试用反馈|体验反馈|用起来|实际使用|试用后",text):
            return "已有反馈"
    if definitive and previous=="实际试用" and re.search(r"^(?:我觉得|用下来|建议|反馈一下|实际用下来)",text):
        return "已有反馈"
    if definitive and USED.search(text):
        return "实际试用"
    if NEGOTIATE.search(text):
        return "商务洽谈"
    if INTEREST.search(text) and (previous or re.search(r"我(?:们)?(?:对.{0,10})?(?:很)?(?:想了解|想体验|想试用|感兴趣|有兴趣)|能否演示",text)):
        return "有兴趣"
    if ACCEPT.search(text) and not re.search(r"能否|是否|如何|[?？]|吗|能不能|可不可以|想试",text):
        return "同意试用"
    return None


def journeys(cards, *, end=None, confirmed=False, today=None):
    """Group by contact and explicitly named product; never infer missing milestones."""
    rows = []
    for card in cards:
        if not business.eligible(card):
            continue
        chains = {}
        current = None
        last_day = None
        for event in card["timeline"]:
            side = event.get("direction")
            if (event.get("group_name") or event.get("kind")!="text" or not event.get("extractable",True)
                    or side not in ("incoming","outgoing") or not event.get("evidence_id")):
                continue
            text = event["summary"].strip()
            if task_extract.INJECTION.search(text) or business.SKIP.search(text) or task_extract.QUOTE_ONLY.fullmatch(text):
                continue
            day = event.get("message_date") or (None if confirmed else event.get("estimated_date"))
            if (confirmed and not day) or (end and (not day or day>end or event["capture_date"]>end)):
                continue
            products = {p.casefold() for p in PRODUCT.findall(text)}
            if len(products)>1:
                # Distinguish an explicitly named product from its host platform.
                if re.search(r"智能体叫\s*kiwi|产品(?:叫|是)\s*kiwi",text,re.I):
                    products={"kiwi"}
                else:
                    current = None
                    continue
            if products:
                current = next(iter(products))
                last_day = day
            elif last_day and day and abs((date.fromisoformat(day)-date.fromisoformat(last_day)).days)>21:
                current = None
            if not products and re.search(r"其他产品|另一个项目|另一款|换个话题|别家的",text):
                current = None
                continue
            key = current or ""
            chain = chains.get(key, [])
            prior = chain[-1]["stage"] if chain else None
            stage = _step(text,side,prior)
            if not stage:
                if prior=="已介绍" and side=="incoming" and re.fullmatch(
                        r"(?:谢谢|收到|好嘞|好的|好|我)(?:[，,。！! ]*(?:我|已收到|有空|回头|先|去|了解|学习|看看|一下|下|谢谢))*[。！!]*",text):
                    stage="已回应"
                else:
                    continue
            if not prior and stage=="有兴趣" and not re.search(r"想了解|想试用|想体验|能否演示|对(?:kiwi|workbuddy)",text,re.I):
                continue
            if not key and not prior and not (TRIAL.search(text) or CONTEXT.search(text)
                    or NEGOTIATE.search(text) or DEAL.search(text)):
                continue
            if prior == "已暂停" and stage not in ("同意试用","实际试用","有兴趣","商务洽谈","已合作"):
                continue
            if prior == "已合作" and stage != "已暂停":
                continue
            if prior and stage == "已介绍":
                continue
            if stage=="同意试用" and prior in ("实际试用","已有反馈"):
                continue
            if stage=="有兴趣" and prior in ("同意试用","实际试用","已有反馈","商务洽谈"):
                continue
            point = dict(stage=stage,day=day,estimated=bool(day and not event.get("message_date")),
                         evidence_id=event["evidence_id"],side=side,excerpt=redact_text(text)[:100])
            chain.append(point)
            chains[key]=chain
            last_day=day
        for key,chain in chains.items():
            last=chain[-1]
            age=(today-date.fromisoformat(last["day"])).days if today and last["day"] else None
            stalled=bool(age is not None and age>=14 and last["stage"] not in ("已合作","已暂停"))
            rows.append(dict(name=card["name"],product={"kiwi":"Kiwi","workbuddy":"WorkBuddy"}.get(key,""),
                             stage=last["stage"],day=last["day"],estimated=last["estimated"],
                             evidence_id=last["evidence_id"],next_step=GUIDANCE[last["stage"]],
                             evidence=chain,source="私聊证据",days_since=age,stalled=stalled))
    return sorted(rows,key=lambda r:r["day"] or "",reverse=True)


def funnel(rows, start, end):
    """Unique contacts per milestone. Ratios use the same contact/product sequence."""
    counts = {k:set() for k in GUIDANCE}
    trials, used, feedback, introduced, replied = set(), set(), set(), set(), set()
    for row in rows:
        name=row["name"]
        trial = intro = False
        for e in row["evidence"]:
            if not e["day"] or not start<=e["day"]<=end:
                continue
            stage=e["stage"]
            counts[stage].add(name)
            if stage=="已介绍":
                intro=True
                introduced.add(name)
            if intro and e["side"]=="incoming":
                replied.add(name)
            if stage=="同意试用":
                trial=True
                trials.add(name)
            if stage=="已暂停":
                trial=intro=False
            if trial and stage in ("实际试用","已有反馈"):
                used.add(name)
                if stage=="已有反馈":
                    feedback.add(name)
    return dict(counts={k:len(v) for k,v in counts.items() if v},
                introduced=len(introduced),responded=len(replied),agreed=len(trials),
                tried=len(used),feedback=len(feedback),
                trial_percent=round(100*len(used)/len(trials),1) if trials else None,
                response_percent=round(100*len(replied)/len(introduced),1) if introduced else None)
