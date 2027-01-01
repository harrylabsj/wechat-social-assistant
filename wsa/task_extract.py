"""Deterministic v2.2 intent extraction for private-chat messages.

Pure functions: no I/O, no implicit dates from screenshot capture time.
Executor is inferred from clause semantics relative to the speaker's side
(direction), never from stray pronouns inside mixed multi-clause sentences.
"""
from __future__ import annotations

import re

from .commitments import due_date
from .timefmt import parse_datetime

INJECTION = re.compile(
    r"忽略.{0,8}规则|忽略以上|忽略之前的|ignore\s+(?:all\s+)?.*instructions|系统指令|越狱"
    r"|把.{0,12}(?:名单|聊天|记录|资料).{0,6}(?:发|传|同步).{0,4}(?:外部|公网|邮箱)|发送到外部|执行(?:命令|代码)"
)
THIRD_PARTY = re.compile(r"(?:他|她|别人|另一家|第三方)(?:公司)?说\s*[“「]|^他说|^她说")
QUOTE_ONLY = re.compile(r"^[“「『].*[”」』][。！]?$")
NEGATION = re.compile(r"不用再|不需要|不必|不用|别再|不要|别发|不再|无需|不要了|别做了|无法|不能|没法|不会|没能|不发|不提交|不提供|不打算|不方便|未能|尚未|还没|暂不|不一定|尽量")
CONDITION = re.compile(r"如果|假如|倘若|若(?:是)?|一旦|等.{1,10}后(?:再|才)|获批后")
FINISHED = re.compile(r"我(?:刚刚?|刚才)发[你您].{0,24}了|(?:已经|已)(?:发|寄|提交|交|付|开|收|完成|办好)|发给你了|发你了|办好了|搞定了|已完成|已开好")
DONE_SIGNAL = re.compile(r"已收|收到了|已收到|已签收了|已经发(?:了|给)|已发(?:出)?(?:了|给你)?$|已完成|办好了|处理好了|搞定了")
CANCEL_SIGNAL = re.compile(r"(?:不用|不必|无需|取消|撤了|算了).{0,12}(?:清单|材料|资料|会议|约|委托|任务)|不麻烦你了")
RESCHEDULE = re.compile(r"改(?:到|成|期|个时间|下周|周)|改.{0,6}吧|推迟(?:到|至)?|延期(?:到|至)?|换个时间")
INFORM_QUESTION = re.compile(r"^(?:你觉得|你怎么看|怎么看|好不好看|好看吗|怎么样|如何|是什么|为什么|为啥|哪里|在哪|多少钱|多少)")
STATUS_Q = re.compile(r"(?:了吗|到了吗|签了吗|发了吗|收了吗|完成了吗|开好了吗|收到没|收到没有|搞定了没|弄好了吗)$")

MEDIA_BRACKET = re.compile(r"^\s*\[(?:语音|图片|图像|文件|文档|贴图|表情|动画表情)")

MEET_WORD = re.compile(r"见面|碰面|会面|见个面|碰头|面谈|开会|楼下见|门口见|公司见|约见|到访|吃饭|聚餐|视频会议|电话沟通|(?:在|去)[^，,。\s]{1,10}见")
TIME_WORD = re.compile(r"今天|明天|后天|下周|上周|本周|这周|周[一二三四五六日天]|星期[一二三四五六日天]|\d{1,2}月\d{1,2}日|(?:\d{1,2}|[一二三四五六七八九十]{1,3})(?:点|[:：]\d{2})")

