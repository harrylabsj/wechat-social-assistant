"""Content-bound WorkBuddy analyses. No model, credentials, or remote calls here."""
from collections import defaultdict
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3

from . import governance, opportunities, store, profile_delta as delta
from .local_model import check_text
from .profile_advisor import person_ref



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
                                        "relationships","conversion","prior_conversion","narrative","trial_funnel") if key in result}


def report_plan(result):
    saved=result["saved_report"]
    status="reuse" if saved else "generate" if result["narrative"]["facts"] else "empty"
    return dict(view="ai_plan",status=status,period=result["period"],basis=result["basis"],
                day=result["activity"]["end"],snapshot=result["snapshot"],saved_report=saved,
                facts=report_input(result) if status=="generate" else None)


def _stored(conn):
    result = {}
    for table in ("ai_insights","ai_card_insights"):
        if conn.execute("select 1 from sqlite_master where name=?",(table,)).fetchone():
            result.update({r[0]:r[1:] for r in conn.execute(
                f"select ref,snapshot,portrait,suggestion,saved_at from {table}")})
    return result


def display(item,stored,versions,card,fc,stages):
    row = stored.get(item["ref"])
    if not row or card.get("identity_warning") or card.get("alias_candidates"):
        return None
    version = versions.get(item["ref"])
    pending = row[0]!=item["snapshot"]
    progress_changed = False
    if version:
        state = delta.checkpoint(card,fc,delta.safe_events(card),stages)
        if version["snapshot"]!=row[0] or not delta.compatible({"state":state},version):
            return None
        pending = version["state"]!=state
        progress_changed = (version["state"].get("state") != state["state"] or
                            version["state"]["fields"].get("commitments") != state["fields"].get("commitments"))
    elif pending:
        return None
    review = None
    progress_source = None
    if version and not pending:
        options = delta.review_options(card)
        selected = version.get("progress")
        if selected and selected in options.values():
            review, progress_source = selected, "workbuddy_ai"
        elif not selected and len(options) == 1 and len(card.get("tasks", [])) == 1:
            # Legacy writers omit review_id. Link only an unambiguous, grounded
            # task reply from the exact saved checkpoint, never infer a model vote.
            task = card["tasks"][0]
            if (task.get("resolution_ref") or task.get("agreement")
                    or (task.get("commitment_kind") == "their_promise"
                        and task.get("direction") == "incoming"
                        and task.get("status_label") == "等待试用反馈")):
                review, progress_source = next(iter(options.values())), "commitment"
    blocked = "仅内部整理" in item["facts"]
    return dict(portrait=row[1],suggestion="" if progress_changed or (blocked and pending) else row[2],
                saved_at=row[3],source="workbuddy_ai",pending_update=pending,
                kind="人物画像",advice_kind="合作关系推进建议",
                progress=review["label"] if review else None,progress_source=progress_source,
                evidence_id=review["evidence_id"] if review else None)


def attach(db,cards,opps,clock,insights):
    with reader(db) as conn:
        stored = _stored(conn)
        versions = delta.versions(conn)
    if not stored:
        return
    progress = defaultdict(list)
    for o in opps:
        if not o.get("requires_review"):
            progress[o["name"]].append((o["kind"],o["stage"],o["suspended"]))
    for card in cards:
        name = card["name"]
        if name in insights and person_ref(name) in stored:
            saved = display(full_context(card),stored,versions,card,card.get("friend_card") or {},
                            sorted(progress[name]))
            if saved:
                insights[name].update(saved)


def initialize(db):
    """Adopt matching V3.13 full profiles without marking later evidence as seen."""
    with store.connect(db) as writer:
        writer.execute("begin immediate")
        delta.install(writer)
        stored = _stored(writer)
        versions = delta.versions(writer)
        adopted = 0
        for item in delta.collect(db,datetime.now().astimezone()):
            ref=item["ref"]
            row=stored.get(ref)
            if row and ref not in versions and row[0]==item["snapshot"]:
                delta.remember(writer,item,"baseline-"+row[0],*row[1:])
                adopted+=1
    return dict(initialized=adopted)


