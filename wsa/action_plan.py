"""Read-only daily actions. A draft never changes task or outreach state."""
from collections import Counter
from datetime import timedelta
import re

from . import care, maintenance, opportunities, task_extract
from .privacy import redact_text

SECTIONS = {"meeting","promise","reply","review","task","opportunity","care"}


def _short(text, limit=52):
    text = " ".join(redact_text(text or "").split()).strip(" •。！!，,")
    return text[:limit] + ("…" if len(text)>limit else "")


def _promise(name, quote):
    if re.search(r"拉群|拉.{0,6}(?:进|入)群|邀请.{0,6}入群",quote):
        return f"确认是否已拉{name}进群", "如果还没邀请，核对群名后发出邀请。"
    if re.search(r"建群|建个群|建一个群",quote):
        return f"确认是否已为{name}建群", "如果还没建，确认参与人后创建群聊。"
    if re.search(r"发|寄|传",quote):
        item = re.search(r"报价单|报价|合同|方案|发票|资料|文件|清单|链接|报告|样品|文档|表格",quote)
        if item:
            return f"确认是否已把{item[0]}发给{name}", "先查发送记录，没发再补发。"
    return f"核对给{name}的承诺", f"我说过「{_short(quote)}」。查一下是否已完成，未完成再安排。"


def _reply(name, quote):
    event = re.search(r"沙龙|研讨会|分享会|交流会|峰会|聚会|论坛|培训会|晚宴|饭局",quote)
    if event and re.search(r"邀请|参加|报名|举办|出席|有空|方便|到场",quote):
        day = re.search(r"\d{1,2}月\d{1,2}[日号]",quote)
        return f"回复{name}是否参加{day[0] if day else ''}{event[0]}", "核对日程和活动时间，再答复能否出席。"
    if opportunities.explicit_signal("询价",quote):
        return f"回复{name}的询价", "确认使用范围和数量，再说明费用。"
    if opportunities.explicit_signal("演示试用",quote):
        return f"和{name}约演示时间", "询问想试用的场景，提供可选时间。"
    if re.search(r"拉我进群|拉我入群|帮我拉群|报名加入.{0,10}群|我想进群",quote):
        return f"回复{name}的入群请求", "核对要加入的群，再决定是否邀请。"
    if re.search(r"怎么用|如何使用|如何操作",quote):
        return f"回复{name}的使用问题", f"说明操作步骤。对方问「{_short(quote)}」"
    question = next((x for x in re.split(r"(?<=[。！？!?])",quote) if "?" in x or "？" in x),quote)
    return f"回复{name}", f"答复这条消息「{_short(question)}」"


def _mine(task, today):
    return ((task.get("actor")=="me" or task.get("status")=="promised") and not task.get("group_name") and not task.get("historical_review")
            and task.get("progress_status") not in ("done","cancelled","waiting")
            and (not task.get("due") or task["due"]<=today))


def _message(card, ref):
    return next((e for e in card["timeline"] if ref and e.get("evidence_id")==ref
                 and not e.get("group_name") and e["direction"] in ("incoming","outgoing")
                 and e["kind"]=="text" and e.get("extractable",True)
                 and not task_extract.INJECTION.search(e["summary"])), None)


def _allowed(card):
    if not opportunities.eligible(card) or card.get("outreach_paused"):
        return False
    recent = next((e for e in reversed(card["timeline"]) if not e.get("group_name")
                   and e["direction"]=="incoming" and e["kind"]=="text"), None)
    return not recent or not care._REFUSAL.search(recent["summary"])


