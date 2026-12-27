"""Local analytics over the same visible, deduplicated evidence as the desk."""
from collections import Counter, defaultdict, deque
from datetime import date, timedelta
from itertools import combinations
import re
from statistics import median
from . import opportunities as business, task_extract
from .privacy import redact_text


def _screen(events):
    """Keep source evidence intact. Only suppress likely OCR artifacts in derived analytics."""
    from .timefmt import parse_datetime
    seen = {}
    for e in events:
        if e["group_name"] or e["kind"] != "text":
            continue
        text = e["summary"]
        automatic = e.get("inferred") and not (e.get("corrected") or e.get("message_at")
                                               or e.get("date_source") == "confirmed")
        if re.search(r"�|[□■]{2,}|微信电脑版|查找聊天内容|消息免打扰|清空聊天记录|置顶聊天|(.)\1{6}", text):
            noise = automatic and bool(re.search(r"�|[□■]{2,}", text) or re.fullmatch(
                r"微信电脑版|查找聊天内容|消息免打扰|清空聊天记录|置顶聊天", text.strip()))
            yield e, "noise", bool(noise), None
            if noise:
                continue
        norm = re.sub(r"[\W_]+", "", text.casefold())
        if len(norm) < 7 or "[" in text:
            continue
        key = (e["direction"], norm, e["message_date"] or e["estimated_date"] or e["capture_date"])
        prior = seen.get(key)
        if prior and prior["capture_id"] != e["capture_id"]:
            repeat = (automatic and prior.get("inferred") and not prior.get("corrected")
                      and e["direction"] in ("incoming","outgoing")
                      and text == prior["summary"] and e.get("source_chat") == prior.get("source_chat")
                      and e.get("anchor_raw") == prior.get("anchor_raw")
                      and e.get("capture_date") == prior.get("capture_date")
                      and 0 <= (parse_datetime(e["captured_at"])-parse_datetime(prior["captured_at"])).total_seconds() <= 90)
            yield e, "duplicate", bool(repeat), prior["evidence_id"]
            if repeat:
                continue
        seen[key] = e


def analysis_cards(cards):
    for card in cards:
        skip = {id(e) for e, _, suppressed, _ in _screen(card["timeline"]) if suppressed}
        yield dict(card, timeline=[e for e in card["timeline"] if id(e) not in skip])


