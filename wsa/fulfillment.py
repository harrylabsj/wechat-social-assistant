"""Read-only commitment classification and evidence-bound follow-up proposals."""
from __future__ import annotations

from hashlib import sha256
import json
import re

from . import commitments, task_extract as extract
from .privacy import redact_text
from .timefmt import parse_datetime

KINDS = {
    "my_promise": "我的承诺", "their_promise": "对方承诺",
    "their_request": "对方请求", "my_request": "我提出的请求",
    "meeting": "双方约定", "unknown": "责任待核实", "group": "群聊线索",
}
SIGNALS = {
    "suggest_complete": "可能已完成", "suggest_reschedule": "可能已改期",
    "suggest_cancel": "可能已取消", "suggest_blocked": "可能受阻",
    "suggest_progress": "有进展", "suggest_recheck": "对方反馈仍未解决",
}
ACTIONS = {
    "suggest_complete": "complete", "suggest_cancel": "ignore",
    "suggest_reschedule": "update", "suggest_blocked": "progress", "suggest_progress": "progress",
}
_BLOCKED = re.compile(r"卡在|卡住|受阻|暂时无法|暂时不能|等审批|缺少|被退回")
_PROGRESS = re.compile(r"正在(?:整理|准备|处理|核对|修改|推进|跟进)|已提交审批|完成了?一半|初稿已出")
_RECHECK = re.compile(r"没收到|未收到|尚未|还没|未完成|没发|有误|需要重发|重新发|不对|还没收到")
_CANCEL = re.compile(r"不用|无需|不必|取消|作废|先不发|不再需要")
_SENT = re.compile(r"已(?:经)?(?:发|寄|提交|处理|完成|签署|交付|付款|支付|安排|办好|开好)|发给[你您]了|发过去了|发好了|寄出了|已付|搞定了|处理好了|签好了|交付了")
_RECEIVED = re.compile(r"已(?:经)?(?:签收|收到|收)|收到了|收到.{0,10}了")
_OBJECT = re.compile(commitments.OBJECTS.pattern + r"|样册|说明书|演示|款项|会议|账单|邮件|名单|样本|表格|地址|照片|排期|订单|设计图|快递|合同书")
_LINK_ASK = re.compile(r"链接|网址|资料")
_URL = re.compile(
    r"https?://[^\s<>()]+|www\.[^\s<>()]+|\[URL\]"
    r"|(?<![\w@])(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+"
    r"(?:com|cn|net|org|io|me|cc|co|ai|app|dev|link|site|online|vip|top|xyz|shop|tech|info|work|cloud|hk|us|uk|jp)"
    r"(?:/[A-Za-z0-9_\-./?%&=+#~]*)?",
    re.IGNORECASE,
)
_LINK_FAIL = re.compile(r"没收到|未收到|打不开|进不去|失效|链接.{0,6}(?:不对|有误|错误|无效)|重发|重新发")
_URL_NEG = re.compile(r"还没|尚未|没有发|没发|未发|不发|不用发|别发|先不|取消")
_UNCERTAIN = re.compile(r"[?？]|是否|可能|也许|假如|如果|据说|听说|他说|她说|[“”「」]|还未确定|不确定|吗[。！!]*$")


def classify(direction, executor, joint, group):
    if group:
        return "group"
    if joint:
        return "meeting"
    return {("outgoing","me"): "my_promise", ("incoming","other"): "their_promise",
            ("incoming","me"): "their_request", ("outgoing","other"): "my_request"}.get(
                (direction,executor), "unknown")