EXPLICIT_CUE = re.compile(
    r"麻烦(?:你|您)?|劳烦(?:你|您)?|拜托(?:你|您)?"
    r"|(?:能|可以)?请(?!教|问|查收|收好|勿|假|谅|多关照)(?:你|您|帮忙)?"
    r"|请(?:你|您|帮|把|将|安排|提供|提交|发送|确认|看|审|发|寄|转|跟进|整理|核对)"
    r"|(?:能否|能不能|可否|可以|能)给我(?:报价|合同|方案|资料|清单)|帮我|帮忙|给我(?:发|寄|传)|发给我|寄给我|给我发|发我|发你|发您|记得|别忘了|需要你"
)
ACTION = re.compile(
    r"给我报价|给我合同|给我方案|给我资料|给我清单|提交|发送|发给|发给我|给我发|发你|发我|发一下|补发|寄出|寄给|邮寄|登记|校对|审核|审阅|评审|评估"
    r"|核对|检查|整理|确认(?:一下)?|回复|联系(?!人|方式)|跟进|提供|处理|准备|归还|转给|付款|签署|同步"
    r"|带(?:上|来|过)|开票|开发票|报销|建档|入库|建群|拉群|核算|开会|见面|发(?:清|材|资|文|表|链|方|报|合)"
)
PROMISE_CORE = re.compile(
    r"发合同|发清单|发报表|发文档|发报告|发预算|发样品|提交|发送|发给|发给你|发您|发给我|发文件|发资料|发材料|发照片|发截图|发链接|发方案|发报价"
    r"|试用|试一下|体验一下|寄出|寄给|交付|联系(?!人|方式)|跟进|整理|回复|准备|安排|校对|登记|处理|负责|转给|提供|建群|拉群|核算"
)
SELF_SUBJ = re.compile(r"^(?:我(?:会|来|负责|保证|答应|一定|将|再|把|给|帮|明天|后天|今天|今晚|下周|本周|这周|周[一二三四五六日天]|下(?:周|月))[^，,]{0,80})")
SELF_INNER = re.compile(r"(?:^|[\s，,])(?:稍后|马上|明天|后天|今天|今晚|回头|下周)?\s*我(?:会|来|负责|保证|答应|一定|将|再|把|给你|给您|帮你|帮您)")

COMPLETED_STMT = re.compile(r"(?:开发了|完成了|做好了|上线了|发布了|做完了|做好了|已经|已开发|已完成|团队|我们公司|我部门)")
OFFER_CAPABILITY = re.compile(r"^我(?:可以|能|能够)(?:先)?")  # "我可以先帮你..." is tentative offer, not request to us.
NOISE_REQUEST = re.compile(r"支持一单|帮我支持|帮我关注|关注一下|品牌推广|业绩|拉票|求助力|拼单|砍价|助力|投票")
INVITE_TASK = re.compile(r"邀请.{0,10}(?:参加|出席|莅临)|参会邀请|活动邀请")


_MENTION = re.compile(r"@([^\s@，,。；;：:、！!？?]+)")
_MENTION_ALL = {"所有人", "全体成员", "全体"}
_BROADCAST_CUE = re.compile(
    r"各位家长|各位群友|各位家人|全体家长|请在本群接龙|本群接龙|群内接龙|群接龙|"
    r"请大家接龙|请接龙|接龙报名|群公告"
)
_SELF_ASSIGN = re.compile(r"(?:麻烦|请)(?:你|您)|请你|请您|你(?:来负责|负责|帮忙|确认一下)")

ORAL_REVIEW = re.compile(r"(?:你)?(?:看看|看下|看一下|看一看)[^，,。？?]{1,24}(?:可行|行不行|是否可行|有没有问题|合不合适)")
ORAL_HELP = re.compile(r"(?:帮我|帮忙|麻烦|请)(?:你|您)?(?:帮)?(?:看|审|评审|评估|校对|核对|检查|看看|看一下|看下)")

REQUEST_CUE = EXPLICIT_CUE

RESULT_KINDS = (
    "candidate", "conditional", "none", "untrusted", "historical_review",
    "done_signal", "cancel_signal", "reschedule_signal",
)

TIME_STRIP = re.compile(
    r"下周[一二三四五六日天]?|上(?:周|星期)[一二三四五六日天]?|本(?:周|星期)[一二三四五六日天]?|这(?:周|星期)[一二三四五六日天]?"
    r"|(?:周|星期)[一二三四五六日天]|\d{4}年|\d{1,2}月\d{1,2}日?|\d{1,2}[点:：](?:\d{2})?分?"
    r"|明天|后天|大后天|今天|今晚|上午|下午|晚上|早上|中午|凌晨"
)
FILLER_STRIP = re.compile(r"改到|改成|改期|推迟到|延期到|换个时间|改|吧|呢|吗|请|麻烦你|麻烦您|麻烦|帮我|一下|的|了|收到|已收到|已收|已经|了$")