def quality(cards, today):
    issues=[]
    coverage=Counter()
    verified=agree=hour_samples=hour_hits=0
    sources, unresolved, checked = Counter(), Counter(), Counter()
    bounded = 0
    screenshots=0
    for c in cards:
        name=c["name"]
        def flag(kind,reason,event=None,**details):
            issues.append(dict(name=name,kind=kind,reason=reason,
                               evidence_id=event and event["evidence_id"],**details))
        if c["identity_warning"] or c["alias_candidates"]:
            aliases = "、".join(a["name"] for a in c["alias_candidates"])
            flag("identity", c["identity_warning"] or f"「{aliases}」与这位联系人是同一人吗？暂时分开保留。", decision=True)
        for field in c["profile_candidates"]:
            if field["conflict"]:
                old = field["current"] or field["history"][-1]["value"]
                flag("career", f'{field["label"]}有两种记录「{old}」和「{field["value"]}」。应保留哪一个？',
                     candidate_ref=field["candidate_ref"],decision=True)
        if c["last_seen_at"][:10]<(today-timedelta(days=180)).isoformat():
            flag("stale","超过 180 天未见新采集，资料可能已变化")
        if not c["timeline"] or re.fullmatch(r"[\d\W_]+",name):
            flag("identity","缺少有效消息或名称需核对")
        for task in c["tasks"]:
            if task.get("lifecycle_hint") or task.get("review_warning") or task.get("historical_review") or (
                    task["status"] in ("candidate","open") and task.get("due") and task["due"]<today.isoformat()):
                flag("task","待办状态或期限待复核",task_id=task["task_id"])
        for event, kind, suppressed, prior in _screen(c["timeline"]):
            if kind == "noise":
                reason = "疑似识别噪声，已从经营分析中排除" if suppressed else "可能是正常对话，保留原文"
            else:
                reason = "短时间连续截图中的相同长句，经营分析只计一次" if suppressed else "可能是重复发送，保留两条记录"
            flag(kind,reason,event,suppressed=suppressed,prior=prior)
        for e in c["timeline"]:
            if e["group_name"]:
                continue
            if e["direction"]=="incoming":
                source = e["date_source"]
                sources[source] += 1
                screenshots += int(source in ("screenshot","screenshot_clock","segment_clock","first_seen"))
                coverage["exact" if e["message_at"] else "day" if e["message_date"] else
                         "estimated" if e["estimated_date"] else "unknown"] += 1
                prediction = e.get("prediction") or {}
                if source == "confirmed" and prediction.get("day"):
                    verified += 1
                    matched = e["message_date"] == prediction["day"]
                    agree += int(matched)
                    checked[prediction["source"]] += 1
                    if prediction["hour"] is not None and e.get("message_at"):
                        from datetime import datetime
                        actual = datetime.fromisoformat(e["message_at"])
                        captured = datetime.fromisoformat(e["captured_at"])
                        if captured.tzinfo:
                            actual = actual.astimezone(captured.tzinfo)
                        predicted = datetime.fromisoformat(prediction["day"]).replace(hour=prediction["hour"])
                        hour_samples += 1
                        hour_hits += int(abs((actual.replace(tzinfo=None)-predicted).total_seconds()) <= 3600)
                if not e["message_date"]:
                    bounds = e.get("date_bounds")
                    reason = "使用估算日期" if e["estimated_date"] else "日期不足，不计入互动趋势"
                    if not e["estimated_date"]:
                        unresolved[e.get("date_uncertainty") or "no_marker"] += 1
                        if bounds:
                            bounded += 1
                            reason = "仅有日期范围" if bounds["earliest"] else "仅有日期上限"
                    flag("time",reason,e,estimate=e["estimated_date"],observed=e["capture_date"],
                         date_bounds=bounds,date_source=source,date_confidence=e.get("date_confidence"))
            if e["direction"]=="unknown":
                flag("direction","收发方向不明，不计入双向交流",e)
    n=sum(coverage.values())
    counts={k:coverage[k] for k in ("exact","day","estimated","unknown")}
    return dict(coverage=dict(**counts,total=n,screenshot_estimated=screenshots,dated_percent=round((n-counts["unknown"])*100/n,1) if n else None,confirmed_percent=round((counts["exact"]+counts["day"])*100/n,1) if n else None,
                sources=dict(sources),unknown_reasons=dict(unresolved),range_only=bounded,
                checked_by_source=dict(checked),hour_samples=hour_samples,
                within_hour_percent=round(hour_hits*100/hour_samples,1) if hour_samples else None,
                verified_samples=verified,agreement_percent=round(agree*100/verified,1) if verified else None),
                counts=dict(Counter(i["kind"] for i in issues)),
                suppressed=dict(Counter(i["kind"] for i in issues if i.get("suppressed"))),
                decisions=sum(bool(i.get("decision")) for i in issues),items=issues)


def graph(cards):
    people=[c for c in cards if business.eligible(c)]
    nodes={c["name"] for c in people}
    pools=defaultdict(set)
    evidence={}
    edges=[]
    for c in people:
        name=c["name"]
        if c["company"]:
            pools["公司",c["company"].strip()].add(name)
        for tag in c["tag_list"]:
            if re.search(r"项目|团队|协会|校友|社群",tag):
                pools["标签",tag].add(name)
        for e in c["timeline"]:
            if e["group_name"]:
                key=("共同群聊",e["group_name"])
                pools[key].add(name)
                evidence[key,name]=e["evidence_id"]
        for e in business.incoming(c):
            text=e["summary"]
            if re.search(r"不认识|没有介绍|还没|并非|如果|能否|可以|[?？]",text):
                continue
            for hit in re.finditer(r"(?:我给你介绍了|我介绍了|我是由|我和|我跟)([\w·]{2,20}?)(?:一起|共同|合作|介绍|认识|对接|[，。]|$)",text):
                other=hit[1]
                if other!=name and other in nodes:
                    edges.append(dict(a=name,b=other,kind="私聊提及",basis="对方自述，关系待核实",
                                      evidence_refs=[e["evidence_id"]],inferred=True))
    for key,members in pools.items():
        for a,b in combinations(sorted(members),2):
            edges.append(dict(a=a,b=b,kind=key[0],basis=redact_text(key[1])[:80],
                              evidence_refs=[evidence[key,n] for n in (a,b) if (key,n) in evidence],inferred=True))
    adj=defaultdict(set)
    distinct={}
    for e in edges:
        distinct[e["a"],e["b"],e["kind"],e["basis"]]=e
        adj[e["a"]].add(e["b"])
        adj[e["b"]].add(e["a"])
    return dict(nodes=[dict(name=n,degree=len(adj[n])) for n in sorted(nodes,key=lambda n:(-len(adj[n]),n))],
                edges=list(distinct.values()),industries=dict(Counter(c["industry"] or "未记录" for c in people)),
                circles=[dict(kind=k[0],label=redact_text(k[1]),members=sorted(v)) for k,v in pools.items() if len(v)>1])


