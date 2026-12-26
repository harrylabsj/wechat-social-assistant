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