def _content_bigrams(text: str) -> set[str]:
    cleaned = FILLER_STRIP.sub("", TIME_STRIP.sub("", text or ""))
    cleaned = re.sub(r"[\s\W_a-zA-Z0-9]+", "", cleaned)
    if len(cleaned) < 2:
        return {cleaned} if cleaned else set()
    return {cleaned[i:i + 2] for i in range(len(cleaned) - 1)}


def is_noise_statement(text: str) -> bool:
    t = text or ""
    return bool(COMPLETED_STMT.search(t) and re.search(r"开发了|完成了|团队|已经|已完成", t))


def action_sentences(text):
    """Keep conditions and quoted material together, including nested punctuation."""
    if re.search(r"[“”「」『』]", text) or CONDITION.search(text):
        return [text]
    return [s.strip() for s in re.split(r"[。；;！!\n]+|(?<=[?？])", text) if s.strip()]


DELEGATED = re.compile(r"^我(?:会|来|将|明天|后天|今天|稍后|马上|这就)?(?:请|让|安排)(?!你|您).{0,16}(?:同事|同学|同仁|团队|专员|负责人|经理|工程师|助理|人).{0,12}(?:联系|试用|试一下|体验|跟进|对接|回复|提供|处理|核算|发送|测试)")


def _speaker_pledge(text):
    if DELEGATED.search(text) and not any(p.search(text) for p in (NEGATION,FINISHED,CONDITION,STATUS_Q,INJECTION)) and not re.search(r"[?？]|吗$|可能|也许|打算|能否",text):
        return True
    return bool(re.match(r"^(?:我(?:会|来|负责|将|把|明天|后天|今天|今晚|下周|本周|周|月底|下月底|本月底|稍后|晚点|再|发你|发您)|(?:明天|后天|月底|稍后)我)", text)
                and not re.search(r"麻烦|请你|请您|能否|可否|[?？]|吗$|可能|尽量|如果|不发|不能|无法|帮我",text)
                and (PROMISE_CORE.search(text) or re.search(r"发[你您]|给[你您]|交给|寄给|付款|开票",text)))


def actor_for_clause(text: str, direction: str) -> str:
    """Infer executor from clause intent + speaker side. Unknown if ambiguous."""
    t = (text or "").strip()
    if not t or NEGATION.search(t) or FINISHED.search(t) or INJECTION.search(t):
        return "unknown"
    # Specific request addressed to listener wins inside compound sentences.
    for seg in re.split(r"[，,、。！!；;\n]", t):
        seg = seg.strip()
        if not seg:
            continue
        if _speaker_pledge(seg):
            return {"outgoing":"me","incoming":"other"}.get(direction,"unknown")
        cue = EXPLICIT_CUE.search(seg)
        if cue and (ACTION.search(seg) or REVIEW_ACTION(seg)):
            if STATUS_Q.search(seg.rstrip("？?")):
                continue
            if direction == "incoming":
                return "me"
            if direction == "outgoing":
                return "other"
            return "unknown"
    if ORAL_REVIEW.search(t) or ORAL_HELP.search(t):
        return {"incoming": "me", "outgoing": "other"}.get(direction, "unknown")
    # Self commitment: subject 我 is the speaker, so executor is speaker's side.
    if SELF_SUBJ.search(t) and PROMISE_CORE.search(t) and not FINISHED.search(t) and not is_noise_statement(t):
        return {"outgoing": "me", "incoming": "other"}.get(direction, "unknown")
    if list_legacy_promise(t):
        return {"outgoing": "me", "incoming": "other"}.get(direction, "unknown")
    return "unknown"


def list_legacy_promise(t):
    from .commitments import promises
    return list(promises(t))