def save(db,data):
    if data=={"initialize":True}:
        return initialize(db)
    if set(data)=={"items"}:
        return save_batch(db,data["items"])
    return save_batch(db,[data])


# A full refresh also covers short exchanges and standalone friend cards.
# full_context returns structured facts only. Incremental plans can also include
# redacted excerpts (profile_delta.excerpt and task_excerpt, see docs/architecture.md).
def full_context(card=None, fc=None):
    import re
    from . import task_extract
    fc = (card.get("friend_card") or {}) if card else fc
    events = card["timeline"] if card else []
    direct = [e for e in events if not e.get("group_name") and e["kind"]=="text"
              and e.get("extractable", True) and not task_extract.INJECTION.search(e["summary"])]
    incoming = [e for e in direct if e["direction"]=="incoming"]
    facts = {"来信":len(incoming), "我发":sum(e["direction"]=="outgoing" for e in direct)}
    if any(e.get("group_name") for e in events):
        facts["有群聊记录"] = True
    if fc:
        facts["资料卡"] = "已关联" if card else "仅资料卡"
        if fc.get("common_groups_count"):
            facts["共同群数"] = int(fc["common_groups_count"])
        year = (fc.get("added_date") or "")[:4]
        if year.isdigit():
            facts["添加年"] = int(year)
    labels = dict(opportunities.DOMAINS)
    labels.update({"活动邀请":"邀请|沙龙|晚宴|诚邀", "交流会面":"见面|喝咖啡|见一面|聚聚|碰面|约个时间",
        "入群报名":"报名|拉群|进群|建群", "节日问候":"节快乐|新春|新年|祝福|中秋|国庆|元旦",
        "产品体验":"体验|试用|演示|产品介绍", "转介绍":"介绍给|转给|转过去|引荐|同事看看",
        "保险服务":"续保|保险|车险", "报价":"报价|价格|多少钱|收费", "日程":"开会|会议|上班|档期",
        "内容创作":"公众号|写作|文章|排版", "工具使用":"工作流|skill|workbuddy|插件|编程",
        "资源对接":"对接|联系方式|联系上", "学习交流":"学习|考试|上课|讲座|教学",
        "业务讨论":"合作|方案|项目|进展|业务", "问候":"你好|您好|幸会|早安|晚安|一路平安",
        "好友验证":"通过了你的朋友验证|现在我们可以开始聊天"})
    for side,key in (("incoming","来信提及"),("outgoing","我方提及")):
        text = "\n".join(e["summary"] for e in direct if e["direction"]==side)
        topics = [label for label,pattern in labels.items() if re.search(pattern,text,re.I)]
        if topics:
            facts[key] = topics
    if card:
        tasks = [t for t in card["tasks"] if not t.get("group_name")]
        if any(t["status"]=="scheduled" for t in tasks):
            facts["约定"] = "时间地点已确认，勿重复确认"
        elif any(t["status"]=="open" for t in tasks):
            facts["有未结待办"] = True
        if not opportunities.eligible(card) or any(opportunities.STOP.search(e["summary"]) for e in incoming):
            facts["仅内部整理"] = True
        if card.get("identity_warning") or card.get("alias_candidates"):
            facts = {"身份不明":True,"仅内部整理":True}
    ref = person_ref(card["name"]) if card else "fc_"+governance.digest(fc["card_id"])[:24]
    evidence = [(e["capture_id"],e["evidence_id"],e["summary"],e["direction"]) for e in direct]
    identity = [card.get(k) for k in ("company","industry","role","category","wechat_id","region","tag_list")] if card else []
    snapshot = governance.digest(["full-profile-v1",ref,identity,fc.get("card_id"),facts,evidence])
    anchor = (incoming or direct or events)[-1] if events else None
    return dict(ref=ref,snapshot=snapshot,facts=facts,capture_id=anchor["capture_id"] if anchor else None,
                card_id=fc.get("card_id"),evidence_id=anchor["evidence_id"] if incoming else None)


