"""Read-only operating review. Only aggregate facts leave the analytics layer by default."""
from collections import Counter, defaultdict
from datetime import timedelta
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

from . import insights, opportunities, store

DIRECTIONS = ("incoming", "outgoing")
BASIS = ("inclusive", "confirmed")
KINDS = ("warming", "cooling", "returning", "outbound", "inbound")
PERIODS = {"day":"日", "week":"周", "month":"月"}


def windows(end, period, count=6):
    """Compare equal elapsed portions, always using the original day of month."""
    if period not in PERIODS:
        raise ValueError("请选择日报、周报或月报。")
    start = insights.periods(end, period)[0]
    span = end - start
    result = []
    for _ in range(count):
        result.append((start.isoformat(), min(start+span, end).isoformat()))
        end = start-timedelta(days=1)
        start = insights.periods(end, period)[0]
    return result


def _eligible(card):
    return not (card.get("identity_warning") or card.get("alias_candidates"))


def _day(row, basis):
    return row.get("message_date") or (row.get("estimated_date") if basis=="inclusive" else None)


def _stats(rows, basis):
    days = {_day(e,basis) for e in rows}
    incoming = sum(e["direction"]=="incoming" for e in rows)
    return dict(messages=len(rows), days=len(days), incoming=incoming, outgoing=len(rows)-incoming,
                mutual=0<incoming<len(rows), estimated=sum(not e.get("message_date") for e in rows))


def activity(cards, periods, basis):
    if basis not in BASIS:
        raise ValueError("日期口径仅支持 inclusive 或 confirmed。")
    buckets = [defaultdict(list) for _ in periods]
    first = Counter()
    missing = Counter()
    contacts = {}
    for card in cards:
        if not _eligible(card):
            continue
        name = card["name"]
        contacts[name] = card
        private = [e for e in card["timeline"] if not e.get("group_name")]
        if not private:
            continue
        observed = min(e["capture_date"] for e in private)
        for i,(start,end) in enumerate(periods):
            if start<=observed<=end:
                first[i] += 1
        for e in private:
            if e.get("direction") not in DIRECTIONS:
                continue
            stamp = _day(e,basis)
            for i,(start,end) in enumerate(periods):
                if stamp and start<=stamp<=end:
                    buckets[i][name].append(e)
                    break
                if not stamp and start<=e["capture_date"]<=end:
                    missing[i] += 1
                    break
    trend = []
    for i,((start,end),people) in enumerate(zip(periods,buckets)):
        stats = [_stats(rows,basis) for rows in people.values()]
        trend.append(dict(start=start,end=end,active=len(people),first_observed=first[i],
                          mutual=sum(s["mutual"] for s in stats),
                          incoming_people=sum(s["incoming"]>0 for s in stats),
                          outgoing_people=sum(s["outgoing"]>0 for s in stats),
                          confirmed_people=sum(s["messages"]>s["estimated"] for s in stats),
                          excluded=missing[i],**{k:sum(s[k] for s in stats)
                          for k in ("messages","incoming","outgoing","estimated")}))
    for i in range(len(buckets)-1):
        active, before = set(buckets[i]), set(buckets[i+1])
        trend[i].update(retained=len(active & before), only_current=len(active-before),
                        only_previous=len(before-active))
    changes = []
    current, previous = buckets[:2]
    for name in sorted(current.keys() | previous.keys()):
        card=contacts[name]
        if not opportunities.eligible(card):
            continue
        now, old = current.get(name,[]), previous.get(name,[])
        c, p = _stats(now,basis), _stats(old,basis)
        if not now:
            # No observed messages alone cannot establish a decline.
            continue
        # Keep large one-sided bursts visible, but do not call them warming.
        if c["messages"] >= 10 and max(c["incoming"],c["outgoing"]) >= 0.8*c["messages"]:
            kind = "outbound" if c["outgoing"]>c["incoming"] else "inbound"
        elif not old:
            earlier = next((bucket[name] for bucket in buckets[2:] if name in bucket),None)
            if not c["mutual"] or not earlier or not previous:
                continue
            kind = "returning"
        elif c["mutual"] and c["days"]>p["days"] and c["messages"]-p["messages"]>=2:
            kind = "warming"
        elif p["mutual"] and p["days"]>c["days"] and p["messages"]-c["messages"]>=2:
            kind = "cooling"
        elif periods[0][0]==periods[0][1] and c["mutual"]!=p["mutual"] and abs(c["messages"]-p["messages"])>=3:
            if (c["messages"]>p["messages"]) != c["mutual"]:
                continue
            kind = "warming" if c["mutual"] else "cooling"
        else:
            continue
        latest = max(now,key=lambda e:(_day(e,basis),e.get("message_at") or e.get("captured_at","")))
        changes.append(dict(name=name,kind=kind,current=c,previous=p,
                            estimated=bool(c["estimated"] or p["estimated"] or
                                           (kind=="returning" and _stats(earlier,basis)["estimated"])),
                            evidence_id=latest.get("evidence_id")))
    changes.sort(key=lambda x:(-abs(x["current"]["messages"]-x["previous"]["messages"]),x["name"]))
    # Keep the comparison point even when it has no evidence, but no empty leading history.
    while len(trend)>2 and not (trend[-1]["active"] or trend[-1]["first_observed"]):
        trend.pop()
    return trend, changes