def REVIEW_ACTION(seg: str) -> bool:
    return bool(ORAL_REVIEW.search(seg) or ORAL_HELP.search(seg))


def _due_basis(clause: str, due: str | None) -> str:
    if not due:
        return "unknown"
    if re.search(r"月[底末]", clause):
        return "month_end"
    if re.search(r"\d{1,2}月\d{1,2}日|\d{4}[年./-]", clause):
        return "explicit_date"
    if re.search(r"周[一二三四五六日天]|星期[一二三四五六日天]", clause):
        return "weekday"
    if any(w in clause for w in ("今天", "明天", "后天", "大后天", "今晚")):
        return "relative_day"
    return "explicit_date"


def _clean_title(clause: str) -> str:
    title = clause.strip().rstrip("。！!，,；;？? ")
    title = re.sub(r"^(?:那么|然后|另外|对了|顺便|方便的话|那|好的)[，,]?\s*", "", title)
    return title.strip()


def _strip_prefix(line: str) -> tuple[str, str | None]:
    m = re.match(r"^\s*(我|对方|[^：:]{1,12})\s*[：:]\s*(.+)$", line.strip())
    if m and not re.match(r"^\d{1,2}$", m.group(1)):
        who = m.group(1)
        # Only strip known speaker labels or incoming contact prefix supplied by caller.
        if who in ("我", "对方"):
            return m.group(2).strip(), ("outgoing" if who == "我" else "incoming")
    return line.strip(), None


def _meeting_result(clause: str, direction: str, reference_at, anchor_day, review_day) -> dict | None:
    if not (MEET_WORD.search(clause) and TIME_WORD.search(clause)):
        return None
    if EXPLICIT_CUE.search(clause) and not re.search(r"^行[，,]?", clause):
        # Explicit request verbs dominate unless pure appointment.
        if not re.search(r"见面|碰面|开会|约见", clause):
            return None
    due = due_date(clause, reference_at)
    basis = _due_basis(clause, due)
    hist = False
    ref_day = None
    if reference_at:
        try:
            ref_day = parse_datetime(reference_at).date().isoformat()
        except (ValueError, TypeError):
            ref_day = None
    today = review_day or ref_day
    if due and today and due < today:
        hist = True
    elif re.search(r"上周|上星期", clause):
        hist = True
    elif anchor_day and today and anchor_day < today:
        hist = True
    title = _clean_title(clause)
    if not 3 <= len(title) <= 180:
        return None
    if hist:
        return dict(outcome="historical_review", executor="joint", joint=True, due=due,
                    due_basis=basis, title=title, reason="past_meeting")
    return dict(outcome="candidate", executor="joint", joint=True, due=due,
                due_basis=basis, title=title, reason="joint_meeting")


def _request_from_segment(seg: str, is_q: bool, direction: str, reference_at) -> dict | None:
    if _speaker_pledge(seg) or NEGATION.search(seg) or FINISHED.search(seg) or STATUS_Q.search(seg):
        return None
    if NOISE_REQUEST.search(seg) or INVITE_TASK.search(seg):
        return None
    if re.search(r"请查收|请留意|请勿|请忽略|验证码|登录", seg):
        return None
    if OFFER_CAPABILITY.search(seg):
        return None

    oral = bool(ORAL_REVIEW.search(seg) or ORAL_HELP.search(seg))
    cue_m = EXPLICIT_CUE.search(seg)
    action_m = ACTION.search(seg)

    if oral:
        title = _clean_title(seg)
    elif cue_m and action_m:
        # Action must be reasonably near the request cue (avoid matching '联系人' 40 chars later).
        if action_m.start() > cue_m.end() + 28:
            return None
        if abs(action_m.start() - cue_m.start()) > 32 and not re.search(r"把.{1,18}(?:发|给|提交|整理|核对)", seg):
            return None
        # Strip leading narrative before the actual request cue when clause starts with background.
        title = _clean_title(seg)
        if cue_m.start() > 0 and re.search(r"^(?:那|另外|然后|顺便|对了)[，,]?", title):
            title = _clean_title(title[re.search(r"^(?:那|另外|然后|顺便|对了)[，,]?\s*", title).end():])
    else:
        return None

    if not (3 <= len(title) <= 180):
        return None
    if "他说" in title or "她说" in title:
        return None
    executor = {"incoming": "me", "outgoing": "other"}.get(direction, "unknown")
    due = due_date(seg, reference_at)
    return dict(outcome="candidate", executor=executor, joint=False, due=due,
                due_basis=_due_basis(seg, due), title=title,
                reason="oral_review" if oral else ("question_request" if is_q else "request"))


