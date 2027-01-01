"""Local evidence-backed contact retrieval. Queries never create profile facts."""
from datetime import timedelta
from collections import defaultdict
import re
import unicodedata

from . import opportunities, profile_signals, relationship_progress as progress, task_extract
from .privacy import redact_text

ALIASES = {
    "人工智能": ("人工智能","ai","大模型","智能体"),
    "跨境电商": ("跨境电商","跨境卖家","跨境网店","出海电商"),
    "酒店": ("酒店","宾馆","民宿"),
    "物流": ("物流","货运","供应链","仓储"),
    "财税": ("财税","财务","会计","对账","核算"),
}
STAGES = {"答应试用":"同意试用","承诺试用":"同意试用","同意试用":"同意试用",
          "已经试用":"实际试用","已试用":"实际试用","实际试用":"实际试用",
          "有反馈":"已有反馈","已反馈":"已有反馈","已合作":"已合作",
          "有兴趣":"有兴趣","商务洽谈":"商务洽谈","已介绍":"已介绍","已暂停":"已暂停"}
RELATIONS = {"升温":"warming","降温":"cooling","恢复互动":"returning"}
FILLER = re.compile(r"请帮我找出|帮我介绍|介绍给我|能帮我|帮我|介绍|哪些人|客户资源|的客户|最近在|可以提供|提供|帮我找找|帮我找|帮我查|找一下|找出|查一下|我认识|有哪些|有谁|哪些|谁能|谁在|谁是|谁|最近|朋友|联系人|人脉|从事|负责|行业|做过|在做|做|聊过|讨论过|提到过|谈过|位于|关于|可以|可能|需要|的人|的|过|还|但|在|和我|跟我|关系|[？?，,。！!、]")


def norm(value):
    return unicodedata.normalize("NFKC", value or "").casefold().strip()


def parse(args):
    raw=norm(args.get("query"))
    if task_extract.INJECTION.search(raw) or redact_text(raw)!=raw:
        raise ValueError("请使用行业、地区、话题或进展检索。")
    stage=args.get("stage")
    if re.search(r"待反馈|未反馈|没反馈|没有反馈|尚无反馈|等待反馈|等反馈", raw):
        stage=stage or "待反馈"
        raw=re.sub(r"还没反馈|尚未反馈|未反馈|没反馈|没有反馈|尚无反馈|等待反馈|等反馈","",raw)
    for phrase,value in STAGES.items():
        if phrase in raw:
            stage=stage or value
            raw=raw.replace(phrase,"")
    if stage and stage not in set(progress.GUIDANCE) | {"待反馈"}:
        raise ValueError("请指定有效的合作进展。")
    relation=args.get("relation")
    for phrase,value in RELATIONS.items():
        if phrase in raw:
            relation=relation or value
            raw=raw.replace(phrase,"")
    if relation and relation not in RELATIONS.values():
        raise ValueError("关系变化仅支持升温、降温或恢复互动。")
    days=args.get("days")
    if "days" in args and type(days) is not int:
        raise ValueError("请指定检索天数。")
    match=re.search(r"(?:最近|过去|近)([一二三六两]|\d+)(天|周|个月|月)",raw)
    if match:
        unit={"天":1,"周":7,"月":30,"个月":30}[match[2]]
        days=days if days is not None else int(match[1].translate(str.maketrans("一二三六两","12362")))*unit
        raw=raw.replace(match[0],"")
    if days is not None and (type(days) is not int or not 1<=days<=3650):
        raise ValueError("检索天数应为 1 至 3650。")
    intent=args.get("intent","any")
    if intent not in ("any","unknown","supply","need","topic"):
        raise ValueError("请选择检索范围。")
    if intent=="any" and re.search("聊过|谈过|讨论过",raw):
        intent="topic"
    if intent=="any" and re.search("从事|在做|做过|做[^什]|提供",raw):
        intent="supply"
    if intent=="any" and re.search("需要|想采购|想试用",raw):
        intent="need"
    if stage:
        raw=raw.replace("产品","").replace("但是","").replace("待反馈","")
    if days is None and "最近" in raw:
        days=30
    text=FILLER.sub(" ",raw)
    for word in ("kiwi","workbuddy",*ALIASES,"北京","上海","广州","深圳","杭州","成都"):
        text=text.replace(word, " "+word+" ")
    terms=list(dict.fromkeys(text.split()))
    region=norm(args.get("region"))
    if not region:
        for city in ("北京","上海","广州","深圳","成都","杭州","南京","重庆","天津","武汉","苏州","西安","青岛","长沙"):
            if city in terms:
                region=city
                terms.remove(city)
                break
    if not (terms or stage or relation or region or args.get("tag")):
        raise ValueError("请说出要找的地区、行业、标签、话题或进展。")
    if len(terms)>10:
        raise ValueError("请精简检索条件。")
    return dict(terms=terms,stage=stage,relation=relation,days=days or (90 if relation else None),
                region=region,tag=norm(args.get("tag")),intent=intent)