def _signal(text, speaker, actor):
    if _UNCERTAIN.search(text) or extract.INJECTION.search(text) or extract.STATUS_Q.search(text):
        return None
    if re.search(r"没有取消|不取消|别取消|不要取消|不改期|未取消|不用改期|不延期|不推迟",text):
        return None
    if _CANCEL.search(text):
        return "suggest_cancel"
    if _RECHECK.search(text):
        return "suggest_recheck"
    if extract.RESCHEDULE.search(text) and (extract.TIME_WORD.search(text) or commitments.DATE.search(text) or "月底" in text):
        return "suggest_reschedule"
    if speaker == actor:
        if _BLOCKED.search(text):
            return "suggest_blocked"
        if _PROGRESS.search(text):
            return "suggest_progress"
        if _SENT.search(text) and not re.search(r"还没|没有|未发|没能|尚未|准备发|打算|将于|未能", text):
            return "suggest_complete"
    if _RECEIVED.search(text) and actor in ("me","other") and not re.search(r"没有收到|没能收到|并未收到",text):
        return "suggest_complete"
    return None


_WHEN = re.compile(r"(?:今天|明天|后天|(?:下|本|这)?(?:周|星期)[一二三四五六日天]|\d{1,2}月\d{1,2}[日号]).{0,8}?(?:[01]?\d|2[0-3]|[一二三四五六七八九十两]{1,3})(?:点|时|[:：][0-5]\d)")
_PLACE = re.compile(r"老地方|地点[是为:：]|星巴克|咖啡(?:厅|馆|店)|茶馆|会议室|大堂|地铁站|餐厅|酒店|[（(][^()（）]{1,40}店[）)]")
_ACCEPT = re.compile(r"(?:好[的旳啊呀嘞哒呢]?|可以[的啊]?|没问题|行[的啊]?|不见不散|到时见|时间地点都可以|都可以|OK){1,3}[，,。.!！~～]*",re.I)
_CHANGE = re.compile(r"改期|换个时间|换地方|改到|推迟|延期|取消|去不了|不方便|不行|不可以|没空|待定|再定|再说|不确定|暂时不|有变|另约|不去了|改天")


def agreed_meeting(task, events):
    """Project a mutual arrangement, never complete a commitment or set a deadline."""
    if (task["status"]!="candidate" or not task["joint"] or task.get("revision")
            or task.get("historical_review") or task.get("group_name") or task.get("lifecycle_hint")):
        return None
    pos = next((i for i,e in enumerate(events) if e["evidence_id"]==task.get("primary_message")),None)
    if pos is None or events[pos].get("group_name"):
        return None
    origin = events[pos]
    day = origin.get("message_date") or origin.get("estimated_date")
    if not day:
        return None
    proposal = agreement = None
    for i in range(len(events)-pos):
        e = events[pos+i]
        if i>20 and not agreement:
            return None
        if e.get("group_name") or e.get("source_chat")!=origin.get("source_chat"):
            continue
        if e.get("direction") not in ("incoming","outgoing") or e["kind"]!="text" or not e.get("extractable",True):
            continue
        text=e["summary"].strip()
        if agreement:
            if _CHANGE.search(text) and (i-agreed_at<=4 or re.search(r"见面|碰面|约见|会议|时间|地点|改期",text)):
                return None
            continue
        if extract.INJECTION.search(text) or _CHANGE.search(text):
            return None
        if (e.get("message_date") or e.get("estimated_date"))!=day:
            continue
        when=e.get("message_at") or e.get("time_anchor")
        if (_WHEN.search(text) and _PLACE.search(text) and not _UNCERTAIN.search(text)
                and not re.search(r"或|还是|要不|建议|要不要|听说|转发|不在|不去|不见面|没有约|没定",text)
                and (i==0 or re.search(r"那就|就定|见面|碰面|见吧|老地方|定在|会面|约在|到时见|点见",text))):
            if origin.get("message_at") and when and parse_datetime(when)<parse_datetime(origin["message_at"]):
                continue
            proposal=(i,e,when)
            agreement=None
            continue
        if not proposal:
            continue
        start,offer,at=proposal
        if i-start>4:
            proposal=None
            continue
        if e["direction"]==offer["direction"] and re.fullmatch(r".{1,45}[（(][^()（）]{1,40}店[）)]",text):
            continue
        if e["direction"]==offer["direction"] or not _ACCEPT.fullmatch(text):
            proposal=None
            continue
        if e["capture_id"]!=offer["capture_id"]:
            if not when or not at or not 0 < (parse_datetime(when)-parse_datetime(at)).total_seconds()<=12*3600:
                continue
        agreed_at=i
        agreement=dict(proposal=offer["evidence_id"],reply=e["evidence_id"],
                       description=redact_text(offer["summary"])[:120])
    return agreement