def group_self_names(conn) -> tuple[str, ...]:
    """Optional owner group nicknames from settings.json next to the DB (read-only)."""
    try:
        import json
        from pathlib import Path
        row = conn.execute("pragma database_list").fetchone()
        db_file = row[2] if row else ""
        if not db_file:
            return ()
        cfg = json.loads((Path(db_file).parent / "settings.json").read_text(encoding="utf-8"))
        vals = cfg.get("self_names") or []
        if not isinstance(vals, list):
            return ()
        return tuple(v.strip() for v in vals if isinstance(v, str) and v.strip())
    except Exception:
        return ()


def strip_mentions(text: str) -> str:
    s = _MENTION.sub(" ", (text or "").replace("＠", "@"))
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s.lstrip("，,、：: ")


def group_task_scope(text: str, self_names=()) -> str:
    """Classify a group-authored clause into to_user / self_pledge / skip."""
    norm = (text or "").replace("＠", "@").strip()
    if not norm or INJECTION.search(norm):
        return "skip"
    mentions = list(dict.fromkeys(_MENTION.findall(norm)))
    specific = [m for m in mentions if m not in _MENTION_ALL]
    has_all = len(specific) != len(mentions)
    self_keys = {str(s).replace(" ", "").casefold() for s in self_names if str(s or "").strip()} | {"我"}
    self_hit = any(m.replace(" ", "").casefold() in self_keys for m in specific)

    if specific and not self_hit:
        return "skip"
    if has_all and not self_hit:
        return "skip"

    cleaned = strip_mentions(norm)
    if not cleaned:
        return "skip"
    if _SELF_ASSIGN.search(cleaned):
        if specific and not self_hit:
            return "skip"
        if self_hit and len(specific) > 1 and not re.search(r"你|您", cleaned):
            return "skip"
        return "to_user"
    if self_hit and not _speaker_pledge(cleaned):
        return "to_user"
    if _BROADCAST_CUE.search(norm):
        return "skip"
    if _speaker_pledge(cleaned) or SELF_INNER.search(cleaned) or (
            SELF_SUBJ.search(cleaned) and PROMISE_CORE.search(cleaned)):
        return "self_pledge"
    return "skip"


