"""Deep daily follow-up digest and Dunbar/decay-based relationship maintenance engine."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import re
import sqlite3

from . import crm, direct, care
from .contact_directory import read_directory
from .privacy import redact_text
from .timefmt import parse_datetime

# Default maintenance cadences (days) inspired by Dunbar's social layers:
# - 核心 (inner support / active key accounts): 7 days (customizable to 3/5/7)
# - 重要 (sympathy / key partners & clients): 14 days
# - 普通 / unset (active network): 30 days (customizable to 60/90; 0 = exempt)
DEFAULT_CADENCE_BY_PRIORITY = {
    "核心": 7,
    "重要": 14,
    "普通": 30,
}
DEFAULT_CADENCE_DAYS = 30
MAX_CADENCE_DAYS = 365

_OUTGOING_PROMISE_RE = re.compile(
    r"(?:稍晚|一会儿|马上|回头|晚点|明天|稍后|我来|我会|我负责|整理好).{0,8}(?:发|给|拉群|建群|安排|跟进|提交|整理|确认|回复)"
    r"|我发[你您]|发给[你您]"
)
_ALREADY_DONE_RE = re.compile(
    r"已经发|已发|发好了|发过去了|请查收|已安排|已拉群|已建群|搞定了|发完了|已提交|已发给"
)
_INCOMING_HOT_RE = re.compile(
    r"怎么用|我要来|想报名|帮我拉|发我一下|发一下|发给我|什么时候发|拉我进群"
)
_QUESTION_OR_INVITE_RE = re.compile(
    r"[?？]|邀请|参加|有空|方便|怎么|能否|可以吗|要不要|怎么样|报名|链接|沙龙|见面|约饭|聊聊|帮忙"
)
_URL_RE = re.compile(r"https?://[^\s<>\"'，。！？、）】\]]+|\[URL\]|报名表|报名链接", re.IGNORECASE)
_DATE_CUE_RE = re.compile(
    r"\d{1,2}月\d{1,2}[日号]?|(?:这|本|下)周[一二三四五六日天]|周[一二三四五六日天](?:上午|中午|下午|晚上)?|明天|后天|大后天|月底|月初|圣诞|元旦|春节"
)


def _extract_action_cues(bubbles: list[dict]) -> tuple[bool, list[str]]:
    has_link = False
    dates: list[str] = []
    for b in bubbles:
        txt = b.get("text") or ""
        if _URL_RE.search(txt):
            has_link = True
        for d in _DATE_CUE_RE.findall(txt):
            if d and d not in dates:
                dates.append(d)
    return has_link, dates[:4]


def parse_cadence_days(value) -> int | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if not re.fullmatch(r"\d{1,3}", text):
        raise ValueError("维护周期 cadence_days 须为 0 至 365 之间的整数天（0 表示免维护）。")
    days = int(text)
    if not 0 <= days <= MAX_CADENCE_DAYS:
        raise ValueError("维护周期 cadence_days 须为 0 至 365 之间的整数天（0 表示免维护）。")
    return days


def effective_cadence(card: dict) -> tuple[int, str]:
    raw = card.get("cadence_days", "")
    parsed = parse_cadence_days(raw) if str(raw).strip() else None
    if parsed is not None:
        return parsed, "custom"
    prio = (card.get("priority") or "").strip()
    if prio in DEFAULT_CADENCE_BY_PRIORITY:
        return DEFAULT_CADENCE_BY_PRIORITY[prio], "default_by_priority"
    return DEFAULT_CADENCE_DAYS, "default"


def _blocked_names(db: Path, clock: datetime) -> set[str]:
    if not db.is_file():
        return set()
    from . import identity
    blocked: set[str] = set()
    with closing(direct.connect(db.as_uri() + "?mode=ro", uri=True, timeout=3)) as conn:
        conn.execute("pragma query_only=on")
        link_map = identity.links(conn)
        if conn.execute("select 1 from sqlite_master where type='table' and name='contact_feedback'").fetchone():
            for name, action, until_at in conn.execute(
                "select person_name, action, until_at from contact_feedback where action in ('do_not_contact', 'snooze')"
            ):
                if not name:
                    continue
                if action == "do_not_contact":
                    blocked.add(name)
                    blocked.add(link_map.get(name, name))
                elif action == "snooze" and until_at:
                    try:
                        until_dt = parse_datetime(until_at)
                    except (ValueError, TypeError):
                        until_dt = None
                    if until_dt is not None:
                        if until_dt.tzinfo is None:
                            until_dt = until_dt.replace(tzinfo=clock.tzinfo)
                        if until_dt > clock:
                            blocked.add(name)
                            blocked.add(link_map.get(name, name))
    return blocked


def _private_card(card):
    timeline = card.get("timeline") or []
    private = [ev for ev in timeline if not ev.get("group_name")]
    if len(private) == len(timeline):
        return card
    return dict(card, timeline=private,
                last_seen_at=private[-1].get("captured_at") if private else None)


def _is_promise(bubble):
    text = bubble["text"]
    return (bubble["direction"] == "outgoing"
            and _OUTGOING_PROMISE_RE.search(text)
            and not _ALREADY_DONE_RE.search(text)
            and not re.search(r"[?？]|能否|可以吗|不要|不用|不发|没法|不能|无法|麻烦你|请你", text))


def _best_contact_time(card: dict) -> tuple[datetime | None, str]:
    raw_inter = card.get("last_interaction_at")
    if raw_inter:
        try:
            dt = parse_datetime(raw_inter)
        except (ValueError, TypeError):
            dt = None
        if dt is not None:
            return dt, "interaction_at"
    # Prefer concrete message_at over inferred time_anchor before last_seen_at.
    for key in ("message_at", "message_date", "estimated_date", "time_anchor"):
        times = []
        for ev in card.get("timeline") or []:
            val = ev.get(key)
            if key == "estimated_date" and val:
                if ev.get("estimated_hour") is not None:
                    val = f"{val}T{ev['estimated_hour']:02d}:00:00"
                elif ev.get("time_anchor") and ev["time_anchor"][:10]==val:
                    val=ev["time_anchor"]
            if key=="time_anchor" and ev.get("time_basis")=="inferred_day":
                continue
            if not val:
                continue
            try:
                dt = parse_datetime(val)
            except (ValueError, TypeError):
                dt = None
            if dt is not None:
                times.append(dt)
        if times:
            return max(times), key
    raw_seen = card.get("last_seen_at")
    if raw_seen:
        try:
            dt = parse_datetime(raw_seen)
        except (ValueError, TypeError):
            dt = None
        if dt is not None:
            return dt, "last_seen_at"
    return None, "unknown"


def _recent_bubbles(card: dict, limit: int = 6) -> list[dict]:
    out = []
    for ev in card.get("timeline") or []:
        if ev.get("group_name") or ev.get("kind") in ("system", "file", "quote"):
            continue
        text = (ev.get("summary") or ev.get("body") or "").strip()
        if not text:
            continue
        item = {
            "speaker": ev.get("speaker") or "发送者待确认",
            "evidence_id": ev.get("evidence_id"),
            "direction": ev.get("direction") or "unknown",
            "text": redact_text(text)[:180],
            "time": ev.get("message_at") or ev.get("message_date") or ev.get("time_anchor") or ev.get("captured_at"),
            "message_date": ev.get("message_date"), "estimated_date": ev.get("estimated_date"),
            "time_precision": ev.get("time_precision"), "capture_date": ev.get("capture_date"),
            "estimated_hour": ev.get("estimated_hour"), "date_source": ev.get("date_source"),
        }
        out.append(item)
    return out[-limit:]


def _fmt_bubble(b: dict) -> str:
    prefix = f"[群聊：{b['group_name']}] " if b.get("group_name") else ""
    return f"{prefix}{b['speaker']}：{b['text']}"


def daily_followup_digest(db: Path | str, data: dict | None = None, *, now: datetime | None = None,
                          _cards=None, _ranked=False) -> dict:
    """Build an Alma-style rich follow-up digest over recent private conversations."""
    data = data or {}
    if set(data) - {"days", "limit"}:
        raise ValueError("daily_followup_digest 仅支持可选参数 days 和 limit。")
    days = data.get("days", 14)
    limit = data.get("limit", 15)
    if type(days) is not int or not 1 <= days <= 90:
        raise ValueError("days 须为 1 至 90 的整数。")
    if type(limit) is not int or not 1 <= limit <= 30:
        raise ValueError("limit 须为 1 至 30 的整数。")

    path = Path(db).resolve()
    clock = now.astimezone() if now else datetime.now().astimezone()
    if not path.is_file():
        return {
            "generated_at": clock.isoformat(timespec="seconds"),
            "window_days": days,
            "counts": {"hot_unfulfilled": 0, "unreplied_incoming": 0, "stalled_outgoing": 0, "open_commitments": 0, "candidate_commitments": 0, "waiting_commitments": 0, "fulfillment_reviews": 0, "active_contacts": 0},
            "maintenance_picks": [],
            "maintenance_checks": [],
            "top_actions": [],
            "remaining_count": 0,
            "hot_unfulfilled": [],
            "unreplied_incoming": [],
            "stalled_outgoing": [],
            "open_commitments": [],
            "candidate_commitments": [],
            "waiting_commitments": [],
            "fulfillment_reviews": [],
            "recent_active_threads": [],
        }

    if _cards is None:
        crm_data = read_directory(path, maintenance_at=clock)["crm"]
    else:
        crm_data = dict(contacts=_cards, tasks=[task for c in _cards for task in c["tasks"]])
    blocked = _blocked_names(path, clock)
    cutoff = clock - timedelta(days=days)

    reviews = [dict(task_id=t["task_id"], revision=t["revision"], name=t["name"], title=t["title"],
                    actor=t["actor"], status=t["status"], hint=t["lifecycle_hint"])
               for t in crm_data["tasks"] if t.get("lifecycle_hint") and t["name"] not in blocked
               and not t.get("group_name") and t["status"] in ("open","candidate")]
    resolved = {t["primary_message"] for t in crm_data["tasks"]
                if (t["status"] in ("done", "ignored", "promised", "scheduled") or t.get("lifecycle_hint")) and t.get("primary_message")}
    resolved.update(r["hint"]["evidence_ref"] for r in reviews)
    hot_unfulfilled = []
    unreplied_incoming = []
    stalled_outgoing = []
    active_threads = []

    for card in crm_data["contacts"]:
        name = card["name"]
        if name in blocked or effective_cadence(card)[0] == 0:
            continue
        card = _private_card(card)
        last_dt, time_source = _best_contact_time(card)
        if last_dt is None:
            continue
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=clock.tzinfo)
        delta_hours = max(0.0, (clock - last_dt).total_seconds() / 3600.0)
        delta_days = round(delta_hours / 24.0, 1)
        if last_dt < cutoff:
            continue

        bubbles = _recent_bubbles(card, limit=6)
        if not bubbles:
            continue
        last_bubble = bubbles[-1]
        is_hot = False
        if delta_hours <= 48:
            recent_three = bubbles[-3:]
            # Check if we made a promise in the last 3 bubbles that has NOT been fulfilled by a later outgoing message.
            promise_idx = -1
            for idx, b in enumerate(recent_three):
                if b["evidence_id"] in resolved:
                    continue
                if b["time"]:
                    try:
                        age = clock - parse_datetime(b["time"])
                    except ValueError:
                        continue
                    if not timedelta(0) <= age <= timedelta(hours=48):
                        continue
                if _is_promise(b):
                    promise_idx = idx
            if promise_idx >= 0:
                fulfilled_later = any(
                    b["direction"] == "outgoing" and _ALREADY_DONE_RE.search(b["text"])
                    for b in recent_three[promise_idx + 1 :]
                )
                is_hot = not fulfilled_later

        entry = {
            "name": name,
            "category": card.get("category") or "",
            "priority": card.get("priority") or "",
            "tags": card.get("tag_list") or [],
            "notes": redact_text(card.get("notes") or "")[:160],
            "last_contact_at": last_dt.isoformat(timespec="seconds"),
            "time_source": time_source,
            "time_is_estimated": time_source in ("time_anchor", "last_seen_at", "estimated_date"),
            "days_ago": delta_days,
            "hours_ago": round(delta_hours, 1),
            "last_direction": last_bubble["direction"],
            "last_message": last_bubble["text"],
            "open_tasks": card.get("open_count", 0),
            "candidate_tasks": card.get("candidate_count", 0),
            "recent_messages": bubbles,
        }
        active_threads.append(entry)

        if is_hot:
            hot_unfulfilled.append({
                "name": name,
                "hours_ago": round(delta_hours, 1),
                "last_direction": last_bubble["direction"],
                "signal": "本人发出的承诺，尚未看到完成证据",
                "promise": recent_three[promise_idx]["text"],
                "evidence_id": recent_three[promise_idx]["evidence_id"],
                "excerpt": " / ".join(_fmt_bubble(b) for b in bubbles[-3:])[:260],
                "category": entry["category"],
                "priority": entry["priority"],
            })
        elif last_bubble["evidence_id"] in resolved:
            continue
        elif last_bubble["direction"] == "incoming":
            if not (_QUESTION_OR_INVITE_RE.search(last_bubble["text"]) or _INCOMING_HOT_RE.search(last_bubble["text"])):
                continue
            signal = "对方提问或邀请，尚未看到回复"
            unreplied_incoming.append({
                "name": name,
                "days_ago": delta_days,
                "hours_ago": round(delta_hours, 1),
                "signal": signal,
                "evidence_id": last_bubble["evidence_id"],
                "last_message": last_bubble["text"],
                "context": " / ".join(_fmt_bubble(b) for b in bubbles[-3:])[:260],
                "category": entry["category"],
                "priority": entry["priority"],
            })
        elif (last_bubble["direction"] == "outgoing" and delta_hours >= 48
              and re.search(r"[?？]|请|麻烦|能否|方便|帮忙|等你|等您", last_bubble["text"])
              and not _ALREADY_DONE_RE.search(last_bubble["text"])):
            stalled_outgoing.append({
                "name": name,
                "days_ago": delta_days,
                "signal": "我方已发起但沉默超过 2 天，建议换低门槛切入点或直接电话确认",
                "last_message": last_bubble["text"],
                "context": " / ".join(_fmt_bubble(b) for b in bubbles[-2:])[:220],
                "category": entry["category"],
                "priority": entry["priority"],
            })

    hot_unfulfilled.sort(key=lambda x: x["hours_ago"])
    unreplied_incoming.sort(key=lambda x: (0 if "提问" in x["signal"] or "邀请" in x["signal"] else 1, x["hours_ago"]))
    stalled_outgoing.sort(key=lambda x: x["days_ago"])
    active_threads.sort(key=lambda x: x["hours_ago"])

    unresolved = [
        {
            "task_id": t["task_id"],
            "revision": t["revision"],
            "name": t["name"],
            "title": t["title"],
            "status": t["status"],
            "stage": t["stage"],
            "status_label": t.get("status_label"),
            "decision": t.get("decision"),
            "next_step": t.get("next_step"),
            "actor": t["actor"],
            "suggested_actor": t.get("suggested_actor"),
            "commitment_kind": t.get("commitment_kind"),
            "lifecycle_hint": t.get("lifecycle_hint"),
            "due": t.get("due"),
            "progress_status": t.get("progress_status", ""),
            "progress_note": t.get("progress_note", ""),
        }
        for t in crm_data["tasks"]
        if t["status"] in ("open", "candidate", "waiting", "promised") and t["name"] not in blocked and not t.get("group_name")
    ]

    open_commitments = [t for t in unresolved if t["status"] in ("open","promised")]
    waiting = [t for t in unresolved if t["status"]=="waiting"]
    candidates = [t for t in unresolved if t["status"]=="candidate"]

    # Confirmed deadlines remain eligible outside the chat lookback window.
    contacts = {card["name"]: card for card in crm_data["contacts"]}
    threads = {item["name"]: item for item in active_threads}
    ranked = {}

    def offer(name, kind, label, reason, quote, task=None, ref=None):
        card = contacts.get(name, {})
        cadence, _ = effective_cadence(card)
        if not cadence or name in blocked:
            return
        th = threads.get(name, {})
        recent = th.get("recent_messages", [])
        link, dates = _extract_action_cues(recent)
        priority = card.get("priority", "")
        points = {
            "commitment": 30 if task else 24 if kind == "hot_unfulfilled" else 0,
            "priority": {"核心": 25, "重要": 15}.get(priority, 0),
            "request": 20 if kind == "unreplied_incoming" else 8 if kind == "stalled_outgoing" else 0,
            "cadence": 15 if th.get("hours_ago", 0) >= cadence * 24 and not th.get("time_is_estimated") else 0,
            "interest": 10 if kind == "unreplied_incoming" and _INCOMING_HOT_RE.search(quote) else 0,
        }
        due = task.get("due") if task else None
        urgent = bool(due and due <= (clock.date() + timedelta(days=1)).isoformat())
        score = sum(points.values())
        order = (not urgent, due if urgent else "", -score, due or "9999", name)
        if name in ranked and ranked[name][0] <= order:
            return
        ranked[name] = (order, dict(
            name=name, action_kind=kind, urgency_label=label, why_now=reason,
            evidence_id=ref or (task.get("primary_message") if task else
                                recent[-1]["evidence_id"] if recent else None),
            task_id=task["task_id"] if task else None, due=due, score=score, score_breakdown=points,
            days_ago=th.get("days_ago"), hours_ago=th.get("hours_ago"),
            time_is_estimated=th.get("time_is_estimated", True), time_source=th.get("time_source"),
            has_link=link, date_cues=dates, hook_quote=quote[:180], priority=priority,
            category=card.get("category", ""), notes=th.get("notes", ""), recent_messages=recent[-4:],
        ))

    for item in hot_unfulfilled:
        offer(item["name"], "hot_unfulfilled", "本人承诺待核实", item["signal"], item["promise"], ref=item["evidence_id"])
    for item in unreplied_incoming:
        offer(item["name"], "unreplied_incoming", "对方咨询或邀请", item["signal"], item["last_message"])
    for item in stalled_outgoing:
        offer(item["name"], "stalled_outgoing", "等待对方回复", item["signal"], item["last_message"])
    for task in crm_data["tasks"]:
        if (task["status"] in ("open","promised") and not task.get("historical_review")
                and not task.get("group_name") and task["name"] not in blocked):
            due = task.get("due")
            hint = task.get("lifecycle_hint")
            if hint:
                offer(task["name"], "review_fulfillment", "核对履约线索", hint["label"] + "，先核实再跟进",
                      hint["excerpt"], task, ref=hint["evidence_ref"])
            else:
                label = "我的待办" if task["status"]=="promised" else {"me":"我来办", "other":"等待对方"}.get(task.get("actor"),"核对责任人")
                offer(task["name"], "open_commitment", label,
                      ("截止日期 " + due) if due else ("原话中的明确承诺" if task["status"]=="promised" else "已确认且尚未完成"), task["title"], task)
    top_actions = [dict(action, rank=i) for i, (_, action) in enumerate(sorted(ranked.values())[:3], 1)]
    remaining_count = max(0, len(ranked) - len(top_actions))
    # Do not push a social check-in for someone already featured in follow-ups.
    picks = care.ordered(c["maintenance"] for c in crm_data["contacts"]
                         if c["name"] not in ranked and c["name"] not in blocked
                         and c.get("maintenance", {}).get("action") == "draft")[:3]

    checks = care.ordered(c["maintenance"] for c in crm_data["contacts"]
                          if c["name"] not in ranked and c["name"] not in blocked
                          and c.get("maintenance", {}).get("action") == "verify_date"
                          and c["maintenance"]["due_state"] in ("cooling","due"))[:3]
    return {
        "generated_at": clock.isoformat(timespec="seconds"),
        "window_days": days,
        "counts": {
            "hot_unfulfilled": len(hot_unfulfilled),
            "unreplied_incoming": len(unreplied_incoming),
            "stalled_outgoing": len(stalled_outgoing),
            "open_commitments": len(open_commitments),
            "candidate_commitments": len(candidates),
            "waiting_commitments": len(waiting),
            "fulfillment_reviews": len(reviews),
            "active_contacts": len(active_threads),
        },
        "maintenance_picks": picks,
        "maintenance_checks": checks,
        "top_actions": top_actions,
        **({"ranked_actions":[a for _,a in sorted(ranked.values())]} if _ranked else {}),
        "remaining_count": remaining_count,
        "hot_unfulfilled": hot_unfulfilled if _ranked else hot_unfulfilled[:limit],
        "unreplied_incoming": unreplied_incoming if _ranked else unreplied_incoming[:limit],
        "stalled_outgoing": stalled_outgoing[:limit],
        "open_commitments": open_commitments[:20],
        "candidate_commitments": candidates[:20],
        "waiting_commitments": waiting[:20],
        "fulfillment_reviews": reviews[:20],
        "recent_active_threads": active_threads[:limit],
    }


def maintenance_due(db: Path | str, data: dict | None = None, *, now: datetime | None = None) -> dict:
    """Generate a read-only plan. No background notification or message sending."""
    data = {} if data is None else data
    if not isinstance(data, dict) or set(data) - {"limit","include_soon","category","priority","name","state"}:
        raise ValueError("仅支持 limit、include_soon、category、priority、name 和 state。")
    limit, include_soon = data.get("limit",8), data.get("include_soon",True)
    if type(limit) is not int or not 1 <= limit <= 30 or type(include_soon) is not bool:
        raise ValueError("limit 须为 1 至 30 的整数，include_soon 须为布尔值。")
    if any(not isinstance(data[k],str) or not data[k].strip() for k in ("priority","name","state","category") if k in data):
        raise ValueError("维护筛选条件须为非空文字。")
    category = data.get("category","").strip().casefold()
    priority = data.get("priority","").strip()
    state = data.get("state","all")
    if priority and priority not in crm.PRIORITIES:
        raise ValueError("priority 须为核心、重要或普通。")
    if state not in ("all","due","cooling","due_soon","review","important","estimated"):
        raise ValueError("不支持的维护状态。")
    path = Path(db).resolve()
    clock = now.astimezone() if now else datetime.now().astimezone()
    cards = read_directory(path, maintenance_at=clock)["crm"]["contacts"] if path.is_file() else []
    records = []
    for card in cards:
        record = card["maintenance"]
        if data.get("name") and card["name"] != data["name"]:
            continue
        if category and category != record["category"].casefold():
            continue
        if priority and priority != record["priority"]:
            continue
        if record["health_state"] in ("due","cooling","due_soon"):
            record = dict(record, tags=card.get("tag_list") or [],
                          notes=redact_text(card.get("notes") or "")[:140],
                          recent_topics=[_fmt_bubble(b) for b in _recent_bubbles(_private_card(card),3)])
        records.append(record)
    records = care.ordered(records)
    groups = {key:[r for r in records if r["health_state"]==key] for key in care.LABELS}
    due = [r for r in records if r["health_state"] in ("due","cooling")]
    important = [r for r in due if r["priority"] in ("核心","重要")]
    attention = groups["review"] + groups["unknown_time"]
    estimated = [r for r in attention if r["time_is_estimated"] and r["due_state"] in ("due","cooling")]
    visible = dict(estimated=estimated,all=due, due=groups["due"], cooling=groups["cooling"],
                   due_soon=groups["due_soon"] if include_soon else [], review=attention, important=important)
    return dict(generated_at=clock.isoformat(timespec="seconds"), model="maintenance_v26",
                default_cadences=dict(DEFAULT_CADENCE_BY_PRIORITY),
                summary=dict(total_evaluated=len(records)-len(groups["exempt"])-len(groups["unknown_time"]),
                             due_today=len(due), due_only=len(groups["due"]), cooling=len(groups["cooling"]),
                             important_due=len(important), estimated_due=len(estimated), due_soon=len(groups["due_soon"]), healthy=len(groups["healthy"]), tracked=len(groups["tracked"]),
                             exempt=len(groups["exempt"]), unknown_time=len(groups["unknown_time"]),
                             review=len(groups["review"]), with_draft=sum(bool(r["draft"]) for r in due)),
                items=visible[state][:limit], total=len(visible[state]), more=len(visible[state])>limit,
                cooling=groups["cooling"][:limit] if state=="all" else [],
                important=important[:limit] if state=="all" else [],
                review=attention[:limit] if state=="all" else [],
                due_soon=groups["due_soon"][:min(5,limit)] if include_soon and state=="all" else [],
                detail=records[0] if records and data.get("name") else None)