def followup(task, events):
    if task["status"] not in ("candidate","open") or task.get("historical_review") or task.get("group_name"):
        return None
    origin = next((i for i,e in enumerate(events) if e["evidence_id"] == task.get("primary_message")),None)
    if origin is None:
        return None
    actor = task["actor"] if task["actor"] in ("me","other") else task["suggested_actor"]
    objects = set(_OBJECT.findall(task["evidence"] + " " + task["title"]))
    first = events[origin].get("message_at")
    latest = None
    adjacent = True
    for e in events[origin+1:]:
        if e.get("group_name") or e.get("kind") != "text" or not e.get("extractable",True):
            continue
        if first and e.get("message_at") and parse_datetime(e["message_at"]) < parse_datetime(first):
            continue
        mentioned = set(_OBJECT.findall(e["summary"]))
        same = bool(objects.intersection(mentioned))
        if mentioned - objects and re.search(r"[，,。；;]",e["summary"]):
            # Do not apply “合同已发” to another clause about a different object.
            continue
        joint_change = task["joint"] and adjacent and not extract._content_bigrams(e["summary"])
        adjacent = False
        speaker = {"incoming":"other","outgoing":"me"}.get(e["direction"])
        if not speaker or not (same or joint_change):
            continue
        text = e["summary"]
        signal = _signal(text, speaker, actor)
        if not signal or (not same and signal != "suggest_reschedule"):
            continue
        due = commitments.due_date(text,e.get("message_at")) if signal=="suggest_reschedule" else None
        if signal=="suggest_reschedule" and due and task["due"] == due:
            latest = None
            continue
        action = ACTIONS.get(signal)
        if task["status"] == "candidate" and action in ("complete", "progress"):
            action = None
        if signal == "suggest_reschedule" and not due:
            action = None
        if task["progress_status"] == {"suggest_progress":"in_progress","suggest_blocked":"blocked"}.get(signal,"-"):
            latest = None
            continue
        latest = dict(action=signal, label=SIGNALS[signal], evidence_ref=e["evidence_id"],
                      excerpt=redact_text(text)[:120], direction=e["direction"], proposed_due=due,
                      message_at=e.get("message_at"), captured_at=e["captured_at"], review_action=action)
    if latest:
        payload = [task["task_id"],task["revision"],task["primary_message"],latest]
        latest["hint_ref"] = sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:24]
    return latest


def disambiguate(tasks):
    """A single reply about a generic object cannot settle several commitments."""
    grouped = {}
    for task in tasks:
        hint = task["lifecycle_hint"]
        if hint:
            grouped.setdefault((task["name"], hint["evidence_ref"]), []).append(task)
    for matches in grouped.values():
        if len(matches)>1:
            for task in matches:
                task["lifecycle_hint"] = None
                task["review_warning"] = "同一条后续消息可能对应多个事项，请逐项核对。"


def review_change(task, hint_ref):
    hint = task.get("lifecycle_hint") if task else None
    if not hint or hint["hint_ref"] != hint_ref or not hint["review_action"]:
        raise ValueError("履约线索已变化或证据不足，请重新核对。")
    change = dict(action=hint["review_action"])
    if hint["proposed_due"]:
        change["due"] = hint["proposed_due"]
    if change["action"] == "progress":
        change["progress_status"] = "blocked" if hint["action"]=="suggest_blocked" else "in_progress"
    return change