def build(db, cards, opps, clock):
    digest = maintenance.daily_followup_digest(db, now=clock, _cards=cards, _ranked=True)
    visible = {c["name"]:c for c in cards if _allowed(c)}
    ranked = {}

    def add(name, section, label, title, step, rank, *, ref=None, due=None, **extra):
        card = visible.get(name)
        if not card or (name in ranked and ranked[name][0] <= rank):
            return
        evidence = _message(card, ref)
        if ref and not evidence and section not in ("task","review"):
            return
        if task_extract.INJECTION.search(title+" "+step):
            return
        point = dict(name=name,section=section,kind=label,actor="me",title=redact_text(title)[:140],
                     text=redact_text(title)[:140],
                     next_step=redact_text(step)[:120],**extra)
        if due:
            point["due"]=due
        if evidence:
            point["evidence_id"]=ref
            point["excerpt"]=redact_text(evidence["summary"])[:100]
            if evidence.get("message_date") or evidence.get("estimated_date"):
                point["day"]=evidence.get("message_date") or evidence["estimated_date"]
                point["estimated"]=not bool(evidence.get("message_date"))
        if section in ("reply","opportunity","care") and title != f"回复{name}" and not any(t.get("lifecycle_hint") or t.get("review_warning")
                                             for t in card.get("tasks",[]) if not t.get("group_name")):
            point["draft_available"]=True
        point["why"] = ("已逾期" if due and due < today else "今天到期" if due and section!="meeting" else {
            "meeting":"今天有约","task":"你有未完成的承诺","promise":"尚无履约记录",
            "reply":"对方提出了问题","opportunity":"对方表达了具体需求","care":"已到维护日",
            "review":"后续消息有变化"}[section])
        point["anchor"] = opportunities.digest(point)[:24]
        ranked[name] = rank,point

    today=clock.date().isoformat()
    excluded = set()
    waiting = set()
    for c in visible.values():
        for task in c["tasks"]:
            if task.get("group_name"):
                continue
            if task["status"] in ("waiting","scheduled"):
                waiting.add(c["name"])
                for ref in (task.get("resolution_ref"),(task.get("agreement") or {}).get("reply")):
                    if ref:
                        excluded.add((c["name"],ref))
            if task["status"]=="scheduled" and meeting_day(task,c)==clock.date():
                plan=task["agreement"]
                add(c["name"],"meeting","今天有约",f"按约与{c['name']}见面",
                    _short(plan["description"],90), (0,today,0), ref=plan["proposal"],due=today,
                    task_id=task["task_id"])
            if task.get("primary_message") and (task["status"] in ("done","ignored","scheduled","waiting","promised")
                    or (task["status"]=="open" and not _mine(task,today))):
                excluded.add((c["name"],task["primary_message"]))
            if task["status"] not in ("open","candidate","promised") or not _mine(task,today):
                continue
            name=c["name"]
            title=_short(task["title"])
            hint=task.get("lifecycle_hint")
            if hint:
                add(name,"review","核实进展",f"核实与{name}约定的「{title}」",
                    hint["label"]+"，对照原话确认是否需要更新待办。",(0,"",0),
                    ref=hint.get("evidence_ref"),task_id=task["task_id"])
            elif task["status"] in ("open","promised"):
                due=task.get("due")
                add(name,"task","我来办",f"完成与{name}的约定「{title}」",
                    "办完后在对话中标记完成。",
                    (1 if due else 3,due or "",0),ref=task.get("primary_message"),
                    due=due,task_id=task["task_id"])

    # Waiting for the other person belongs in the digest, not in my action list.
    for i,r in enumerate(digest["hot_unfulfilled"]):
        if (r["name"],r.get("evidence_id")) in excluded:
            continue
        add(r["name"],"promise","核实承诺",*_promise(r["name"],r["promise"]),
            (3,"",i+1),ref=r.get("evidence_id"))
    for i,r in enumerate(digest["unreplied_incoming"]):
        if (r["name"],r.get("evidence_id")) in excluded:
            continue
        add(r["name"],"reply","待回复",*_reply(r["name"],r["last_message"]),
            (4,"",i),ref=r.get("evidence_id"))
    for i,o in enumerate(opps):
        if o["name"] in waiting or not o["active"] or o.get("requires_review") or (o["due"] and o["due"]>clock.date().isoformat()):
            continue
        if not o["due"] and (o["last_date"] or o["last_estimate"] or o["last_observed"]) < (clock.date()-timedelta(days=14)).isoformat():
            continue
        if (o["name"],o["primary_signal"]["evidence_id"]) in excluded:
            continue
        if not o["due"] and o["name"] in visible:
            timeline=visible[o["name"]]["timeline"]
            index=next((i for i,e in enumerate(timeline) if e.get("evidence_id")==o["primary_signal"]["evidence_id"]),None)
            if index is None or any(not e.get("group_name") and e["direction"]=="outgoing" for e in timeline[index+1:]):
                continue
        add(o["name"],"opportunity","商机跟进",f"和{o['name']}核对{'、'.join(o['topics'][:2]) or o['kind']}需求",
            o["next_step"],(2 if o["due"] else 4,o["due"] or "",i),due=o["due"],
            opportunity=o["id"],ref=o["primary_signal"]["evidence_id"])
    for i,r in enumerate(digest["maintenance_picks"]):
        if r["name"] in waiting:
            continue
        add(r["name"],"care","维护关系",f"问候{r['name']}",f"问问上次聊到的{r.get('topic') or '事情'}最近进展如何。",(5,"",i),
            ref=r.get("evidence_id"),draft=r["draft"])
    return [v[1] for v in sorted(ranked.values(),key=lambda v:v[0])]