def route(network,start,end):
    names={n["name"] for n in network["nodes"]}
    if start not in names or end not in names or start==end:
        raise ValueError("请提供两位可见且不同的联系人。")
    links=defaultdict(list)
    for edge in network["edges"]:
        links[edge["a"]].append((edge["b"],edge))
        links[edge["b"]].append((edge["a"],edge))
    queue=deque([(start,[])])
    seen={start}
    while queue:
        node,path=queue.popleft()
        for n,edge in links[node]:
            if n in seen:
                continue
            step=path+[dict(edge,source=node,target=n)]
            if n==end:
                return step
            seen.add(n)
            queue.append((n,step))
    return []


def periods(day,period):
    if period=="day":
        return day,day,day-timedelta(days=1),day-timedelta(days=1)
    if period=="week":
        start=day-timedelta(days=day.weekday())
        return start,day,start-timedelta(days=7),day-timedelta(days=7)
    if period!="month":
        raise ValueError("周期为 day、week 或 month。")
    start=day.replace(day=1)
    prev_end=start-timedelta(days=1)
    prev=prev_end.replace(day=1)
    return start,day,prev,min(prev_end,prev+timedelta(days=day.day-1))


def report(cards,opps,events,period,day):
    start,end,prev,prev_end=periods(day,period)
    def window(a,b):
        def within(d):
            return bool(d and a.isoformat()<=d[:10]<=b.isoformat())
        sides=defaultdict(set)
        first=Counter()
        missing=estimated=0
        active=set()
        observed=set()
        messages=Counter()
        for c in cards:
            private=[e for e in c["timeline"] if not e["group_name"]]
            if private and within(min(e["capture_date"] for e in private)):
                observed.add(c["name"])
            ordered=[]
            for e in private:
                d=e["message_date"]
                if not d:
                    if within(e["estimated_date"]):
                        estimated+=1
                    elif not e["estimated_date"] and within(e["capture_date"]):
                        missing+=1
                elif within(d):
                    messages[e["direction"]]+=1
                    if e["direction"] in ("incoming","outgoing"):
                        active.add(c["name"])
                        sides[e["direction"]].add(c["name"])
                        ordered.append(e)
            if ordered:
                earliest=min(e["message_date"] for e in ordered)
                same=[e for e in ordered if e["message_date"]==earliest]
                if all(e["message_at"] for e in same):
                    instant=min(e["message_at"] for e in same)
                    who={e["direction"] for e in same if e["message_at"]==instant}
                    first[next(iter(who)) if len(who)==1 else "unknown"]+=1
                elif len({e["direction"] for e in same})==1:
                    first[same[0]["direction"]]+=1
                else:
                    first["unknown"]+=1
        return dict(start=a.isoformat(),end=b.isoformat(),first_observed=len(observed),active=len(active),
                    incoming_contacts=len(sides["incoming"]),outgoing_contacts=len(sides["outgoing"]),
                    incoming=messages["incoming"],outgoing=messages["outgoing"],unknown_direction=messages["unknown"],
                    first_incoming=first["incoming"],first_outgoing=first["outgoing"],first_uncertain=first["unknown"],
                    estimated_messages=estimated,undated_observations=missing,
                    opportunities=sum(within(o["created_date"]) for o in opps),
                    estimated_opportunities=sum(not o["created_date"] and within(o["first_observed"]) for o in opps),
                    completed=len({tid for tid,stamp in events if within(stamp)}))
    current,previous=window(start,end),window(prev,prev_end)
    return dict(period=period,current=current,previous=previous,
                delta={k:v-previous[k] for k,v in current.items() if type(v) is int},
                snapshot=dict(open_tasks=sum(t["status"]=="open" and not t.get("group_name") for c in cards for t in c["tasks"]),
                    cooling=sum(c.get("maintenance",{}).get("health_state")=="cooling" for c in cards)),
                note="统计可见私聊。发言日期未确认的消息另列；首次观察不等于新认识。首条消息仅表示本期可见顺序。未完成与维护预警为当前快照。")


