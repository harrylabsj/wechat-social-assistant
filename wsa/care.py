"""Read-only relationship maintenance. Decisions are derived from local evidence and feedback."""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from statistics import median
import re

from . import identity, task_extract
from .timefmt import parse_datetime

LABELS = {"cooling": "间隔偏长", "due": "今日可维护", "due_soon": "即将到期",
          "tracked": "已有安排", "healthy": "周期内", "review": "先核实", "exempt": "暂停维护", "unknown_time": "时间待核实"}
TOPICS = (
    ("经营报表", r"经营报表|经营分析|门店报表|销售报表"),
    ("门店运营", r"门店运营|门店管理|连锁零售"),
    ("产品试用", r"产品试用|试用体验|试用反馈"),
    ("AI 工具", r"人工智能|大模型|智能助手|(?<![A-Za-z])AI(?![A-Za-z])"),
    ("产品演示", r"产品演示|演示环境|演示方案"),
    ("招聘", r"招聘|招人|面试"),
    ("行业交流", r"交流会|行业交流|沙龙|分享会"),
    ("阅读", r"读书|阅读|书单"),
    ("运动", r"健身|跑步|骑行|羽毛球|爬山"),
)
_REFUSAL = re.compile(r"不需要|不考虑|别联系|不要联系|别再|不用了|不方便|暂不|取消|先暂停|不感兴趣|不用联系")
_SENSITIVE = re.compile(r"诊断|病情|住院|手术|丧事|去世|借款|还款|欠款|验证码|密码|身份证|银行卡")
_WEIGHT = {"核心": 1.6, "重要": 1.3, "普通": 1.0}


def _date(raw):
    try:
        return parse_datetime(raw) if raw else None
    except (ValueError, TypeError, AttributeError, OverflowError):
        return None


def preferences(conn, clock):
    """Fold aliases into the visible identity. Do not modify prior feedback."""
    prefs = defaultdict(dict)
    if not conn.execute("select 1 from sqlite_master where name='contact_feedback'").fetchone():
        return prefs
    links = identity.links(conn)
    for name, action, until, created, note in conn.execute(
        "select person_name,action,until_at,created_at,note from contact_feedback where action not in ('confirm_message_time','clear_message_time') order by julianday(created_at),id"
    ):
        p = prefs[links.get(name, name)]
        stamp = _date(created)
        if action == "do_not_contact":
            p["stop"] = True
        elif action == "snooze":
            end = _date(until)
            if not end:
                p["stop"] = True
            elif end > clock:
                p["until"] = max(p.get("until", end), end)
        elif stamp and stamp <= clock:
            if action == "contacted":
                when = _date(note)
                if when and when <= clock:
                    p["contacted"] = when
                    p["checked_at"] = stamp
            elif action == "clear_contacted":
                p.pop("contacted", None)
                p.pop("checked_at", None)
            elif action in ("mark_done", "already_close"):
                p["handled"] = stamp
            elif action in ("wrong_person", "not_relevant"):
                p[action] = stamp
            elif action == "too_pushy":
                p["gentler"] = min(2, p.get("gentler", 0) + 1)
                p["tone_at"] = stamp
            elif action == "good_draft":
                p["gentler"] = 0
                p["tone_at"] = stamp
    return prefs


def _draft(events, gentle):
    """Only a fixed topic vocabulary may enter a draft. Never copy raw messages."""
    for e in reversed(events[-12:]):
        if e["direction"] != "incoming":
            continue
        text = e.get("summary", "")
        if task_extract.INJECTION.search(text) or _REFUSAL.search(text) or _SENSITIVE.search(text):
            break
        topic = next((topic for topic, pattern in TOPICS if re.search(pattern, text)), None)
        if topic:
            if gentle:
                draft = f"想起之前聊过的{topic}，最近还顺利吗？有空再聊就好。"
            elif topic in ("运动", "阅读"):
                draft = f"上次聊到{topic}，最近有没有什么新发现？有空一起交流一下。"
            else:
                draft = f"上次聊到{topic}，最近有什么新进展吗？如果有想一起讨论的地方，随时跟我说。"
            return topic, e["evidence_id"], draft
    return None, None, ""