def conversion(opps, start, end):
    """First recorded cohort, classified by reviewed stage at the cutoff."""
    counts=Counter()
    weak=0
    for item in opps:
        if not start<=item["first_observed"]<=end:
            continue
        if item["weak_signal"]:
            weak += 1
            continue
        stage=item["stage"]
        if stage not in ("已成交","已关闭") and item["suspended"]:
            stage="已暂停"
        counts[stage]+=1
    total=sum(counts.values())
    won=counts["已成交"]
    return dict(qualified=total,weak=weak,stages=dict(counts),won=won,
                win_percent=round(100*won/total,1) if total else None,
                progressing=sum(counts[k] for k in ("沟通中","已报价","试用中")))


def _advice(now, shifts, business):
    choices=[]
    if shifts.get("outbound"):
        choices.append("先查看我方发出较多的会话，检查对方是否已经回应，再决定是否跟进。")
    if shifts.get("inbound"):
        choices.append("检查对方发来较多消息的会话，看是否还有未答复的具体问题。")
    if shifts.get("cooling"):
        choices.append("先核对互动减少的联系人的最近原话和待办，避免重复催问。")
    if business["progressing"]:
        choices.append("优先回看沟通、报价或试用中的商机，逐项确认下一步和负责人。")
    if shifts.get("warming") or shifts.get("returning"):
        choices.append("从近期双向交流增加的联系人中选一位，围绕上次话题继续沟通。")
    if business["stages"].get("待核实") or business["weak"]:
        choices.append("先核实对方是否有明确需求，再决定是否推进合作。")
    if now["estimated"] or now["excluded"]:
        choices.append("优先核对影响重要跟进的消息日期。")
    if now["mutual"]:
        choices.append("回顾双向交流中的问题，检查是否有未兑现的承诺。")
    if now["messages"] and now["outgoing"] and not now["incoming"]:
        choices.append("检查已发消息是否有后续回复，先避免重复联系。")
    return choices


def narrative(trend, shifts, business, completed):
    now,prev=trend[:2]
    facts=[]
    if now["messages"]:
        text=f'有 {now["active"]} 位联系人参与私聊，共 {now["messages"]} 条消息'
        if now["mutual"]:
            text+=f'，其中 {now["mutual"]} 位有双向交流'
        if now["estimated"]:
            text+=f'。{now["estimated"]} 条消息的日期来自估算'
        facts.append(text+"。")
    elif now["excluded"]:
        facts.append("本期有采集记录，但没有符合当前日期口径的互动。")
    if now["first_observed"] and not facts:
        facts.append(f'本期首次采集到 {now["first_observed"]} 位联系人，不能据此判断认识时间。')
    if now["active"] and prev["active"]:
        diff=now["active"]-prev["active"]
        facts.append("与上期同期相比，活跃人数"+(f'{"增加" if diff>0 else "减少"} {abs(diff)} 人。' if diff else "持平。"))
    if now["active"] and prev["active"] and now.get("retained"):
        facts.append(f'连续两期有互动的联系人为 {now["retained"]} 人。')
    if shifts:
        facts.append("、".join(f"{label} {shifts[key]} 人" for key,label in
                     (("warming","互动升温"),("cooling","互动降温"),("returning","恢复互动"),("outbound","我方发出较多"),("inbound","对方发来较多")) if shifts.get(key))+"。")
    if business["qualified"]:
        facts.append(f'本期首次记录的 {business["qualified"]} 项商机中，已成交 {business["won"]} 项。')
    elif business["weak"]:
        facts.append(f'本期仅发现 {business["weak"]} 组弱线索，未计入商机转化。')
    if now["excluded"]:
        facts.append(f'本期采集的另有 {now["excluded"]} 条消息因日期依据不足未计入。')
    if completed:
        facts.append(f'本期完成 {completed} 项待办。')
    choices=_advice(now,shifts,business)
    return dict(facts=facts,actions=choices[:2])