def draft(card,history,scene,topic=""):
    if scene not in ("回复","问候","合作","节日","生日"):
        raise ValueError("请选择回复、问候、合作、节日或生日。")
    if not business.eligible(card) or card.get("outreach_paused") or any(
            t.get("lifecycle_hint") or t.get("review_warning") for t in card["tasks"]):
        raise ValueError("联系偏好、身份或履约线索需先核实，暂不拟稿。")
    incoming=business.incoming(card)
    raw=next((e for e in reversed(card["timeline"]) if not e.get("group_name")
              and e.get("direction")=="incoming" and e.get("kind")=="text"),None)
    if not incoming or raw!=incoming[-1] or business.STOP.search(incoming[-1]["summary"]):
        raise ValueError("缺少安全的对方私聊依据，或对方已暂停沟通。")
    sent=[e for e in card["timeline"] if e["direction"]=="outgoing" and not e["group_name"] and e["kind"]=="text"
          and not task_extract.INJECTION.search(e["summary"])][-20:]
    formal=sum("您" in e["summary"] for e in sent)
    styles=[history[(e["capture_id"],e["evidence_id"],"style")] for e in incoming
            if (e["capture_id"],e["evidence_id"],"style") in history]
    latest=max(styles,key=lambda r:r["id"])["value"] if styles else None
    tone=latest or ("温和" if card["maintenance"]["tone"]=="gentle" else "正式" if formal>=2 or
                      card["category"] in ("商务关系","专业服务","客户") else "简洁" if len(sent)>=3 and
                      median(len(e["summary"]) for e in sent)<=16 else "自然")
    picked=incoming[-1]
    themes=business.topics(picked["summary"])
    if topic and topic not in business.DOMAINS:
        raise ValueError("请用已支持的主题，或省略以匹配最近私聊。")
    if topic:
        picked=next((e for e in reversed(incoming) if topic in business.topics(e["summary"])),None)
        if not picked:
            raise ValueError("缺少该话题的直接证据。")
    topic=topic or (themes[0] if themes else "")
    ref=topic+"的事" if topic else "上次聊的事"
    pronoun="您" if tone=="正式" else "你"
    greeting="您好，" if tone=="正式" else ""
    body={"回复":f"关于{ref}，{pronoun}最希望先解决哪个问题？",
          "合作":f"关于{ref}，{pronoun}看我们先对一下分工和时间安排，怎么样？",
          "问候":f"想起{ref}，最近还顺利吗？",
          "生日":f"祝{pronoun}生日快乐，新的一岁顺心如意！",
          "节日":f"祝{pronoun}节日快乐，平安顺遂！"}[scene]
    if scene=="问候" and card.get("category") in ("朋友","家庭关系","朋友关系") and not topic:
        body="最近过得怎么样？有空一起聊聊近况吧。"
    if scene=="回复" and business.explicit_signal("询价",picked["summary"]):
        body=f"为了给{pronoun}一个合适的报价，想先确认一下使用范围和预计数量，方便说说吗？"
    if scene=="回复" and business.explicit_signal("演示试用",picked["summary"]):
        body=f"{pronoun}方便说一下最想试看的场景吗？我们可以先围绕这个场景聊。"
    if tone=="简洁" and scene in ("问候","回复"):
        body=f"{topic or '上次聊的事'}，最近怎么样？" if scene=="问候" else f"{topic or '这件事'}先聊哪部分？"
    if tone=="温和" and scene not in ("生日","节日"):
        body+="有空再聊就好。"
    return dict(name=card["name"],scene=scene,tone=tone,source="用户反馈" if latest else "本地规则",
                sample_count=len(sent),draft=greeting+body,evidence_id=picked["evidence_id"],sent=False)
