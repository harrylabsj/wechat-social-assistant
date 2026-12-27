"""Content-bound WorkBuddy analyses. No model, credentials, or remote calls here."""
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3

from . import governance, opportunities, profile_signals, store
from .local_model import check_text
from .profile_advisor import person_ref

MAX_AGE = timedelta(days=30)


def reader(db):
    return closing(sqlite3.connect(Path(db).resolve().as_uri()+"?mode=ro",uri=True))


def record(conn, kind, input_data, output):
    """Count saved results, not unobservable provider calls or estimated charges."""
    conn.execute("""create table if not exists ai_activity(
        id integer primary key, kind text not null, input_chars integer not null,
        output_chars integer not null, saved_at text not null)""")
    def size(obj):
        return len(json.dumps(obj,ensure_ascii=False,separators=(",",":")))
    conn.execute("insert into ai_activity(kind,input_chars,output_chars,saved_at) values(?,?,?,?)",
                 (kind,size(input_data),size(output),store.now_iso()))


def usage(db):
    with reader(db) as conn:
        rows = []
        if conn.execute("select 1 from sqlite_master where name='ai_activity'").fetchone():
            rows = conn.execute("""select kind,count(*),sum(input_chars),sum(output_chars),max(saved_at)
                                    from ai_activity group by kind order by kind""").fetchall()
    return dict(view="ai_usage",saved=sum(r[1] for r in rows),
                items=[dict(kind=k,saved=n,input_chars=i,output_chars=o,last_saved=at) for k,n,i,o,at in rows],
                units="仅统计本版本新增的保存结果及业务输入输出字符，非模型调用次数、令牌或账单。")


def report_input(result):
    return {key:result[key] for key in ("period","basis","activity","comparison","trend",
                                        "relationships","conversion","prior_conversion","narrative")}


def report_plan(result):
    saved=result["saved_report"]
    status="reuse" if saved else "generate" if result["narrative"]["facts"] else "empty"
    return dict(view="ai_plan",status=status,period=result["period"],basis=result["basis"],
                day=result["activity"]["end"],snapshot=result["snapshot"],saved_report=saved,
                facts=report_input(result) if status=="generate" else None)


def context(card, rows):
    if not opportunities.eligible(card):
        return None
    signals = profile_signals.derive(card)
    insight = profile_signals.insight(card,signals,rows)
    ref = insight.get("evidence_id")
    event = next((e for e in card["timeline"] if ref and e["evidence_id"]==ref and profile_signals._safe(e)),None)
    if not event:
        return None
    # The host receives only fixed vocabulary and counts. Local evidence stays local.
    topics = {k:sorted({x["label"] for x in v if x.get("label") in opportunities.DOMAINS})
              for k,v in signals.items() if k in ("topics","offers","needs","interests")}
    topics = {k:v for k,v in topics.items() if v}
    active = [r for r in rows if r["active"] and not r.get("requires_review")]
    facts = dict(kind=insight["kind"],topics=topics,
                 opportunities=[dict(kind=r["kind"],stage=r["stage"]) for r in active[:4]],
                 advice=insight.get("advice_kind"))
    if not topics and not active:
        return None
    # Exclude unrelated small talk but invalidate on role changes, stops, reviewed
    # stages, tasks, evidence edits and contact reassignment.
    evidence = [(e["capture_id"],e["evidence_id"],e["summary"],e["message_date"],e["estimated_date"])
                for e in card["timeline"] if profile_signals._safe(e) and
                (e["evidence_id"]==ref or opportunities.topics(e["summary"]) or opportunities.STOP.search(e["summary"]))]
    identity = [card.get(k) for k in ("name","company","role","industry","region","wechat_id","source_chats")]
    stages = [(r["id"],r["stage"],r["suspended"],r.get("reviewed_at"),r.get("due")) for r in rows]
    snapshot=governance.digest(["ai313",identity,evidence,stages,facts,insight])
    return dict(ref=person_ref(card["name"]), snapshot=snapshot, facts=facts,
                capture_id=event["capture_id"],evidence_id=ref)


def _stored(conn):
    if not conn.execute("select 1 from sqlite_master where name='ai_insights'").fetchone():
        return {}
    return {r[0]:r[1:] for r in conn.execute("select ref,snapshot,portrait,suggestion,saved_at from ai_insights")}


def match(item, stored, clock):
    row = stored.get(item["ref"]) if item else None
    if not row or row[0]!=item["snapshot"]:
        return None
    age = clock.astimezone()-datetime.fromisoformat(row[3]).astimezone()
    if not timedelta(0)<=age<MAX_AGE:
        return None
    return dict(portrait=row[1],suggestion=row[2],saved_at=row[3],source="workbuddy_ai")


def attach(db, cards, opps, clock, insights):
    with reader(db) as conn:
        stored = _stored(conn)
    if not stored:
        return
    by_name = defaultdict(list)
    for row in opps:
        by_name[row["name"]].append(row)
    for card in cards:
        name = card["name"]
        if name not in insights or person_ref(name) not in stored:
            continue
        item = context(card,by_name[name])
        saved = match(item,stored,clock)
        if saved:
            insights[name].update(saved,evidence_id=item["evidence_id"])


def plan(db,cards,opps,clock,args):
    with reader(db) as conn:
        stored=_stored(conn)
    by_name=defaultdict(list)
    for row in opps:
        by_name[row["name"]].append(row)
    pending=[]
    reused=0
    for card in cards:
        if args.get("name") and card["name"]!=args["name"]:
            continue
        item=context(card,by_name[card["name"]])
        if not item:
            continue
        if match(item,stored,clock):
            reused+=1
        else:
            pending.append({k:item[k] for k in ("ref","snapshot","facts")})
    start=(args.get("page",1)-1)*5
    return dict(view="ai_plan",pending=len(pending),reusable=reused,items=pending[start:start+5],
                more=start+5<len(pending),expires_days=MAX_AGE.days)


def save(db,data):
    from . import secretary
    if set(data)!={"ref","snapshot","portrait","suggestion"}:
        raise ValueError("请提供画像引用、快照、画像和建议。")
    portrait=check_text(data["portrait"])
    suggestion=check_text(data["suggestion"]) if data["suggestion"]!="" else ""
    with store.connect(db) as writer:
        writer.execute("begin immediate")
        clock=datetime.now().astimezone()
        cards,history,_=secretary.snapshot(db,clock)
        hits=[c for c in cards if person_ref(c["name"])==data["ref"]]
        if len(hits)!=1:
            raise ValueError("联系人已变化，请重新读取。")
        item=context(hits[0],opportunities.discover(hits,history))
        if not item or item["snapshot"]!=data["snapshot"]:
            raise ValueError("证据已变化，请重新分析。")
        if not item["facts"]["advice"] and suggestion:
            raise ValueError("当前没有可建议的联系动作。")
        previous=match(item,_stored(writer),clock)
        if previous:
            return dict(previous,reused=True)
        writer.execute("""create table if not exists ai_insights(
            ref text primary key, snapshot text not null, capture_id integer not null references captures(id)
            on delete cascade, portrait text not null, suggestion text not null, saved_at text not null)""")
        stamp=store.now_iso()
        writer.execute("""insert or replace into ai_insights(ref,snapshot,capture_id,portrait,suggestion,saved_at)
                        values(?,?,?,?,?,?)""",(item["ref"],item["snapshot"],item["capture_id"],portrait,suggestion,stamp))
        record(writer,"profile",item["facts"],[portrait,suggestion])
    return dict(source="workbuddy_ai",portrait=portrait,suggestion=suggestion,saved_at=stamp,reused=False)