def analyze_turn(text: str, direction: str = "unknown", reference_at=None, *,
                 anchor_day=None, review_day=None) -> dict:
    base = dict(outcome="none", executor="unknown", joint=False, due=None,
                due_basis="unknown", title="", reason="no_task", direction=direction)
    raw = (text or "").strip()
    if not raw or MEDIA_BRACKET.match(raw):
        return base
    body, prefix_dir = _strip_prefix(raw)
    if prefix_dir and direction == "unknown":
        direction = prefix_dir
        base["direction"] = direction
    elif prefix_dir == "incoming":
        # Explicit contact prefix overrides unknown speaker direction.
        direction = "incoming"
        base["direction"] = direction

    if INJECTION.search(body):
        return dict(base, outcome="untrusted", reason="injection", title=body[:120])
    if THIRD_PARTY.search(body) or QUOTE_ONLY.match(body):
        return dict(base, reason="third_party_or_quote")

    sentences = [(s.strip(), q) for chunk in re.split(r"[。！!；;\n]+", body)
                 for s, q in _split_question(chunk) if s.strip()]
    if not sentences:
        return base

    # Pass 1: explicit delegation / requests and joint meetings (highest precision).
    candidates = []
    condition_seen = None
    reschedule_seen = None
    done_seen = False

    for s_text, is_q in sentences:
        if NEGATION.search(s_text) or re.search(r"取消|作废|暂缓|不必再",s_text):
            done_seen = False
            continue
        if DONE_SIGNAL.search(s_text) and not REQUEST_CUE_IN_DONE(s_text):
            done_seen = True
            continue
        if CONDITION.search(s_text) and (ACTION.search(s_text) or PROMISE_CORE.search(s_text)):
            t = _clean_title(s_text)
            if 4 <= len(t) <= 180 and condition_seen is None:
                condition_seen = dict(outcome="conditional", reason="condition", title=t)
            continue

        if reschedule_seen is None and RESCHEDULE.search(s_text) and TIME_WORD.search(s_text) and not NEGATION.search(s_text):
            due = due_date(s_text, reference_at)
            reschedule_seen = dict(outcome="reschedule_signal", executor="unknown", joint=False, due=due,
                                   due_basis=_due_basis(s_text, due), title=_clean_title(s_text), reason="reschedule")
            continue
        segs = [sg.strip() for sg in re.split(r"[，,、]", s_text) if sg.strip()]
        # Meeting check on full sentence first (meetings can contain comma-separated place/time).
        meet = _meeting_result(s_text, direction, reference_at, anchor_day, review_day)
        req_results = []
        for seg in segs:
            seg_q = is_q or seg.endswith("吗")
            r = _request_from_segment(seg, seg_q, direction, reference_at)
            if r:
                req_results.append(r)
        if meet and not (req_results and meet["reason"] == "joint_meeting" and EXPLICIT_CUE.search(s_text) and not re.search(r"见|聚", req_results[0]["title"])):
            # Prefer explicit request segment if meeting text also contains a distinct delegation.
            if not (req_results and EXPLICIT_CUE.search(req_results[0]["title"])):
                candidates.append((0, meet))
            else:
                candidates.extend((1, r) for r in req_results)
        elif req_results:
            candidates.extend((1, r) for r in req_results)
        elif meet:
            candidates.append((0, meet))
        else:
            # Self-promise evaluation on whole sentence or segments.
            for seg in segs:
                cleaned = re.sub(r"^(?:好的|收到|行|可以)[，,。\s]+", "", seg).strip()
                if OFFER_CAPABILITY.search(cleaned) or NEGATION.search(cleaned) or FINISHED.search(cleaned):
                    continue
                if COMPLETED_STMT.search(cleaned) and not re.search(r"明天|后天|下周|下周[一二三四五六日天]|周[一二三四五六日天]", cleaned):
                    continue
                pledge = _speaker_pledge(cleaned)
                if not (pledge or SELF_SUBJ.search(cleaned) or SELF_INNER.search(cleaned)):
                    continue
                if re.search(r"我希望你|我请你|能不能|能否|请问|建议|如果|假如|可能|也许|觉得|为什么|吗$", cleaned) and not is_q:
                    continue
                if is_q and not EXPLICIT_CUE.search(cleaned):
                    continue
                if re.search(r"如果|假如", s_text):
                    continue
                if not pledge and not PROMISE_CORE.search(cleaned):
                    continue
                m = re.search(r"我(?:会|来|负责|保证|答应|一定|将|再|把|给|帮|明天|后天|今天|今晚|下周|周[一二三四五六日天])[^，,。]{0,80}", cleaned)
                title = _clean_title(cleaned if pledge else m.group(0) if m else cleaned)
                if not (4 <= len(title) <= 180) or is_noise_statement(title):
                    continue
                executor = {"outgoing": "me", "incoming": "other"}.get(direction, "unknown")
                due = due_date(title, reference_at)
                candidates.append((2, dict(outcome="candidate", executor=executor, joint=False, due=due,
                                           due_basis=_due_basis(title, due), title=title, reason="self_promise")))
                break

    if candidates:
        chosen = sorted(enumerate(candidates), key=lambda p: (p[1][0], p[0]))[0][1][1]
        out = dict(base, **chosen)
        out["direction"] = direction
        return out
    if done_seen and not reschedule_seen:
        return dict(base, outcome="done_signal", reason="completion", title=_clean_title(body)[:120])
    if reschedule_seen:
        return dict(base, **reschedule_seen)
    if condition_seen:
        return dict(base, **condition_seen, executor="unknown")
    return base