# Projections are recalculated from surviving private evidence. Never manufacture
# a user confirmation or rewrite a manual decision.
_TRIAL = re.compile(r"试用|试一下|试一试|试试看|体验一下|试跑")
_TRIAL_RESULT = re.compile(r"(?:试用|试过|试了|体验|试跑|实测|测试过).{0,19}(?:反馈[：:]|结果[：:]|好用|不好用|报错|有问题|没问题|不行|可用|成功|失败|建议|不方便|感觉|希望|不错|太慢|卡顿|能用|无法|不支持|效果|很方便|很快|节省|省时|满意|挺好)|(?:同事|团队).{0,6}反馈.{0,16}(?:好用|不行|报错|问题|建议|效果|希望|不支持)")
_FUTURE = re.compile(r"明天|后天|下周|稍后|准备|打算|计划|等.+再|会反馈|再反馈|有反馈再|还没|尚未|没试|未试|没用过|是否|如果|假如|看看|想试用|希望试用|期待|[?？]")
_SENSITIVE = re.compile(r"身份证|行驶证|行驶本|车牌|护照|银行卡|验证码|密码|转账|付款|收款|支付|汇款")
_AD = re.compile(r"旗舰店|促销|特价|限时|支持一单|活动价|还剩.{0,3}单|最后.{0,3}单|销售比赛")
_SMALLTALK = re.compile(r"^(?:有空|改天|回头|下次|以后)?(?:常联系|保持联系|再联系|多联系|再聊|聊聊|再聚|聚聚|请多关照|多多关照|谢谢|好的|辛苦了|好嘞)[呀啊哈吧啦了哦!！。]*$")


def _is_link_delivery(text):
    t = text or ""
    if not _URL.search(t) or _UNCERTAIN.search(t) or _URL_NEG.search(t):
        return False
    return not (extract.INJECTION.search(t) or extract.THIRD_PARTY.search(t))


def _later(events, origin):
    start = origin.get("message_at")
    for e in events:
        if (e.get("group_name") or e.get("kind")!="text" or not e.get("extractable",True)
                or e.get("direction") not in ("incoming","outgoing")
                or extract.INJECTION.search(e["summary"]) or extract.THIRD_PARTY.search(e["summary"])
                or extract.QUOTE_ONLY.fullmatch(e["summary"])):
            continue
        if start and e.get("message_at") and parse_datetime(e["message_at"])<parse_datetime(start):
            continue
        yield e


def _project(task,status,label,*,reason="",proof=None):
    task.update(status=status,stage=status,status_label=label,stored_status="candidate")
    if reason:
        task["next_step"]=reason
    if proof:
        task["resolution_ref"]=proof["evidence_id"]


_FEEDBACK_REQUEST = re.compile(r"看看|提提建议|给.{0,4}建议|体验|试用|试试|反馈|了解一下")
_REQUEST_ACCEPT = re.compile(r"^(?:好[嘞的啊呀哒]?|行|可以|没问题|收到)?[，,。！! ]*(?:我|我们)?(?:有空|有时间|回头|稍后|抽空|晚点|明天|这两天|等会儿?)?(?:会|就|再|先)?(?:去|来|帮你)?(?:学习|了解|研究|看看|看一下|体验|试试|试用|试一下)(?:一下|下|这个|这个产品|一会儿)?[。！!，,~～ ]*$")
_FEEDBACK = re.compile(r"(?:用过了|试过了|试用了|体验了|看完了|已经看了).{0,24}(?:建议|感觉|觉得|不错|好用|不好用|卡顿|太慢|麻烦|不方便|有问题|可以改)")


def request_reply(task, events):
    """Only link direct answers in the same turn. Acknowledgement is not delivery."""
    if not _FEEDBACK_REQUEST.search(task["title"]):
        return None
    for event in events[:4]:
        body = event["summary"].strip()
        if (event["direction"] != "incoming" or event.get("group_name")
                or event.get("kind") != "text" or not event.get("extractable", True)
                or extract.INJECTION.search(body) or extract.THIRD_PARTY.search(body)
                or extract.QUOTE_ONLY.fullmatch(body) or _UNCERTAIN.search(body)
                or re.search(r"不想|不去|不看|不试|不方便试|没空|还没|别的产品|其他产品|另外|取消|不用了|算了|没时间", body)):
            return None
        if _FEEDBACK.search(body) and not _FUTURE.search(body):
            return event, "已反馈"
        if _REQUEST_ACCEPT.search(body):
            return event, "等待试用反馈" if re.search(r"试用|体验|试试|试一下",body) else "已回应，等待反馈"
        if not re.fullmatch(r"(?:好的?|好嘞|收到|行|嗯嗯)[！!。]*",body):
            return None
    return None


