"""WorkBuddy social secretary. All queries here are read-only."""
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
import sqlite3

from . import governance, insights, maintenance, opportunities
from .contact_directory import read_directory


def snapshot(db,now=None):
    clock=now or datetime.now().astimezone()
    path=Path(db).resolve()
    directory=read_directory(path,maintenance_at=clock,full=True)
    cards=directory["crm"]["contacts"]
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as conn:
        conn.execute("pragma query_only=on")
        conn.execute("begin")
        history=governance.ledger(conn)
        visible={t["task_id"] for c in cards for t in c["tasks"] if not t.get("group_name")}
        events=[(tid,at) for tid,at in conn.execute("select task_id,created_at from commitment_events where action='complete'")
                if tid in visible]
    return cards,history,events


def query(db,args,*,now=None):
    clock=now or datetime.now().astimezone()
    view=args.get("view","brief")
    allowed={"profiles":{"name","section"},"profile_summary":set(),"availability":set(),"identity":{"state","name"},"group_review":{"name"},"time_check":{"state","name","source","since","until"},"time_audit":{"state","name","source"},"archive_summary":set(),"archive":{"state","name","field"},"summary":set(),"quality":{"kind"},"opportunities":{"stage","name","id","group_by"},"resources":{"query"},
             "matches":set(),"network":{"start","end"},"report":{"period","day"},"draft":{"name","scene","topic"},
             "brief":set(),"history":set()}
    if not isinstance(view,str) or view not in allowed or set(args)-allowed[view]-{"view","page"}:
        raise ValueError("不支持的秘书视图或参数。")
    page=args.get("page",1)
    if type(page) is not int or not 1<=page<=100000 or any(
            not isinstance(v,str) or not v.strip() or len(v)>120 for k,v in args.items() if k!="page"):
        raise ValueError("请核对页码和查询条件。")
    if view=="identity":
        from .identity_review import audit
        return audit(db,args)
    if view in ("archive","archive_summary"):
        from .backfill import archive
        return archive(db,args)
    def output(rows,**more):
        return dict(view=view,page=page,total=len(rows),items=rows[(page-1)*20:page*20],more=len(rows)>page*20,**more)
    cards,history,events=snapshot(db,clock)
    if view in ("profiles","profile_summary","availability"):
        from . import profile_signals
        items = profile_signals.inventory(cards)
        kinds = ("offers","needs","interests","relationship","topics","changes")
        if args.get("name"):
            items = [item for item in items if item["name"] == args["name"]]
        counts = {key:sum(bool(item["signals"].get(key)) for item in items) for key in kinds}
        if view == "profile_summary":
            return dict(view=view,contacts=len(cards),with_signals=len(items),counts=counts)
        if view == "availability":
            opps = opportunities.discover(cards,history)
            pool = opportunities.resources(cards)
            from .backfill import archive
            archive_counts = archive(db,dict(view="archive_summary"))
            return dict(view=view,profiles=len(items),resources=len(pool),opportunities=len(opps),
                        review=archive_counts["review"], conflicts=archive_counts["conflict"],
                        active=sum(o["active"] for o in opps),matches=len(opportunities.pairings(opps,pool)),
                        network=len(insights.graph(cards)["edges"]))
        section = args.get("section")
        if section and section not in kinds:
            raise ValueError("画像筛选条件无效。")
        if section:
            items = [dict(name=r["name"],signals={section:r["signals"][section]}) for r in items
                     if r["signals"].get(section)]
        items.sort(key=lambda r:(not bool(r["signals"].get("changes")),not bool(r["signals"].get("needs")),
                                 not bool(r["signals"].get("offers")),r["name"]))
        return output(items,counts=counts)
    if view=="summary":
        q=insights.quality(cards,clock.date())["coverage"]
        brief=query(db,{"view":"brief"},now=clock)
        return dict(view=view,coverage=q,priorities=len(brief["actions"]),
                    active_opportunities=brief["opportunities"],matches=brief["matches"],
                    pending_review=brief["pending_review"],
                    open_tasks=sum(t["status"]=="open" and not t.get("group_name") for c in cards for t in c["tasks"]))
    if view=="group_review":
        from .privacy import redact_text
        rows = [dict(name=c["name"], group_name=e["group_name"], evidence_id=e["evidence_id"],
                     excerpt=redact_text(e["summary"])[:90], captured_at=e["captured_at"])
                for c in cards if not c.get("identity_warning") and c["name"] == args.get("name")
                for e in c["timeline"] if e.get("group_name") and e["kind"]=="text" and e["direction"]=="incoming"]
        if not args.get("name"):
            return dict(view=view, total=sum(bool(e.get("group_name")) for c in cards for e in c["timeline"]))
        return output(rows)
    if view=="time_check":
        from .speech_time import check_report
        rows, stats = check_report(cards, history, args)
        if args.get("state") == "blind":
            return output(rows)
        return output(rows, **stats)
    if view=="time_audit":
        from .speech_time import audit_sample, TIME_ALGORITHM
        coverage=insights.quality(cards,clock.date())["coverage"]
        if args.get("state","summary")=="summary":
            if set(args)-{"view","state","page"}:
                raise ValueError("汇总不支持联系人或来源过滤，请使用抽样。")
            return dict(view=view,coverage=coverage,algorithm=TIME_ALGORITHM)
        return output(audit_sample(cards,args),coverage=coverage,algorithm=TIME_ALGORITHM)
    if view=="quality":
        result=insights.quality(cards,clock.date())
        rows=result.pop("items")
        if "kind" in args:
            rows=[r for r in rows if r["kind"]==args["kind"]]
        else:
            rows=[r for r in rows if r["kind"]!="time" or not r.get("estimate")]
            rows.sort(key=lambda r:{"identity":0,"noise":1,"duplicate":2,"task":3}.get(r["kind"],4))
        return output(rows,**result)
    if view=="history":
        from . import direct
        titles={title:c["name"] for c in cards for title in c.get("source_chats",[])}
        with closing(sqlite3.connect(Path(db).resolve().as_uri()+"?mode=ro",uri=True)) as conn:
            conn.execute("pragma query_only=on")
            owners={cid:titles[title] for cid,_,title in direct.visible(conn) if title in titles}
            # Keep the undo receipt visible without returning excluded text.
            if any(kind == "group_exclude" for _,_,kind in history):
                for cid, title in conn.execute("""select c.id,p.name from captures c
                        join people p on p.id=c.person_id join capture_group_sources g on g.capture_id=c.id"""):
                    if title in titles:
                        owners[cid] = titles[title]
        return output(sorted([dict(batch=v["batch"],name=owners[cid],kind=kind,at=v["at"],target=ref)
                              for (cid,ref,kind),v in history.items() if cid in owners],key=lambda r:r["at"],reverse=True))
    if view=="draft":
        card=next((c for c in cards if c["name"]==args.get("name")),None)
        if not card:
            raise ValueError("请核对联系人全名。")
        return insights.draft(card,history,args.get("scene","回复"),args.get("topic",""))
    if view=="network":
        graph=insights.graph(cards)
        if "start" in args or "end" in args:
            return dict(view=view,path=insights.route(graph,args.get("start"),args.get("end")))
        return output(graph["edges"],nodes=graph["nodes"][:30],industries=graph["industries"],circles=graph["circles"][:15])
    grouped = args.get("group_by") == "contact"
    if "group_by" in args and not grouped:
        raise ValueError("仅支持按联系人分组。")
    opps=opportunities.discover(cards,history,all_signals=grouped)
    if view=="opportunities":
        if args.get("stage") and args["stage"] not in governance.STAGES:
            raise ValueError("阶段无效。")
        filtered=[o for o in opps if all(o[k]==v for k,v in args.items() if k in ("name","id","stage"))]
        if grouped:
            people, summary = opportunities.by_contact(filtered)
            return output(people, summary=summary)
        return output(filtered)
    pool=opportunities.resources(cards)
    if view=="resources":
        if not args.get("query"):
            return output(pool)
        from .profile_signals import related
        matches = opportunities.match(pool,args["query"])
        known = {row["name"] for row in matches}
        return output(matches + [r for r in related(cards,args["query"]) if r["name"] not in known])
    if view=="report":
        day=date.fromisoformat(args["day"]) if args.get("day") else clock.date()
        if day>clock.date() or day.year<1901:
            raise ValueError("日期超出可查询范围。")
        return insights.report(cards,opps,events,args.get("period","week"),day)
    matches=opportunities.pairings(opps,pool)
    if view=="matches":
        return output(matches)
    digest=maintenance.daily_followup_digest(db,now=clock)
    picks=[]
    used=set()
    eligible={c["name"] for c in cards if opportunities.eligible(c)}
    def pick(kind,name,text,**kw):
        if name in eligible and name not in used and len(picks)<5:
            used.add(name)
            picks.append(dict(kind=kind,name=name,text=text,**kw))
    for r in digest["fulfillment_reviews"]:
        pick("核实履约",r["name"],r["hint"]["label"],task_id=r["task_id"])
    for r in digest["top_actions"]:
        pick("跟进",r["name"],r["why_now"],task_id=r.get("task_id"))
    active=[o for o in opps if o["active"]]
    for r in active:
        if r["name"] not in used and (not r["due"] or r["due"]<=clock.date().isoformat()):
            pick("核对机会",r["name"],r["next_step"],opportunity=r["id"])
            break
    for r in digest["maintenance_picks"]:
        pick("维护",r["name"],r["reason"],draft=r["draft"])
    return dict(view=view,generated_at=clock.isoformat(),actions=picks,opportunities=len(active),
                matches=len(matches),pairing=matches[0] if matches else None,
                pending_review=sum(t["status"]=="candidate" for c in cards for t in c["tasks"]),
                sent=False)