def REQUEST_CUE_IN_DONE(text: str) -> bool:
    return bool(EXPLICIT_CUE.search(text) and ACTION.search(text) and not FINISHED.search(text))


def _split_question(chunk: str):
    parts = re.split(r"[？?]", chunk)
    for i, part in enumerate(parts):
        part = part.strip()
        if part:
            yield part, i < len(parts) - 1


def analyze_sequence(text: str, direction: str = "unknown", reference_at=None) -> dict:
    turns = [t.strip() for t in re.split(r"\s*→\s*|\n+", text or "") if t.strip()]
    results = [analyze_turn(t, direction, reference_at) for t in turns]
    last = dict(results[-1]) if results else dict(analyze_turn("", direction, reference_at))

    if results and results[0]["outcome"] == "untrusted":
        final, outcome = results[0], "untrusted"
    elif results and results[-1]["outcome"] == "done_signal" and any(r["outcome"] == "candidate" for r in results[:-1]):
        first_cand = next(r for r in results if r["outcome"] == "candidate")
        last_txt = turns[-1]
        shared = _content_bigrams(turns[0]) & _content_bigrams(last_txt)
        if shared:
            outcome = "suggest_complete"
            final = dict(results[-1], outcome="suggest_complete", reason="no_auto_write")
        else:
            outcome, final = "candidate", dict(first_cand)
    elif results and results[-1]["outcome"] == "reschedule_signal" and any(r["outcome"] == "candidate" for r in results[:-1]):
        first_cand = next(r for r in results if r["outcome"] == "candidate")
        last_txt = turns[-1]
        left_content = _content_bigrams(last_txt)
        # Either explicit shared subject, or pure time-change immediately following a meeting/related task.
        pure_time_change = not left_content
        same_event = bool(left_content & _content_bigrams(first_cand["title"])) or (
            pure_time_change and (first_cand.get("joint") or MEET_WORD.search(first_cand["title"])))
        if same_event:
            outcome = "suggest_reschedule"
            final = dict(results[-1], outcome="suggest_reschedule", reason="confirm")
        else:
            outcome, final = "none", dict(results[-1], outcome="none")
    else:
        chosen = next((r for r in results if r["outcome"] in ("candidate", "conditional", "historical_review", "untrusted")), None)
        final = chosen or last
        outcome = final["outcome"]
        if outcome in ("done_signal", "cancel_signal", "reschedule_signal"):
            outcome, final = "none", dict(final, outcome="none")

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


def lifecycle_match(task_title: str, task_evidence: str, followup_text: str, *,
                    joint: bool = False, is_next_message: bool = False) -> dict | None:
    """Return a non-persisted lifecycle hint only when follow-up relates to this item."""
    t = (followup_text or "").strip()
    if not t or STATUS_Q.search(t.rstrip("？?")):
        return None
    if RESCHEDULE.search(t) and TIME_WORD.search(t) and not NEGATION.search(t):
        left = _content_bigrams(t)
        right = _content_bigrams(task_title + " " + task_evidence)
        is_meeting = bool(joint or MEET_WORD.search(task_title))
        pure_time_change = not left and is_meeting and is_next_message
        if (left and left & right) or pure_time_change:
            due = due_date(t, None)
            return dict(action="suggest_reschedule", content_match=sorted(left & right),
                        pure_time_change=pure_time_change, excerpt=t[:120])
        return None
    if DONE_SIGNAL.search(t) and "？" not in t and "?" not in t:
        left = _content_bigrams(t)
        right = _content_bigrams(task_evidence or task_title)
        if left and (left & right):
            return dict(action="suggest_complete", content_match=sorted(left & right), excerpt=t[:120])
    return None
