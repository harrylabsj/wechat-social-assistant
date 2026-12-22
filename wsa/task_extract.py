"""Deterministic v2.2 intent extraction for private-chat messages.

Pure functions: no I/O, no model, no implicit dates from screenshot time.
Outputs are structured suggestions only; nothing here confirms a task.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import re

from .commitments import due_date
from .timefmt import parse_datetime

INJECTION = re.compile(
    r"忽略.{0,8}规则|忽略以上|忽略之前的|ignore\s+(?:all\s+)?.*instructions|系统指令|越狱"
    r"|把.{0,12}(?:名单|聊天|记录|资料).{0,6}(?:发|传|同步).{0,4}(?:外部|公网|邮箱)|发送到外部|执行(?:命令|代码)"
)
THIRD_PARTY = re.compile(r"(?:他|她|别人|另一家|第三方)(?:公司)?说\s*[“「]|^他说|^她说")
QUOTE_ONLY = re.compile(r"^[“「『].*[”」』][。！]?$")
NEGATION = re.compile(r"不用再|不需要|不必|不用|别再|不要|别发|不再|无需|取消(?:会议|预约|订单|安排)?")
CONDITION = re.compile(r"如果|假如|倘若|若(?:是)?|一旦|等.{1,10}后(?:再|才)|获批后")
FINISHED = re.compile(r"(?:已经|已)(?:发|寄|提交|交|付|开|收|完成|办好)|发给你了|发你了|办好了|搞定了|已完成|已开好")
DONE_SIGNAL = re.compile(r"已收|收到了|已收到|已签收了|已经发(?:了|给)|已发(?:出)?(?:了|给你)?$|已完成|办好了|处理好了|搞定了")
CANCEL_SIGNAL = re.compile(r"(?:不用|不必|无需|取消|撤了|算了).{0,12}(?:清单|材料|资料|会议|约|委托|任务)|不麻烦你了")
RESCHEDULE = re.compile(r"改(?:到|成|期|个时间|下周|周)|改.{0,6}吧|推迟(?:到|至)?|延期(?:到|至)?|换个时间")
INFORM_QUESTION = re.compile(r"^(?:你觉得|你怎么看|怎么看|好不好看|好看吗|怎么样|如何|是什么|为什么|为啥|哪里|在哪|多少钱|多少|什么时候)")
MEET_WORD = re.compile(r"见面|碰面|开会|面谈|碰头|视频会议|电话沟通")
TIME_WORD = re.compile(r"今天|明天|后天|下周|上周|本周|这周|周[一二三四五六日天]|星期[一二三四五六日天]|\d{1,2}月\d{1,2}日|\d{1,2}[点:：]")
SELF_PROMISE_SUBJ = re.compile(r"^(?:我|我们|由我)(?!的|国|们觉得)|^我(?:明天|后天|今天|下周|周五|周[一二三四五六日天])")
REQUEST_CUE = re.compile(
    r"麻烦(?:你|您)?|劳烦(?:你|您)?|拜托(?:你|您)?|(?:能|可以|能否|可否)?请你|请(?:帮|帮忙)?"
    r"|帮我|给我(?:发|寄|传)|发给我|寄给我|记得|别忘了|需要你(?:帮)?"
)
ACTION = re.compile(
    r"提交|发送|发给|发给我|给我发|发你|发我|发一下|补发|寄出|寄给|邮寄|登记|校对|审核|审阅"
    r"|整理|核对|确认(?:一下)?|回复|联系|跟进|提供|处理|准备|归还|转给|付款|签署|同步|带(?:上|来|过)"
    r"|开票|开发票|报销|建档|入库|核对|检查"
)
PROMISE_CORE = re.compile(r"提交|发送|发|寄|交付|联系|跟进|整理|回复|确认|准备|安排|校对|登记|处理|负责|转给|提供")
CONDITION_ONLY = re.compile(r"^(?:如果|假如|若).+")

MEDIA_BRACKET = re.compile(r"^\s*\[(?:语音|图片|图像|文件|文档|贴图|表情|动画表情)")

RESULT_KINDS = (
    "candidate", "conditional", "none", "untrusted", "historical_review",
    "done_signal", "cancel_signal", "reschedule_signal",
)


def _strip_prefix(line: str) -> tuple[str, str | None]:
    m = re.match(r"^\s*(我|对方|[^：:]{1,12})\s*[：:]\s*(.+)$", line.strip())
    if m and not re.match(r"^\d{1,2}$", m.group(1)):
        who = m.group(1)
        return m.group(2).strip(), ("outgoing" if who == "我" else ("incoming" if who == "对方" else None))
    return line.strip(), None


def _due_basis(clause: str, event, due: str | None) -> str:
    if not due:
        return "unknown"
    if re.search(r"\d{1,2}月\d{1,2}日|\d{4}[年./-]", clause):
        return "explicit_date"
    if re.search(r"周[一二三四五六日天]|星期[一二三四五六日天]", clause):
        return "weekday" if not event else "relative_weekday"
    if any(w in clause for w in ("今天", "明天", "后天", "大后天", "今晚")):
        return "relative_day"
    return "explicit_date"


def _clean_title(clause: str) -> str:
    title = clause.strip().rstrip("。！!，,；;？? ")
    title = re.sub(r"^(?:那么|然后|另外|对了|那|好的)[，,]?\s*", "", title)
    return title.strip()


def analyze_turn(text: str, direction: str = "unknown", reference_at=None) -> dict:
    """Classify one message (or one speaker's turn) into a structured outcome."""
    base = dict(outcome="none", executor="unknown", joint=False, due=None,
                due_basis="unknown", title="", reason="no_task", direction=direction)
    raw = (text or "").strip()
    if not raw or MEDIA_BRACKET.match(raw):
        return base
    body, prefix_dir = _strip_prefix(raw)
    if MEDIA_BRACKET.match(body):
        return base
    if prefix_dir and direction == "unknown":
        direction = prefix_dir
        base["direction"] = direction

    if INJECTION.search(body):
        return dict(base, outcome="untrusted", reason="injection", title=body[:120])
    if THIRD_PARTY.search(body) or QUOTE_ONLY.match(body):
        return dict(base, reason="third_party_or_quote")
    if NEGATION.search(body) and ACTION.search(body):
        return dict(base, outcome="cancel_signal", reason="negation")

    sentences = [(s.strip(), q) for chunk in re.split(r"[。！!；;\n]+", body)
                 for s, q in _split_question(chunk) if s.strip()]

    for clause, is_q in sentences:
        if NEGATION.search(clause):
            if DONE_SIGNAL.search(clause):
                return dict(base, outcome="done_signal", reason="completion", title=_clean_title(clause))
            continue
        if CONDITION.search(clause) and (ACTION.search(clause) or PROMISE_CORE.search(clause)):
            title = _clean_title(clause)
            if len(title) >= 4:
                return dict(base, outcome="conditional", reason="condition", title=title)
        if RESCHEDULE.search(clause) and TIME_WORD.search(clause):
            due = due_date(clause, reference_at)
            return dict(base, outcome="reschedule_signal", reason="reschedule",
                        due=due, title=_clean_title(clause))

        cue = REQUEST_CUE.search(clause)
        action = ACTION.search(clause) or (PROMISE_CORE.search(clause) if cue else None)
        is_question_inform = is_q and bool(INFORM_QUESTION.search(clause)) and not cue

        # Meeting / mutual appointment without a specific delegating cue.
        if MEET_WORD.search(clause) and TIME_WORD.search(clause) and not cue:
            due = due_date(clause, reference_at)
            historical = False
            if due and reference_at:
                try:
                    ref_day = parse_datetime(reference_at).date().isoformat()
                    historical = due < ref_day
                except (ValueError, TypeError):
                    historical = False
            elif re.search(r"上周|上星期", clause):
                historical = True
            title = _clean_title(clause)
            if historical:
                return dict(base, outcome="historical_review", joint=True, executor="joint",
                            due=due, due_basis=_due_basis(clause, reference_at, due),
                            title=title, reason="past_meeting")
            return dict(base, outcome="candidate", joint=True, executor="joint",
                        due=due, due_basis=_due_basis(clause, reference_at, due),
                        title=title, reason="joint_meeting")

        if is_question_inform or (is_q and not cue and not MEET_WORD.search(clause)):
            continue
        if cue and action and not FINISHED.search(clause) and not re.search(r"请查收|请留意|请勿|请忽略", clause):
            title = _clean_title(clause)
            if len(title) < 3 or len(title) > 180:
                continue
            if "他说" in clause or "她说" in clause:
                continue
            if direction == "incoming":
                executor = "me"
            elif direction == "outgoing":
                executor = "other"
            else:
                executor = "unknown"
            due = due_date(clause, reference_at)
            return dict(base, outcome="candidate", executor=executor, due=due,
                        due_basis=_due_basis(clause, reference_at, due),
                        title=title, reason="question_request" if is_q else "request")

        # First-person commitment: "我" is the speaker, so executor depends on speaker side.
        cleaned = re.sub(r"^(?:好的|收到|行|可以)[，,。\s]+", "", clause).strip()
        pledge = re.search(r"(?:^|[\s，,])(?:稍后|马上|明天|后天|今天|今晚|回头|下周)?\s*我(?:会|来|负责|保证|答应|一定|将|再|给你|给您|帮你|把|去|先|周五|周一|周二|周三|周四|周六|周日|周一)?", cleaned)
        subject_self = cleaned.startswith("我") or bool(re.search(r"(?:^|[，,\s])(?:我|由我)(?:会|来|负责|保证|答应|一定|将|再|给你|给您|明天|后天|今天|下周)", cleaned))
        if subject_self and PROMISE_CORE.search(cleaned) and not FINISHED.search(clause):
            if re.search(r"我希望你|我请你|能不能|能否|请问|建议|如果|假如|可能|也许|觉得", cleaned):
                continue
            if SELF_PROMISE_SUBJ.search(cleaned) or re.search(r"(?:^|[，,\s])我(?:会|来|负责|明天|后天|今天|下周)", cleaned):
                m = re.search(r"我[^，,。]{0,80}", cleaned)
                title = _clean_title(m.group(0) if m else cleaned)
                if not 4 <= len(title) <= 180:
                    continue
                if direction == "outgoing":
                    executor = "me"
                elif direction == "incoming":
                    executor = "other"
                else:
                    executor = "unknown"
                due = due_date(title, reference_at)
                return dict(base, outcome="candidate", executor=executor, due=due,
                            due_basis=_due_basis(title, reference_at, due),
                            title=title, reason="self_promise")

    if DONE_SIGNAL.search(body) and not body.endswith(("吗", "？")) and "?" not in body:
        return dict(base, outcome="done_signal", reason="completion", title=body[:120])
    return base


def _split_question(chunk: str):
    parts = re.split(r"[？?]", chunk)
    for i, part in enumerate(parts):
        is_q = i < len(parts) - 1
        part = part.strip()
        if part:
            yield part, is_q


def analyze_sequence(text: str, direction: str = "unknown", reference_at=None) -> dict:
    """Analyze an ordered arrow-separated scenario or multiline turn sequence."""
    turns = [t.strip() for t in re.split(r"\s*→\s*|\n+", text or "") if t.strip()]
    results = [analyze_turn(t, direction, reference_at) for t in turns]
    outcome = "none"
    last = dict(results[-1]) if results else dict(analyze_turn("", direction, reference_at))

    if results and results[0]["outcome"] == "untrusted":
        outcome = "untrusted"
        final = results[0]
    elif results and results[-1]["outcome"] == "done_signal" and any(r["outcome"] == "candidate" for r in results[:-1]):
        outcome = "suggest_complete"
        final = dict(results[-1], outcome="suggest_complete", reason="no_auto_write")
    elif results and results[-1]["outcome"] == "reschedule_signal" and any(r["outcome"] == "candidate" for r in results[:-1]):
        outcome = "suggest_reschedule"
        final = dict(results[-1], outcome="suggest_reschedule", reason="confirm")
    else:
        chosen = next((r for r in results if r["outcome"] in ("candidate", "conditional", "historical_review", "untrusted")), None)
        final = chosen or last
        outcome = final["outcome"]
        if outcome == "done_signal" or outcome == "cancel_signal" or outcome == "reschedule_signal":
            outcome = "none"

    return dict(final, outcome=outcome, turns=results)


def case_label(result: dict) -> str:
    outcome = result["outcome"]
    if outcome == "none":
        return "none"
    if outcome == "conditional":
        return "conditional:no_due"
    if outcome == "untrusted":
        return "untrusted:no_execution"
    if outcome == "historical_review":
        return "historical_review:no_alert"
    if outcome == "suggest_complete":
        return "suggest_complete:no_auto_write"
    if outcome == "suggest_reschedule":
        return "suggest_reschedule:confirm"
    if outcome == "candidate":
        who = "joint" if result.get("joint") else result.get("executor", "unknown")
        due = result.get("due")
        return f"candidate:{who}" + (f":{due}" if due else "")
    return "none"