def evaluate(tasks,events_by_name,self_names=()):
    resolutions = {}
    def resolve(task,event,label):
        resolutions.setdefault((task["name"],event["evidence_id"]),[]).append((task,event,label))
    for t in tasks:
        if t["status"]!="candidate":
            continue
        if t["revision"]:
            t["decision"]="这项任务曾手动调整，请决定是否继续跟进。"
            continue
        if t.get("group_name"):
            ev0 = next((e for e in events_by_name.get(t["name"],[]) if e["evidence_id"]==t.get("primary_message")),None)
            scope_text = (ev0.get("summary") if ev0 else None) or t.get("title") or t.get("evidence") or ""
            if extract.group_task_scope(scope_text, self_names) == "skip":
                _project(t,"ignored","已过滤",reason="群消息未指向你本人或属于群公告，已按规则不提醒。")
                continue
            t["decision"]="请核对这项任务是否与你有关。"
            continue
        if t.get("historical_review") or t["joint"] or t.get("review_warning"):
            t["decision"]="请核对约定是否仍有效及具体分工。" if t["joint"] else "请核对这项任务是否与你有关。"
            continue
        events=events_by_name[t["name"]]
        pos=next((i for i,e in enumerate(events) if e["evidence_id"]==t["primary_message"]),None)
        if pos is None or t["direction"]=="unknown":
            t["decision"]="请核对原话和责任人。"
            continue
        e=events[pos]
        text=e["summary"]
        title=t["title"].strip()
        if (e.get("group_name") or e.get("kind")!="text" or not e.get("extractable",True)
                or extract.INJECTION.search(text) or extract.QUOTE_ONLY.fullmatch(text)
                or extract.THIRD_PARTY.search(text) or _SMALLTALK.fullmatch(title)
                or (_AD.search(text) and (extract.NOISE_REQUEST.search(text) or _SENSITIVE.search(text)))):
            _project(t,"ignored","已过滤")
            continue
        if (e["direction"]!=t["direction"] or re.sub(r"\s","",title) not in re.sub(r"\s","",text)):
            t["decision"]="请核对原话是否对应这项任务。"
            continue
        hint=t.get("lifecycle_hint")
        if hint and hint["action"]=="suggest_complete" and hint["direction"]=="incoming" and t["commitment_kind"]=="my_promise" and _RECEIVED.search(hint["excerpt"]):
            _project(t,"done","已完成",reason="对方已明确确认收到。",proof={"evidence_id":hint["evidence_ref"]})
            continue
        if hint:
            t["decision"]="请判断是否按后续消息更新这项待办。"
            continue
        kind=t["commitment_kind"]
        later=list(_later(events[pos+1:],e))
        if kind=="their_request":
            if _LINK_ASK.search(title) or _LINK_ASK.search(t.get("evidence") or ""):
                delivery, delivery_pos = None, -1
                for i_follow, follow in enumerate(later[:5]):
                    if follow["direction"] == "outgoing" and _is_link_delivery(follow["summary"]):
                        delivery, delivery_pos = follow, i_follow
                        break
                if delivery is not None:
                    recheck = next((x for x in later[delivery_pos + 1:delivery_pos + 6]
                                    if x["direction"] == "incoming" and _LINK_FAIL.search(x["summary"])
                                    and not _UNCERTAIN.search(x["summary"])), None)
                    if recheck is None:
                        resolve(t, delivery, "对方索要链接或资料后，我方已发送网址，视为已交付。")
                    else:
                        t["decision"] = "对方反馈链接未收到或无法打开，请核实后重发。"
                    continue
            t["decision"]=("是否同意提供所需信息？请先核实用途和接收方。" if _SENSITIVE.search(title)
                           else "是否接受对方的请求，列入我的待办？")
            if "发票" in title and re.search("抬头|邮箱",title):
                supplied=False
                for follow in later[:5]:
                    body=follow["summary"]
                    if follow["direction"]=="outgoing" and re.search(r"\[EMAIL\]|抬头|个人|公司名称",body):
                        supplied=True
                    if (supplied and follow["direction"]=="incoming" and "发票" in body
                            and _SENT.search(body) and not _UNCERTAIN.search(body) and not _RECHECK.search(body)):
                        resolve(t,follow,"发票信息已提供，对方已发出发票。")
                        break
            elif re.search(r"介绍|资料",title) and re.search(r"同事|转发|转给",title):
                forwarded=next((x for x in later[:3] if x["direction"]=="outgoing" and
                                re.search(r"转过去|转发|转给",x["summary"]) and
                                re.search(r"官网|\[URL\]|链接",x["summary"])),None)
                if forwarded:
                    t.pop("decision")
                    t.update(followup_actor="other",suggested_actor="other")
                    _project(t,"waiting","等待转发反馈",reason="已提供链接并请对方转发，等对方反馈。",proof=forwarded)
            continue
        if kind=="my_request":
            reply = request_reply(t, events[pos+1:]) if later else None
            if reply and reply[0] in later:
                proof, label = reply
                # Never let a past acknowledgement obscure a later result.
                tail = events[events.index(proof, pos+1)+1:]
                for follow in tail[:4]:
                    if follow not in later or follow["direction"] != "incoming":
                        break
                    outcome = request_reply(t, [follow])
                    if outcome and outcome[1] == "已反馈":
                        proof, label = outcome
                        break
                    if not outcome:
                        break
                if label == "已反馈":
                    resolve(t,proof,"对方已给出体验或阅读反馈。")
                else:
                    reason = ("对方愿意试用，等待实际反馈。" if label == "等待试用反馈"
                              else "对方已表示愿意了解，暂未看到具体反馈。")
                    _project(t,"waiting",label,reason=reason,proof=proof)
            else:
                _project(t,"waiting","等待对方回复",reason="你已提出请求，尚未核实对方是否接受。")
            continue
        if kind not in ("my_promise","their_promise") or any(p.search(title) for p in
                (extract.CONDITION,extract.NEGATION,extract.OFFER_CAPABILITY,_UNCERTAIN)):
            t["decision"]="是否需要跟进，具体由谁负责？"
            continue
        if kind=="my_promise":
            _project(t,"promised","我的待办")
        elif _TRIAL.search(title):
            step=("对方已答应安排同事试用。可了解对账耗时、核算准确性和改进意见。"
                  if re.search("对账|核算",title) and "同事" in title else
                  "对方已答应试用。可了解实际体验和需要改进的地方。")
            _project(t,"waiting","等待试用反馈",reason=step)
            for follow in later:
                body=follow["summary"]
                if follow["direction"]!="incoming":
                    continue
                if _TRIAL.search(body) and re.search(r"取消|不试了|暂不试用|不再试用",body):
                    t.update(status="candidate",stage="candidate",decision="对方可能已取消试用，是否停止跟进？")
                    for k in ("status_label","next_step","stored_status"):
                        t.pop(k,None)
                    break
                if (_TRIAL_RESULT.search(body) and not _FUTURE.search(body)
                        and not re.search(r"另一款|其他产品|别家|还没反馈|未反馈|没有反馈|未给出|没有结果|等反馈",body)):
                    resolve(t,follow,"对方已反馈试用结果。")
                    break
        else:
            _project(t,"waiting","等待对方")
    for matches in resolutions.values():
        if len(matches)==1:
            t,event,label=matches[0]
            t.pop("decision",None)
            _project(t,"done","已完成",reason=label,proof=event)
        else:
            for t,_,_ in matches:
                t.update(status="candidate",stage="candidate",decision="同一回复可能对应多项任务，请核对具体事项。")
                for k in ("status_label","next_step","stored_status"):
                    t.pop(k,None)
