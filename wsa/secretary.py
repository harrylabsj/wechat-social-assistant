"""WorkBuddy social secretary. All queries here are read-only."""
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
import sqlite3

from . import action_plan, governance, insights, maintenance, opportunities, people_search, relationship_progress
from collections import Counter
from .contact_directory import read_directory


def snapshot(db,now=None,*,through=None,directory=None):
    clock=now or datetime.now().astimezone()
    path=Path(db).resolve()
    directory=directory or read_directory(path,maintenance_at=clock,full=True)
    cards=[dict(c) for c in directory["crm"]["contacts"]]
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as conn:
        conn.execute("pragma query_only=on")
        conn.execute("begin")
        history=governance.ledger(conn,through=through)
        visible={t["task_id"] for c in cards for t in c["tasks"] if not t.get("group_name")}
        events=[(tid,at) for tid,at in conn.execute("select task_id,created_at from commitment_events where action='complete'")
                if tid in visible]
    blocked = maintenance._blocked_names(path, clock)
    for card in cards:
        if card["name"] in blocked:
            card["outreach_paused"] = True
    return cards,history,events


def query(db,args,*,now=None,directory=None,opportunity_cache=None,catalog=None):
    clock=now or datetime.now().astimezone()
    view=args.get("view","brief")
    allowed={"morning":set(),"progress":{"stage","name","product","bucket","group_by"},"people_search":{"query","region","tag","days","stage","relation","intent"},"ai_history":{"name"},"report_queue":{"basis"},"ai_plan":{"name","period","day","basis","scope"},"ai_usage":set(),"profiles":{"name","section"},"profile_summary":set(),"availability":set(),"identity":{"state","name"},"group_review":{"name"},"time_check":{"state","name","source","since","until"},"time_audit":{"state","name","source"},"archive_summary":set(),"archive":{"state","name","field"},"summary":set(),"quality":{"kind"},"opportunities":{"stage","name","id","group_by","bucket"},"resources":{"query"},
             "matches":{"mode","query"},"introduction":{"need","provider"},"action_draft":{"name","anchor"},"opportunity_draft":{"name","id","anchor"},"distribution":set(),"network":{"start","end"},"report":{"period","day","basis"},"relationship_changes":{"period","day","basis","kind"},"draft":{"name","scene","topic"},
             "brief":{"section"},"history":set()}
    if not isinstance(view,str) or view not in allowed or set(args)-allowed[view]-{"view","page"}:
        raise ValueError("不支持的秘书视图或参数。")
    page=args.get("page",1)
    if type(page) is not int or not 1<=page<=100000 or any(
            not isinstance(v,str) or not v.strip() or len(v)>120 for k,v in args.items() if k not in ("page","days")):
        raise ValueError("请核对页码和查询条件。")
    if view=="report_queue":
        # WorkBuddy owns the schedule. Only prepare completed periods; no local timer.
        from datetime import timedelta
        basis=args.get("basis","inclusive")
        end=(clock.date()-timedelta(days=1)).isoformat()
        periods=["day"]
        if clock.weekday()==0:
            periods.append("week")
        if clock.day==1:
            periods.append("month")
        directory=directory or read_directory(db,maintenance_at=clock,full=True)
        jobs=[query(db,dict(view="ai_plan",period=p,day=end,basis=basis),now=clock,
                    directory=directory,opportunity_cache=opportunity_cache) for p in periods]
        return dict(view=view,day=end,items=[job for job in jobs if job["status"]=="generate"],
                    skipped={job["period"]:job["status"] for job in jobs if job["status"]!="generate"})
    if view=="ai_usage":
        from .ai_review import usage
        return usage(db)
    if view=="ai_history":
        from . import profile_delta
        return profile_delta.history(db,args.get("name"))
    if view=="ai_plan" and "scope" in args and set(args)&{"day","period","basis"}:
        raise ValueError("画像与经营报告不能混用。")
    if view=="ai_plan" and "period" in args:
        from .ai_review import report_plan
        if "name" in args:
            raise ValueError("报告仅支持匿名统计。")
        return report_plan(query(db,dict(args,view="report"),now=clock,directory=directory,
                                 opportunity_cache=opportunity_cache))
    if view=="ai_plan" and ("basis" in args or "day" in args):
        raise ValueError("生成报告请提供周期。")
    if view=="identity":
        from .identity_review import audit
        return audit(db,args)
    if view in ("archive","archive_summary"):
        from .backfill import archive
        return archive(db,args,directory=directory)
    def output(rows,**more):
        return dict(view=view,page=page,total=len(rows),items=rows[(page-1)*20:page*20],more=len(rows)>page*20,**more)
    def discover(cards,history,*,all_signals=False):
        if opportunity_cache is None:
            return opportunities.discover(cards,history,all_signals=all_signals)
        return opportunity_cache.discover(cards,history,all_signals=all_signals)
    if view in ("report","relationship_changes"):
        from . import business_report
        day = date.fromisoformat(args["day"]) if args.get("day") else clock.date()
        if day > clock.date() or day.year < 1901:
            raise ValueError("日期超出可查询范围。")
        period = args.get("period","week")
        basis = args.get("basis","inclusive")
        cards,history,events = snapshot(db,clock,through=day,directory=directory)
        cards=list(insights.analysis_cards(cards))
        if view=="relationship_changes":
            kind=args.get("kind")
            if kind and kind not in business_report.KINDS:
                raise ValueError("请选择升温、降温、恢复互动或单侧消息较多。")
            _,rows=business_report.activity(cards,business_report.windows(day,period),basis)
            return output([r for r in rows if not kind or r["kind"]==kind],basis=basis)
        # A later stage edit, a newly observed lead or a cancellation must not
        # retroactively change a historical business cohort.
        visible = [dict(c,timeline=[e for e in c["timeline"] if e["capture_date"]<=day.isoformat()])
                   for c in cards if business_report._eligible(c)]
        opps=discover(visible,history)
        result=business_report.build([c for c in cards if business_report._eligible(c)],opps,events,
                                     period,day,basis)
        routes=relationship_progress.journeys(visible,end=day.isoformat(),confirmed=basis=="confirmed")
        funnel=relationship_progress.funnel(routes,result["activity"]["start"],day.isoformat())
        if funnel["counts"]:
            result["trial_funnel"]=funnel
        return business_report.attach(db,result)
    if directory is None and view in ("availability","summary"):
        directory=read_directory(db,maintenance_at=clock,full=True)
    if view=="ai_plan":
        from . import profile_delta
        return profile_delta.plan(db,clock,args)
    if view=="people_search":
        spec = people_search.parse(args)
        limited = False
        if directory is None:
            directory,limited = people_search.shortlist(db,clock,spec,catalog)
        if directory is None:
            directory=read_directory(db,maintenance_at=clock,full=True)
        cards,_,_ = snapshot(db,clock,directory=directory)
        results=people_search.search(cards, spec, clock.date())
        if not (spec["days"] or spec["stage"] or spec["relation"]) and spec["intent"] in ("any","unknown"):
            results.extend(people_search.standalone(directory["crm"],spec,clock.date()))
        return output(results, filters=spec,limited=limited)
    cards,history,events=snapshot(db,clock,directory=directory)
    if view=="progress":
        stage=args.get("stage")
        if stage and stage not in relationship_progress.GUIDANCE:
            raise ValueError("无效的合作进展。")
        if args.get("bucket") not in (None,"stalled","active"):
            raise ValueError("请选择停滞或推进中的关系。")
        rows=relationship_progress.journeys(cards,today=clock.date())
        if args.get("bucket")=="stalled":
            rows=[r for r in rows if r["stalled"]]
        elif args.get("bucket")=="active":
            rows=[r for r in rows if r["stage"] not in ("已暂停","已合作")]
        rows=[r for r in rows if all(r[k].casefold()==v.casefold() for k,v in args.items()
                                     if k in ("stage","name","product"))]
        if args.get("group_by") not in (None,"contact"):
            raise ValueError("仅支持按联系人归组。")
        if args.get("group_by")=="contact":
            groups={}
            for row in rows:
                groups.setdefault(row["name"],[]).append(row)
            return output([dict(name=name,journeys=items) for name,items in groups.items()])
        return output(rows)
    if view=="distribution":
        fields={}
        for key in ("industry","region","company","category"):
            kind=Counter(c[key] for c in cards if opportunities.eligible(c) and c.get(key))
            if kind:
                fields[key]=[dict(label=k,count=n) for k,n in kind.most_common(12)]
        return dict(view=view,fields=fields)
    if view in ("profiles","profile_summary","availability"):
        from . import profile_signals
        items = profile_signals.inventory(cards)
        people = {c["name"]:c for c in cards}
        by_person = {}
        opps = discover(cards,history)
        for o in opps:
            by_person.setdefault(o["name"],[]).append(o)
        known = {row["name"] for row in items}
        items.extend(dict(name=name,signals={}) for name in by_person if name not in known)
        for row in items:
            row["insight"] = profile_signals.insight(people[row["name"]], row["signals"], by_person.get(row["name"],()))
        if not args.get("section"):
            from .ai_review import attach
            by_name = {r["name"]:r["insight"] for r in items}
            for name in people:
                by_name.setdefault(name,{})
            attach(db,cards,opps,clock,by_name)
            existing = {r["name"] for r in items}
            items.extend(dict(name=n,signals={},insight=x) for n,x in by_name.items() if x and n not in existing)
        items = [r for r in items if r["insight"]]
        kinds = ("offers","needs","interests","relationship","topics","changes")
        if args.get("name"):
            items = [item for item in items if item["name"] == args["name"]]
        counts = {key:sum(bool(item["signals"].get(key)) for item in items) for key in kinds}
        if view == "profile_summary":
            return dict(view=view,contacts=len(cards),with_signals=len(items),counts=counts,
                        portraits=len(items),cooperation=sum(r["insight"].get("advice_kind")=="合作推进" for r in items))
        if view == "availability":
            pool = opportunities.resources(cards)
            from .backfill import archive
            archive_counts = archive(db,dict(view="archive_summary"),directory=directory)
            actions=action_plan.build(db,cards,opps,clock)
            return dict(view=view,profiles=len(items),resources=len(pool),opportunities=len(opps),
                        progress=len(relationship_progress.journeys(cards)),
                        actions=len(actions),distribution=any(any(c.get(k) for k in ("company","industry","region","category"))
                        for c in cards if opportunities.eligible(c)),
                        stages=sorted({o["stage"] for o in opps}),
                        review=archive_counts["review"], conflicts=archive_counts["conflict"],
                        active=sum(o["active"] for o in opps),matches=len(opportunities.pairings(opps,pool)),
                        network=len(insights.graph(cards)["edges"]))
        section = args.get("section")
        if section and section not in kinds:
            raise ValueError("画像筛选条件无效。")
        if section:
            items = [dict(name=r["name"],signals={section:r["signals"][section]},insight=profile_signals.insight(people[r["name"]],{section:r["signals"][section]})) for r in items
                     if r["signals"].get(section)]
        items.sort(key=lambda r:(r["insight"].get("advice_kind")!="合作推进",not bool(r["signals"].get("changes")),not bool(r["signals"].get("needs")),
                                 not bool(r["signals"].get("offers")),r["name"]))
        return output(items,counts=counts)
    if view=="summary":
        q=insights.quality(cards,clock.date())["coverage"]
        brief=query(db,{"view":"brief"},now=clock,directory=directory,opportunity_cache=opportunity_cache)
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
            rows=[r for r in rows if r.get("decision")]
            rows.sort(key=lambda r:r["kind"]!="identity")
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
    opps=opportunities.pipeline(discover(cards,history,all_signals=grouped),clock.date())
    if view=="opportunity_draft":
        row=next((o for o in opps if o["name"]==args.get("name") and o["id"]==args.get("id")
                  and o["active"] and not o.get("requires_review")
                  and o["primary_signal"]["evidence_id"]==args.get("anchor")),None)
        if not row:
            raise ValueError("商机已变化或需要先核实，请刷新。")
        card=next(c for c in cards if c["name"]==row["name"])
        signal=row["primary_signal"]
        return action_plan.draft(dict(section="opportunity",draft_available=True,
                                      excerpt=signal["excerpt"],evidence_id=signal["evidence_id"]),card)
    if view=="opportunities":
        if args.get("stage") and args["stage"] not in governance.STAGES:
            raise ValueError("阶段无效。")
        filtered=[o for o in opps if all(o[k]==v for k,v in args.items() if k in ("name","id","stage"))]
        buckets = Counter(o["bucket"] for o in filtered)
        if "bucket" in args:
            if args["bucket"] not in {"active","due","weak","paused","closed"}:
                raise ValueError("请选择有效的商机分组。")
            filtered=[o for o in filtered if o["bucket"]==args["bucket"]]
        if grouped:
            people, summary = opportunities.by_contact(filtered)
            latest={}
            for row in relationship_progress.journeys(cards,today=clock.date()):
                if row["name"] not in latest or (latest[row["name"]]["stage"]=="已介绍" and row["stage"]!="已介绍"):
                    latest[row["name"]]=row
            for person in people:
                if person["name"] in latest and any(o["active"] for o in person["opportunities"]):
                    person["progress"]=latest[person["name"]]
            return output(people, summary=summary, buckets=dict(buckets))
        return output(filtered)
    if view=="morning":
        return action_plan.morning(action_plan.build(db,cards,opps,clock),cards,clock)
    pool=opportunities.resources(cards)
    if view=="resources":
        if not args.get("query"):
            return output(pool)
        from .profile_signals import related
        matches = opportunities.match(pool,args["query"])
        known = {row["name"] for row in matches}
        return output(matches + [r for r in related(cards,args["query"]) if r["name"] not in known])
    matches=opportunities.pairings(opps,pool)
    if view=="matches":
        mode=args.get("mode","pair")
        if mode=="pair":
            if "query" in args:
                raise ValueError("请指定找资源 need 或找需求 offer。")
            return output(matches,mode=mode)
        return output(opportunities.personal(opps,pool,mode,args.get("query","")),mode=mode)
    if view=="introduction":
        return opportunities.introduction(matches,args.get("need"),args.get("provider"))
    rows=action_plan.build(db,cards,opps,clock)
    if view=="action_draft":
        hit=next((r for r in rows if r["name"]==args.get("name")),None)
        if not hit or not args.get("anchor") or args["anchor"]!=hit.get("anchor"):
            raise ValueError("行动或依据已变化，请刷新后重新选择。")
        return action_plan.draft(hit,next(c for c in cards if c["name"]==hit["name"]))
    return dict(view=view,generated_at=clock.isoformat(),**action_plan.select(rows,args.get("section"),page),
                opportunities=sum(o["active"] for o in opps),matches=len(matches),
                pairing=matches[0] if matches else None,
                pending_review=sum(t["status"]=="candidate" for c in cards for t in c["tasks"] if not t.get("group_name")),
                sent=False)