def _match(term, text):
    words=next((values for k,values in ALIASES.items() if term==k or term in values),(term,))
    return any((re.search(r"(?<![a-z])ai(?![a-z])",text) if w=="ai" else w in text) for w in words)


def search(cards, spec, today, routes=None):
    from .business_report import activity
    days=spec["days"]
    since=today-timedelta(days=days-1) if days else None
    movement={}
    if spec["relation"]:
        previous=since-timedelta(days=days)
        periods=[(since.isoformat(),today.isoformat()),(previous.isoformat(),(since-timedelta(days=1)).isoformat()),
                 ((previous-timedelta(days=days)).isoformat(),(previous-timedelta(days=1)).isoformat())]
        movement={r["name"]:r for r in activity(cards,periods,"inclusive")[1] if r["kind"]==spec["relation"]}
    by_name=defaultdict(list)
    for row in routes if routes is not None else progress.journeys(cards):
        by_name[row["name"]].append(row)
    results=[]
    for card in cards:
        if not opportunities.eligible(card):
            continue
        name=card["name"]
        if spec["relation"] and name not in movement:
            continue
        tags=list(map(norm,card.get("tag_list",())))
        if spec["tag"] and spec["tag"] not in tags:
            continue
        if spec["region"] and spec["region"] not in norm(card.get("region")):
            continue
        events=[e for e in opportunities.incoming(card)
                if not since or since.isoformat() <= (e.get("message_date") or e.get("estimated_date") or "") <= today.isoformat()]
        if spec["intent"]=="topic":
            events=[e for e in card["timeline"] if not e.get("group_name") and e["direction"] in ("incoming","outgoing")
                    and e["kind"]=="text" and e.get("extractable",True) and not task_extract.INJECTION.search(e["summary"])
                    and (not since or since.isoformat() <= (e.get("message_date") or e.get("estimated_date") or "") <= today.isoformat())]
        if events and re.search("不再联系|不要联系|别联系|不用联系",events[-1]["summary"]):
            continue
        possible=by_name[name]
        product=next((w for w in spec["terms"] if w in ("kiwi","workbuddy")),None)
        if product:
            possible=[j for j in possible if norm(j["product"])==product]
        if spec["stage"]:
            allowed={"同意试用","实际试用"} if spec["stage"]=="待反馈" else {spec["stage"]}
            possible=[j for j in possible if j["stage"] in allowed and
                      (not since or since.isoformat() <= (j["day"] or "") <= today.isoformat())]
            if not possible:
                continue
        if since and not events and not (spec["stage"] or spec["relation"]):
            continue
        journey=possible[0] if possible and (spec["stage"] or product) else None
        evidence=[]
        reasons=[]
        score=0
        fields={k:norm(card.get(k)) for k in ("name","region","company","role","industry","category")}
        fields["tags"]=" ".join(tags)
        fields["name"]=norm(name)
        for term in spec["terms"]:
            if term==product and journey and (spec["intent"] in ("any","unknown") or spec["stage"]):
                reasons.append(journey["product"])
                score+=4
                continue
            field=next((k for k,v in fields.items() if _match(term,v)),None)
            if field and spec["intent"] not in ("need","topic") and not (field=="name" and spec["intent"]=="supply"):
                reasons.append({"name":"姓名","region":"地区","company":"公司","role":"职务","industry":"行业","category":"分类","tags":"标签"}[field]+" · "+term)
                score+=5
                continue
            matches=[e for e in reversed(events) if _match(term,norm(e["summary"])) and not opportunities.STOP.search(e["summary"])]
            def attributed(pattern):
                for e in matches:
                    text=e["summary"]
                    if e["direction"]!="incoming" or profile_signals._REPORTED.search(text) or profile_signals._PAST.search(text) or profile_signals._DENY.search(text):
                        continue
                    if any(pattern.search(part) and _match(term,norm(part)) for part in re.split(r"[，,。；;！!？?]",text)):
                        return e
                return None
            supply=attributed(profile_signals._SUPPLY)
            need=attributed(profile_signals._DEMAND)
            if supply and any(profile_signals._WITHDRAW.search(e["summary"]) for e in events[events.index(supply)+1:]):
                supply=None
            if need and any(opportunities.STOP.search(e["summary"]) for e in events[events.index(need)+1:]):
                need=None
            hit={"supply":supply,"need":need}.get(spec["intent"],supply or need or next(iter(matches),None))
            if not hit:
                break
            reasons.append(("本人自述" if hit is supply else "明确需求" if hit is need else "我方提及" if hit["direction"]=="outgoing" else "来信提及")+" · "+term)
            score+=3 if hit is supply or hit is need else 1
            evidence.append(opportunities.proof(hit))
        else:
            if spec["region"]:reasons.append("地区 · "+spec["region"])
            if spec["tag"]:reasons.append("标签 · "+spec["tag"])
            if spec["relation"]:
                reasons.append(next(k for k,v in RELATIONS.items() if v==spec["relation"]))
            if journey:
                if spec["stage"] and journey["product"] and journey["product"] not in reasons:
                    reasons.append(journey["product"])
                evidence.insert(0,journey["evidence"][-1])
            if spec["relation"]:
                change=movement[name]
                evidence.append(dict(evidence_id=change["evidence_id"],estimated=change["estimated"]))
                reasons.append(f"本期{change['current']['messages']}条，上期{change['previous']['messages']}条")
            if not evidence and events and since:
                evidence.append(opportunities.proof(events[-1]))
            results.append(dict(name=name,reason="；".join(reasons),matched=spec["terms"],
                                stage=journey["stage"] if journey else None,score=score,
                                next_step=journey["next_step"] if journey else "先查看匹配依据，再决定是否联系。",
                                evidence=list({e["evidence_id"]:e for e in evidence}.values())[:4]))
    return sorted(results,key=lambda r:(-r["score"],r["name"]))


