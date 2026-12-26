"""Deep daily follow-up digest and Dunbar/decay-based relationship maintenance engine."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import re
import sqlite3

from . import crm, direct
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
    r"稍晚|一会儿|马上|回头|晚点|明天发|明天给|拉群|建群|整理好发|我来安排|我来跟进|先加上|我发你|我发您|发给你|发给您"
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
    for key in ("message_at", "time_anchor"):
        times = []
        for ev in card.get("timeline") or []:
            val = ev.get(key)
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
        if ev.get("kind") in ("system", "file"):
            continue
        text = (ev.get("summary") or ev.get("body") or "").strip()
        if not text:
            continue
        item = {
            "speaker": ev.get("speaker") or "发送者待确认",
            "direction": ev.get("direction") or "unknown",
            "text": redact_text(text)[:180],
            "time": ev.get("message_at") or ev.get("time_anchor") or ev.get("captured_at"),
        }
        if ev.get("group_name"):
            item["group_name"] = ev["group_name"]
        out.append(item)
    return out[-limit:]


def _fmt_bubble(b: dict) -> str:
    prefix = f"[群聊：{b['group_name']}] " if b.get("group_name") else ""
    return f"{prefix}{b['speaker']}：{b['text']}"


def daily_followup_digest(db: Path | str, data: dict | None = None, *, now: datetime | None = None) -> dict:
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
            "counts": {"hot_unfulfilled": 0, "unreplied_incoming": 0, "stalled_outgoing": 0, "open_commitments": 0, "active_contacts": 0},
            "top_actions": [],
            "remaining_count": 0,
            "hot_unfulfilled": [],
            "unreplied_incoming": [],
            "stalled_outgoing": [],
            "open_commitments": [],
            "recent_active_threads": [],
        }

    directory = read_directory(path)
    crm_data = directory["crm"]
    blocked = _blocked_names(path, clock)
    cutoff = clock - timedelta(days=days)

    hot_unfulfilled = []
    unreplied_incoming = []
    stalled_outgoing = []
    active_threads = []

    for card in crm_data["contacts"]:
        name = card["name"]
        if name in blocked:
            continue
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
                if b["direction"] in ("outgoing", "unknown") and _OUTGOING_PROMISE_RE.search(b["text"]) and not _ALREADY_DONE_RE.search(b["text"]):
                    promise_idx = idx
            if promise_idx >= 0:
                fulfilled_later = any(
                    b["direction"] in ("outgoing", "unknown") and _ALREADY_DONE_RE.search(b["text"])
                    for b in recent_three[promise_idx + 1 :]
                )
                is_hot = not fulfilled_later
            if not is_hot and last_bubble["direction"] == "incoming":
                is_hot = bool(_INCOMING_HOT_RE.search(last_bubble["text"]))

        entry = {
            "name": name,
            "category": card.get("category") or "",
            "priority": card.get("priority") or "",
            "tags": card.get("tag_list") or [],
            "notes": redact_text(card.get("notes") or "")[:160],
            "last_contact_at": last_dt.isoformat(timespec="seconds"),
            "time_source": time_source,
            "time_is_estimated": time_source in ("time_anchor", "last_seen_at"),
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
                "signal": "近期承诺或高热度咨询待闭环",
                "excerpt": " / ".join(_fmt_bubble(b) for b in bubbles[-3:])[:260],
                "category": entry["category"],
                "priority": entry["priority"],
            })
        elif last_bubble["direction"] == "incoming":
            signal = "对方来信/提问/邀请尚未回复" if _QUESTION_OR_INVITE_RE.search(last_bubble["text"]) else "最后一条为对方消息，待判断是否回复"
            unreplied_incoming.append({
                "name": name,
                "days_ago": delta_days,
                "hours_ago": round(delta_hours, 1),
                "signal": signal,
                "last_message": last_bubble["text"],
                "context": " / ".join(_fmt_bubble(b) for b in bubbles[-3:])[:260],
                "category": entry["category"],
                "priority": entry["priority"],
            })
        elif last_bubble["direction"] == "outgoing" and delta_hours >= 48:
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

    # Build focused Top 3 actionable list (Alma-style high-leverage morning push) with URLs & date cues.
    thread_by_name = {t["name"]: t for t in active_threads}
    top_candidates: list[dict] = []
    seen_top: set[str] = set()

    def _add_top(name: str, kind: str, urgency_label: str, why_now: str) -> None:
        if name in seen_top or name not in thread_by_name:
            return
        seen_top.add(name)
        th = thread_by_name[name]
        has_link, date_cues = _extract_action_cues(th["recent_messages"])
        # Pick the most informative incoming/recent hook quote for drafting.
        incoming_msgs = [b for b in th["recent_messages"] if b.get("direction") == "incoming"]
        hook = (incoming_msgs[-1]["text"] if incoming_msgs else th["last_message"])[:180]
        top_candidates.append({
            "rank": len(top_candidates) + 1,
            "name": name,
            "action_kind": kind,
            "urgency_label": urgency_label,
            "why_now": why_now,
            "days_ago": th["days_ago"],
            "hours_ago": th["hours_ago"],
            "has_link": has_link,
            "date_cues": date_cues,
            "hook_quote": hook,
            "category": th["category"],
            "priority": th["priority"],
            "notes": th["notes"],
            "recent_messages": th["recent_messages"][-4:],
        })

    for item in hot_unfulfilled:
        _add_top(item["name"], "hot_unfulfilled", "刚答应待闭环", item["signal"])
    for item in unreplied_incoming:
        days_int = int(round(item["days_ago"]))
        label = f"已拖 {days_int} 天未回" if days_int >= 1 else "对方刚发消息待回"
        _add_top(item["name"], "unreplied_incoming", label, item["signal"])
    for item in stalled_outgoing:
        days_int = max(2, int(round(item["days_ago"])))
        _add_top(item["name"], "stalled_outgoing", f"已沉默 {days_int} 天卡点", item["signal"])

    top_actions = top_candidates[:3]
    remaining_count = max(0, len(top_candidates) - len(top_actions))

    open_commitments = [
        {
            "task_id": t["task_id"],
            "revision": t["revision"],
            "name": t["name"],
            "title": t["title"],
            "status": t["status"],
            "stage": t["stage"],
            "actor": t["actor"],
            "suggested_actor": t.get("suggested_actor"),
            "due": t.get("due"),
            "progress_status": t.get("progress_status", ""),
            "progress_note": t.get("progress_note", ""),
        }
        for t in crm_data["tasks"]
        if t["status"] in ("open", "candidate") and t["name"] not in blocked
    ][:20]

    return {
        "generated_at": clock.isoformat(timespec="seconds"),
        "window_days": days,
        "counts": {
            "hot_unfulfilled": len(hot_unfulfilled),
            "unreplied_incoming": len(unreplied_incoming),
            "stalled_outgoing": len(stalled_outgoing),
            "open_commitments": len(open_commitments),
            "active_contacts": len(active_threads),
        },
        "top_actions": top_actions,
        "remaining_count": remaining_count,
        "hot_unfulfilled": hot_unfulfilled[:limit],
        "unreplied_incoming": unreplied_incoming[:limit],
        "stalled_outgoing": stalled_outgoing[:limit],
        "open_commitments": open_commitments,
        "recent_active_threads": active_threads[:limit],
    }


def maintenance_due(db: Path | str, data: dict | None = None, *, now: datetime | None = None) -> dict:
    """Compute contacts due for periodic relationship maintenance (Dunbar + decay model)."""
    data = data or {}
    if set(data) - {"limit", "include_soon", "category", "priority"}:
        raise ValueError("maintenance_due 仅支持可选参数 limit、include_soon、category 和 priority。")
    limit = data.get("limit", 8)
    include_soon = data.get("include_soon", True)
    if type(limit) is not int or not 1 <= limit <= 30:
        raise ValueError("limit 须为 1 至 30 的整数。")
    if type(include_soon) is not bool:
        raise ValueError("include_soon 须为布尔值。")
    cat_filter = (data.get("category") or "").strip().casefold()
    prio_filter = (data.get("priority") or "").strip()
    if prio_filter and prio_filter not in crm.PRIORITIES:
        raise ValueError("priority 须为核心、重要或普通。")

    path = Path(db).resolve()
    clock = now.astimezone() if now else datetime.now().astimezone()
    if not path.is_file():
        return {
            "generated_at": clock.isoformat(timespec="seconds"),
            "model": "dunbar_decay_v1",
            "default_cadences": dict(DEFAULT_CADENCE_BY_PRIORITY),
            "summary": {"total_evaluated": 0, "due_today": 0, "due_only": 0, "cooling": 0, "due_soon": 0, "healthy": 0, "exempt": 0, "unknown_time": 0},
            "items": [],
            "cooling": [],
            "due_soon": [],
        }

    directory = read_directory(path)
    blocked = _blocked_names(path, clock)
    prio_weight = {"核心": 1.6, "重要": 1.3, "普通": 1.0, "": 0.9}

    due_items = []
    soon_items = []
    healthy = exempt = evaluated = cooling_count = unknown_time = 0

    for card in directory["crm"]["contacts"]:
        name = card["name"]
        if cat_filter and (card.get("category") or "").strip().casefold() != cat_filter:
            continue
        if prio_filter and (card.get("priority") or "").strip() != prio_filter:
            continue
        if name in blocked:
            exempt += 1
            continue

        cadence, cadence_source = effective_cadence(card)
        if cadence == 0:
            exempt += 1
            continue

        last_dt, time_source = _best_contact_time(card)
        if last_dt is None:
            unknown_time += 1
            continue
        evaluated += 1
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=clock.tzinfo)
        days_since = max(0.0, (clock - last_dt).total_seconds() / 86400.0)
        ratio = round(days_since / cadence, 2)

        if ratio < 0.8:
            healthy += 1
            continue

        if ratio >= 2.0:
            health_state = "cooling"
            cooling_count += 1
        elif ratio >= 1.0:
            health_state = "due"
        else:
            health_state = "due_soon"

        weight = prio_weight.get((card.get("priority") or "").strip(), 0.9)
        score = round(min(ratio, 5.0) * weight, 3)
        bubbles = _recent_bubbles(card, limit=3)
        next_due_date = (last_dt + timedelta(days=cadence)).date().isoformat()

        record = {
            "name": name,
            "priority": card.get("priority") or "普通",
            "category": card.get("category") or "未分类",
            "tags": card.get("tag_list") or [],
            "notes": redact_text(card.get("notes") or "")[:140],
            "cadence_days": cadence,
            "cadence_source": cadence_source,
            "days_since_last": round(days_since, 1),
            "overdue_days": max(0.0, round(days_since - cadence, 1)),
            "overdue_ratio": ratio,
            "health_state": health_state,
            "next_due_date": next_due_date,
            "last_contact_at": last_dt.isoformat(timespec="seconds"),
            "time_source": time_source,
            "time_is_estimated": time_source in ("time_anchor", "last_seen_at"),
            "score": score,
            "recent_topics": [_fmt_bubble(b) for b in bubbles],
        }
        if health_state in ("due", "cooling"):
            due_items.append(record)
        else:
            soon_items.append(record)

    due_items.sort(key=lambda x: (-x["score"], -x["days_since_last"], x["name"]))
    soon_items.sort(key=lambda x: (-x["overdue_ratio"], x["name"]))
    cooling_items = [item for item in due_items if item["health_state"] == "cooling"]

    return {
        "generated_at": clock.isoformat(timespec="seconds"),
        "model": "dunbar_decay_v1",
        "default_cadences": dict(DEFAULT_CADENCE_BY_PRIORITY),
        "summary": {
            "total_evaluated": evaluated,
            "due_today": len(due_items),
            "due_only": len(due_items) - cooling_count,
            "cooling": cooling_count,
            "due_soon": len(soon_items),
            "healthy": healthy,
            "exempt": exempt,
            "unknown_time": unknown_time,
        },
        "items": due_items[:limit],
        "cooling": cooling_items[:limit],
        "due_soon": soon_items[: min(5, limit)] if include_soon else [],
    }