def describe(card, timeline, pref, clock):
    from .maintenance import effective_cadence
    base, source = effective_cadence(card)
    priority = card.get("priority") or "普通"
    rec = dict(name=card["name"], priority=priority, category=card.get("category") or "未分类",
               cadence_days=base, cadence_source=source, base_cadence_days=base,
               score=0.0, draft="", topic=None, evidence_id=None, next_due_date=None,
               last_contact_at=None, days_since_last=None, time_source="unknown", time_is_estimated=False,
               usual_gap_days=None, tone="gentle" if pref.get("gentler") else "standard",
               feedback_effects=[], action="review", due_state=None)

    def finish(state, reason):
        return dict(rec, health_state=state, label=LABELS[state], reason=reason)

    if pref.get("stop") or pref.get("until") or base == 0:
        if pref.get("stop"):
            return finish("exempt", "已设置不联系")
        if pref.get("until"):
            return finish("exempt", "暂缓至 " + pref["until"].isoformat(timespec="minutes"))
        return finish("exempt", "已设置免维护")
    if card.get("identity_warning") or card.get("alias_candidates"):
        return finish("review", "请先核实联系人身份或别名")
    events = [e for e in timeline if not e.get("group_name") and e.get("kind")=="text"
              and e.get("extractable",True) and e.get("direction") in ("incoming","outgoing")]
    if not events and not pref.get("contacted"):
        return finish("unknown_time", "没有方向明确的私聊文字")
    # Capture time alone cannot establish when a conversation occurred.
    times = [_date(e.get("message_at") or e.get("message_date")) for e in events]
    confirmed = [dt for dt in times if dt]
    last = _date(card.get("last_interaction_at"))
    if confirmed and (not last or max(confirmed) >= last):
        last, basis = max(confirmed), "message_at"
    else:
        basis = "interaction_at"
    latest = events[-1] if events else {}
    verified = pref.get("contacted")
    if verified and (not last or verified.date() >= last.date()):
        last, basis = verified, "confirmed_contact"
        rec["feedback_effects"].append("依据用户确认的联系日期")
    # Never silently treat a screenshot timestamp or a clock without a day as a message date.
    latest_capture = _date(latest.get("captured_at"))
    def estimated(e):
        if e.get("message_date") or e.get("message_at"):
            return None
        if e.get("time_basis") in ("dated","inferred_year","relative"):
            return _date(e.get("time_anchor"))
        return _date(e.get("estimated_date"))
    dated = [estimated(e) for e in events]
    estimate = max((dt for dt in dated if dt and dt <= clock),default=None)
    checked = pref.get("checked_at")
    if estimate and (not last or estimate.date() > last.date()) and not (checked and latest_capture and checked >= latest_capture):
        last, basis = estimate, "time_anchor"
        rec["time_is_estimated"] = True
    if not last or last > clock:
        if pref.get("handled") and (clock.date()-pref["handled"].date()).days < base:
            return finish("exempt","本轮已处理，等待下个周期")
        if pref.get("not_relevant"):
            return finish("exempt","已反馈不相关，等待新的有效私聊")
        return finish("unknown_time", "没有可靠的私聊日期，请先核实最近互动")
    rec.update(last_contact_at=last.isoformat(timespec="seconds"), time_source=basis,
               days_since_last=(clock.date()-last.date()).days)
    dates = sorted({dt.date() for dt in confirmed if dt <= clock})[-9:]
    if len(dates) >= 4:
        rec["usual_gap_days"] = median((b-a).days for a,b in zip(dates,dates[1:]))
    cadence = base
    steps = pref.get("gentler",0)
    if steps:
        rec["feedback_effects"].append("使用更轻的问候语气")
        if source != "custom":
            cadence = min(365, (base * (4+steps)+3)//4)
            rec["feedback_effects"].append(f"默认周期由 {base} 天延长至 {cadence} 天")
    elif pref.get("tone_at"):
        rec["feedback_effects"].append("沿用认可的标准语气")
    rec["cadence_days"] = cadence
    anchor = last
    if pref.get("handled") and pref["handled"] > last:
        anchor = pref["handled"]
        rec["feedback_effects"].append("本轮已处理，按反馈日期重新计算提醒")
    if pref.get("wrong_person") and pref["wrong_person"] >= last:
        return finish("review","曾反馈联系人有误，请核对归属")
    if pref.get("not_relevant") and pref["not_relevant"] >= last:
        return finish("exempt","已反馈不相关，等待新的有效私聊")
    elapsed = (clock.date()-anchor.date()).days
    ratio = elapsed / cadence
    rec.update(next_due_date=(anchor.date()+timedelta(days=cadence)).isoformat(),
               overdue_days=max(0,elapsed-cadence), overdue_ratio=round(ratio,2))
    usual = rec["usual_gap_days"]
    slower = bool(usual and elapsed >= 2*usual and ratio >= 1)
    state = ("cooling" if ratio >= 2 or slower else "due" if ratio >= 1 else
             "due_soon" if ratio >= 0.8 else "healthy")
    reason = f"距上次联系 {rec['days_since_last']} 天，维护周期 {cadence} 天"
    if slower:
        reason += f"，以往典型间隔 {usual:g} 天"
    rec.update(due_state=state,score=round(_WEIGHT.get(priority,1)*min(ratio,5)+(0.5 if slower else 0),3))
    tracked = next((t for t in card.get("tasks",[]) if t["status"] in ("promised","waiting","scheduled")
                    and not t.get("group_name")),None)
    if tracked and not any(t.get("status")=="candidate" for t in card.get("tasks",[])):
        rec.update(action="track_task", evidence_id=tracked.get("primary_message"))
        return dict(finish("tracked",tracked.get("next_step") or "已有明确安排，暂不重复提醒"),
                    label=tracked.get("status_label") or "已约定")
    if rec["time_is_estimated"]:
        origin=next(e for e in reversed(events) if estimated(e)==estimate)
        rec["evidence_id"]=origin["evidence_id"]
        source="聊天分段标记"
        if origin.get("date_source") in ("screenshot","screenshot_clock","segment_clock","first_seen"):
            source="截图时间"
            rec["time_source"]=origin["date_source"]
        rec["action"] = "verify_date"
        return finish("review", f"按{source}估算间隔约 {rec['days_since_last']} 天，请先核实最近联系日期")
    if state in ("healthy","due_soon"):
        return finish(state, reason)
    if not events:
        return finish("review", "缺少可用私聊原文，请核对背景")
    if not times[-1] and latest_capture and latest_capture.date() > last.date() and not (checked and checked >= latest_capture):
        rec["time_is_estimated"] = True
        return finish("review","有较新采集记录但消息日期不明确，请先核实")
    tasks = [t for t in card.get("tasks",[]) if not t.get("group_name") and not t.get("historical_review")
             and t["status"] in ("candidate","open")]
    if any(t.get("lifecycle_hint") or t.get("review_warning") for t in tasks):
        return finish("review","有履约线索待核实，暂不建议主动联络")
    if tasks:
        return finish("review","已有待办或请求，请先核对事项，避免重复提醒")
    if latest["direction"] == "outgoing":
        return finish("review","最后一条可见消息由我发出，请先确认是否已经回复")
    if _REFUSAL.search(latest["summary"]) or _SENSITIVE.search(latest["summary"]) or task_extract.INJECTION.search(latest["summary"]):
        return finish("review","当前话题不宜自动拟稿，请人工核实")
    topic, ref, draft = _draft(events, bool(steps))
    rec.update(topic=topic, evidence_id=ref, draft=draft, action="draft" if draft else "check_context")
    return finish(state, reason)


def ordered(records):
    return sorted(records, key=lambda r: (-r["score"],r.get("next_due_date") or "9999",r["name"]))


def public(record):
    """Directory rows omit private context, drafts and feedback details."""
    return {k: record[k] for k in ("health_state","label","cadence_days","next_due_date",
                                   "days_since_last","score","action","due_state")}