def select(rows, section, page):
    if section and section not in SECTIONS | {"all"}:
        raise ValueError("请选择有效的行动类型。")
    selected = [a for a in rows if section in (None,"all",a["section"])]
    start = (page-1)*5
    return dict(actions=selected[start:start+5],page=page,total=len(selected),more=start+5<len(selected),
                counts=dict(Counter(r["section"] for r in rows)))


def draft(action, card):
    """Generate only after recomputing the current plan for this person."""
    if (action["section"] not in ("reply","opportunity","care") or not action.get("draft_available") or not _allowed(card)
            or any(t.get("lifecycle_hint") or t.get("review_warning") for t in card.get("tasks",()) if not t.get("group_name"))):
        raise ValueError("当前行动仅供核实，暂不拟稿。")
    section=action["section"]
    quote=action.get("excerpt","")
    if care._SENSITIVE.search(quote) or task_extract.INJECTION.search(quote):
        raise ValueError("该内容请先核实，不自动拟稿。")
    subjects=opportunities.topics(quote)
    topic=subjects[0] if subjects else ""
    ref=topic+"的事" if topic else "上次聊的事"
    body={
        "opportunity":f"关于{ref}，现在还有这个需求吗？方便的话，我们可以对一下具体范围。",
        "care":action.get("draft"),
        "reply":f"关于{ref}，你想先了解哪方面的细节？",
    }[section]
    if section=="reply" and "是否参加" in action.get("title",""):
        body="谢谢邀请！我先核对一下日程，再回复你能否参加。"
    elif section=="reply" and "入群请求" in action.get("title",""):
        body="你想加入的是哪个群？我先核对一下。"
    elif section in ("reply","opportunity"):
        if opportunities.explicit_signal("询价",quote):
            body="为了给你一个合适的报价，能先确认一下使用范围和预计数量吗？"
        elif opportunities.explicit_signal("演示试用",quote):
            body="你最想试用哪个场景？我们可以先围绕这个场景约一次演示。"
    if (card.get("maintenance") or {}).get("tone")=="gentle" and section!="care":
        body+="有空时再说就好。"
    return dict(draft=body,sent=False,evidence_id=action.get("evidence_id"),name=card["name"])


def meeting_day(task, card):
    """Use the agreed proposal's message day, never the screenshot acquisition day."""
    from datetime import date
    agreement = task.get("agreement") or {}
    event = _message(card, agreement.get("proposal"))
    if not event:
        return None
    stamp = event.get("message_date") or event.get("estimated_date")
    if not stamp:
        return None
    day = date.fromisoformat(stamp)
    text = agreement.get("description","")
    match = re.search(r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})[日号]", text)
    if match:
        try:
            year = int(match[1] or day.year)
            planned = date(year,int(match[2]),int(match[3]))
            if not match[1] and day.month == 12 and planned.month == 1:
                planned = planned.replace(year=year+1)
            return planned
        except ValueError:
            return None
    match = re.search(r"(下|本|这)?(?:周|星期|礼拜)([一二三四五六日天])",text)
    if match:
        weekday = "一二三四五六日".index(match[2].replace("天","日"))
        delta = weekday-day.weekday()
        if match[1]=="下" or (not match[1] and delta<0):
            delta+=7
        return day+timedelta(days=delta)
    for word, offset in (("后天",2),("明天",1),("明早",1),("明晚",1),("今天",0),("今晚",0)):
        if word in text:
            return day+timedelta(days=offset)
    return None


def morning(rows, cards, clock):
    """A quiet, replayable digest for an authorized WorkBuddy daily trigger."""
    waiting = []
    for card in cards:
        if not _allowed(card):
            continue
        for task in card["tasks"]:
            if task["status"]=="waiting" and not task.get("group_name"):
                waiting.append(dict(name=card["name"],label=task.get("status_label") or "等待对方",
                                    evidence_id=task.get("resolution_ref") or task.get("primary_message")))
    focus = rows[:5]
    return dict(view="morning",day=clock.date().isoformat(),actions=focus,remaining=max(0,len(rows)-5),
                waiting=waiting[:5],waiting_count=len(waiting),quiet=not focus,sent=False,
                digest_id=opportunities.digest([clock.date().isoformat(),[a["anchor"] for a in focus]])[:24])