def build(cards, opps, events, period, day, basis="inclusive"):
    periods=windows(day,period)
    trend,changes=activity(cards,periods,basis)
    shifts=dict(Counter(r["kind"] for r in changes))
    result=insights.report(cards,opps,events,period,day)
    commerce=[conversion(opps,*span) for span in periods[:2]]
    result.update(basis=basis,trend=list(reversed(trend)),activity=trend[0],comparison=trend[1],
                  relationships=shifts,conversion=commerce[0],prior_conversion=commerce[1],
                  narrative=narrative(trend,shifts,commerce[0],result["current"]["completed"]))
    return result


def attach(db, result):
    """An unopened report store is normal. Never create it on a dashboard read."""
    key = (result["period"], result["activity"]["end"], result["basis"])
    raw = json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    result["snapshot"] = hashlib.sha256(raw.encode()).hexdigest()
    result["saved_report"] = None
    with closing(sqlite3.connect(Path(db).resolve().as_uri()+"?mode=ro", uri=True)) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='business_reports'").fetchone():
            row = conn.execute("""SELECT summary, actions, saved_at FROM business_reports
                WHERE period=? AND day=? AND basis=? AND snapshot=?""", (*key, result["snapshot"])).fetchone()
            if row:
                result["saved_report"] = dict(summary=row[0], actions=json.loads(row[1]),
                                              saved_at=row[2], source="workbuddy_ai")
    return result


def save(db, data):
    """Only the WorkBuddy write adapter calls this after explicit report generation."""
    from . import secretary
    from .local_model import check_text
    if set(data) != {"period","day","basis","snapshot","summary","actions"}:
        raise ValueError("请提供报告周期、截止日期、日期口径、统计快照、摘要与建议。")
    actions = data["actions"]
    if not isinstance(actions,list) or len(actions)>2:
        raise ValueError("经营报告最多两项建议。")
    summary = check_text(data["summary"])
    actions = [check_text(x) for x in actions]
    query = {k:data[k] for k in ("period","day","basis")}
    with store.connect(db) as conn:
        conn.execute("BEGIN IMMEDIATE")
        report = secretary.query(db, dict(view="report", **query))
        if not report["narrative"]["facts"] or report["snapshot"] != data["snapshot"] or data["day"] != report["activity"]["end"]:
            raise ValueError("统计为空或已变化，请重新查询后生成报告。")
        previous = report["saved_report"]
        if previous and (previous["summary"], previous["actions"]) == (summary, actions):
            return previous
        conn.execute("""CREATE TABLE IF NOT EXISTS business_reports(
            period TEXT NOT NULL, day TEXT NOT NULL, basis TEXT NOT NULL, snapshot TEXT NOT NULL,
            summary TEXT NOT NULL, actions TEXT NOT NULL, saved_at TEXT NOT NULL,
            PRIMARY KEY(period, day, basis))""")
        from .ai_review import record, report_input
        record(conn,"report_"+report["period"],report_input(report),[summary,actions])
        stamp = store.now_iso()
        conn.execute("""INSERT INTO business_reports(period,day,basis,snapshot,summary,actions,saved_at)
            VALUES(?,?,?,?,?,?,?) ON CONFLICT(period,day,basis) DO UPDATE SET
            snapshot=excluded.snapshot, summary=excluded.summary, actions=excluded.actions, saved_at=excluded.saved_at""",
            (data["period"],data["day"],data["basis"],data["snapshot"],summary,json.dumps(actions,ensure_ascii=False),stamp))
    return dict(summary=summary, actions=actions, saved_at=stamp, source="workbuddy_ai")