def shortlist(db, clock, spec, catalog=None):
    """For a large archive, use the existing visibility-checked index before loading conversations."""
    from . import directory_index
    from .contact_directory import Catalog
    from contextlib import closing
    from pathlib import Path
    import sqlite3
    if catalog is None:
        with closing(sqlite3.connect(Path(db).resolve().as_uri()+"?mode=ro",uri=True)) as conn:
            if not directory_index.large(conn):
                return None, False
        catalog = Catalog(db,clock)
    groups,_,_,_,_,_,aliases,warnings,_ = catalog.prepared
    terms=spec["terms"]
    roster=[c for c in catalog.listing["crm"]["contacts"]
            if not c.get("identity_warning") and c["name"] not in aliases and not warnings.get(c["name"])
            and (not spec["region"] or spec["region"] in norm(c.get("region")))
            and (not spec["tag"] or spec["tag"] in {norm(t) for t in c.get("tag_list",[])})]
    limited=False
    with catalog._reader() as conn:
        if terms and directory_index.valid(conn):
            owners={r["cid"]:name for name,rows in groups.items() for r in rows}
            candidates=set()
            for card in roster:
                text=" ".join([*(norm(card.get(k)) for k in ("name","company","industry","role","category","region")),
                               *map(norm,card.get("tag_list",[]))])
                if any(_match(t,text) for t in terms):
                    candidates.add(card["name"])
            # The document index does not include reconstructed screenshot bubbles.
            for cid, in conn.execute("select id from captures where source in ('watch','workbuddy-watch','ocr','reprocess')"):
                if cid in owners:
                    candidates.add(owners[cid])
            for term in terms:
                variants=next((vs for k,vs in ALIASES.items() if term==k or term in vs),(term,))
                for word in variants:
                    # A contact name or incoming statement may identify a
                    # resource. An outgoing-only hit is useful for topics/products.
                    both=spec["intent"]=="topic" or word in ("kiwi","workbuddy")
                    found=directory_index.find(conn,word,16384)
                    if found is None:
                        candidates.update(groups)
                        break
                    ids,total=found
                    limited |= total>len(ids)
                    for start in range(0,len(ids),1024):
                        marks=",".join(str(int(i)) for i in ids[start:start+1024])
                        candidates.update(owners[cid] for cid,speaker in conn.execute(
                            f"select capture_id,speaker from main.library_documents where id in ({marks})")
                            if cid in owners and (both or speaker!="我"))
            roster=[c for c in roster if c["name"] in candidates]
        if spec["stage"]:
            waiting={t["name"] for t in catalog.listing["crm"]["tasks"] if t["status"]=="waiting"}
            roster.sort(key=lambda c: c["name"] not in waiting)
        limited |= len(roster)>80
        selected=[c["name"] for c in roster[:80]]
        result=catalog._read(conn,names=selected)
        linked={c["friend_card"]["card_id"] for c in catalog.listing["crm"]["contacts"] if c.get("friend_card")}
        result["friend_cards"]=[c for c in result.get("friend_cards",[]) if c["card_id"] not in linked]
        return {"crm":result},limited


def standalone(directory,spec,today):
    """A card-only result uses its own ID. Never attach a timeline by matching its nickname."""
    linked={c["friend_card"]["card_id"] for c in directory["contacts"] if c.get("friend_card")}
    output=[]
    for fc in directory.get("friend_cards",[]):
        if fc["card_id"] in linked or fc.get("person_id") is not None:
            continue
        name=fc.get("display_name") or fc.get("nickname")
        if not name:
            continue
        c=dict(name=name,region=fc.get("region"),tag_list=fc.get("tags") or [],timeline=[],tasks=[])
        for row in search([c],spec,today,routes=[]):
            row.update(card_id=fc["card_id"],stage="仅资料卡",next_step="")
            output.append(row)
    return output