def attach_standalone(db,crm,clock):
    with reader(db) as conn:
        stored = _stored(conn)
        versions = delta.versions(conn)
    linked = {c["friend_card"]["card_id"] for c in crm["contacts"] if c.get("friend_card")}
    for fc in crm["friend_cards"]:
        if fc["card_id"] not in linked:
            saved = display(full_context(fc=fc),stored,versions,{},fc,[])
            if saved:
                fc["insight"] = saved


def save_batch(db,items):
    if not isinstance(items,list) or not 1 <= len(items) <= 100:
        raise ValueError("一次请提供 1 至 100 条画像。")
    with store.connect(db) as writer:
        writer.execute("begin immediate")
        delta.install(writer)
        current = delta.collect(db,datetime.now().astimezone())
        versions = delta.versions(writer)
        stored = _stored(writer)
        reused = 0
        index = {r["ref"]:r for r in current}
        if len(index)!=len(current):
            raise ValueError("联系人引用存在歧义。")
        seen = set()
        stamp = store.now_iso()
        for row in items:
            if not isinstance(row,dict) or set(row)-{"review_id"}!={"ref","snapshot","portrait","suggestion"} or not all(
                    isinstance(v,str) for v in row.values()):
                raise ValueError("画像格式错误。")
            ref = row["ref"]
            item = index.get(ref)
            if ref in seen or not item:
                raise ValueError("联系人重复或证据已变化，请重新读取。")
            seen.add(ref)
            progress = None
            if "review_id" in row:
                progress = delta.review_options(item["card"]).get(row["review_id"])
                if not progress:
                    raise ValueError("待办依据已变化，请重新读取。")
            portrait,suggestion = check_text(row["portrait"]),check_text(row["suggestion"])
            version=versions.get(ref) if ref in stored else None
            request=row["snapshot"]
            if version and progress==version.get("progress") and request==version["request"] and version["state"]==item["state"] and stored[ref][1:3]==(portrait,suggestion):
                reused+=1
                continue
            if request!=delta.token(item,version):
                raise ValueError("证据或画像版本已变化，请重新分析。")
            if "仅内部整理" in item["facts"]:
                import re
                if re.search(r"(?<!不)主动联系|主动询问|给对方发|邀约对方|发消息给|约对方", suggestion):
                    raise ValueError("当前仅允许内部整理，不应建议主动联络。")
            if item["capture_id"] is not None:
                writer.execute("""create table if not exists ai_insights(
                    ref text primary key, snapshot text not null, capture_id integer not null references captures(id)
                    on delete cascade, portrait text not null, suggestion text not null, saved_at text not null)""")
                writer.execute("""insert or replace into ai_insights(ref,snapshot,capture_id,portrait,suggestion,saved_at)
                    values(?,?,?,?,?,?)""",(ref,item["snapshot"],item["capture_id"],portrait,suggestion,stamp))
            elif item["card_id"]:
                writer.execute("""create table if not exists ai_card_insights(
                    ref text primary key, snapshot text not null, card_id text not null references contact_friend_cards(card_id)
                    on delete cascade, portrait text not null, suggestion text not null, saved_at text not null)""")
                writer.execute("insert or replace into ai_card_insights values(?,?,?,?,?,?)",
                               (ref,item["snapshot"],item["card_id"],portrait,suggestion,stamp))
            else:
                raise ValueError("没有可关联的证据。")
            delta.remember(writer,item,request,portrait,suggestion,stamp,progress)
            record(writer,"profile",item["facts"],[portrait,suggestion])
    if reused==len(seen):
        stamp=max(stored[ref][3] for ref in seen)
    return dict(source="workbuddy_ai",saved=len(seen)-reused,reused=bool(reused),saved_at=stamp)
