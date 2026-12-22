"""Evidence-backed promises. Extraction never creates an active task or sends messages."""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from . import direct

from .layout import UNASSIGNED
from .privacy import redact_payload
from .timefmt import parse_datetime

STATES = ("candidate", "open", "done", "ignored")
TRANSITIONS = {
    "confirm": ({"candidate"}, "open"),
    "complete": ({"open"}, "done"),
    "postpone": ({"open"}, "open"),
    "ignore": ({"candidate", "open"}, "ignored"),
    "reopen": ({"done", "ignored"}, "candidate"),
}
CONFIRMATION = "update local commitment"
DATE = re.compile(r"(?<!\d)(?:(\d{4})[年./-])?(\d{1,2})[月./-](\d{1,2})日?(?!\d)")
WEEK = re.compile(r"(下|上|本|这)?(?:周|星期)([一二三四五六日天])")
ACTION = re.compile(r"建群|拉群|发给|发送|发你|发您|给你发|提交|交付|回复|答复|确认|整理|安排|跟进|联系|提供|完成|交给|寄给|转给|补发|付款|归还|处理|准备")
EXCLUDE = re.compile(r"[?？]|没有|没收到|还没|暂不|不打算|不方便|不负责|请你|需要你|希望你|收到你|等你|能否|可否|能不能|是不是|可以吗|是否|如果|假如|也许|可能|尽量|不一定|不用|不必|不再|不想|不能|不会|没法|无法|取消|别发|已经|发了|发过|好了|说过|转述|引用|[「“>]")
FINISHED = re.compile(r"已(?:经)?.{0,12}(?:发|提交|完成|交付|寄|回复|处理|确认)|发给你了|发你了|交付了|提交了|办好了|处理好了")
OBJECTS = re.compile(r"方案|合同|报价|材料|资料|报表|清单|文档|样品|发票|报告|预算|文件|订单|款项|简历|链接|数据|设计稿|计划书")


def due_date(text, event):
    """Never infer a relative deadline from the time a screenshot was taken."""
    try:
        anchor = parse_datetime(event).date() if event else None
    except (ValueError, OSError, OverflowError):
        anchor = None
    match = DATE.search(text)
    if match:
        year, month, day = match.groups()
        if not year and not anchor:
            return None
        try:
            day = date(int(year) if year else anchor.year, int(month), int(day))
            if not year and day < anchor:
                day = day.replace(year=day.year + 1)
            return day.isoformat()
        except ValueError:
            return None
    if anchor and anchor.year < 9999:
        for word, offset in (("大后天",3),("后天",2),("明天",1),("今天",0),("今晚",0)):
            if word in text:
                return (anchor + timedelta(days=offset)).isoformat()
        match = WEEK.search(text)
        if match:
            prefix, day = match.groups()
            delta = "一二三四五六日天".index(day.replace("天", "日")) - anchor.weekday()
            if prefix == "下" or (prefix is None and delta < 0):
                delta += 7
            elif prefix == "上":
                delta -= 7
            return (anchor + timedelta(days=delta)).isoformat()
    return None


# Require an action closely tied to the speaker, not an action anywhere
# in a product description, offer, quotation or request.
PLEDGE = re.compile(
    r"(?:^|[，,、：:\s])(?P<phrase>(?:(?:稍等|稍后|等会儿?|一会儿?|马上|晚点|明天|后天|今天|今晚|回头)\s*)?"
    r"(?:由我|我们?)(?!的|们的|喜欢|觉得|认为|很|建议|可以|想|希望|知道|收到|发现|说|之前|刚才|记得)"
    r"(?:这边)?(?:会|来|负责|保证|答应|一定|打算|承诺|将|再|给你|给您|先|帮你|帮您|把|就|去|尽快|稍后|马上|晚点|明天|后天|今天|今晚|回头|下周|本周|周|星期|[0-9]|"
    r"(?=发给|发您|发你|提交|发送|联系|回复|确认|安排|跟进|处理|建群|拉群))[^，,]{0,80})"
)


def promises(text):
    seen = set()
    for line in text.splitlines():
        for raw in re.split(r"[。；;！!]", line):
            clause = raw.strip()
            if not 4 <= len(clause) <= 220 or EXCLUDE.search(clause) or FINISHED.search(clause):
                continue
            match = PLEDGE.search(clause)
            if not match:
                continue
            phrase = match["phrase"].strip()
            action = ACTION.search(phrase)
            if not action or action.start() > 25 or re.search(r"给[你您]的|发[你您]的|发过|可以|功能是|建议你|要不要", phrase):
                continue
            # A bare collective description does not commit a specific person.
            if phrase.startswith("我们") and action.start() == 2:
                continue
            if phrase not in seen:
                seen.add(phrase)
                yield phrase


def install(conn):
    conn.execute("""create table if not exists commitments(
        id integer primary key autoincrement, fingerprint text not null unique,
        owner_id integer not null references people(id) on delete cascade,
        evidence text not null, speaker text not null, event_at text, due text,
        title text not null, actor text not null default 'unknown' check(actor in ('unknown','me','other')),
        status text not null default 'candidate' check(status in ('candidate','open','done','ignored')),
        revision integer not null default 0, updated_at text not null)""")
    conn.execute("""create table if not exists commitment_sources(
        task_id integer not null references commitments(id) on delete cascade,
        capture_id integer not null references captures(id) on delete cascade,
        slot integer not null, primary key(task_id,capture_id,slot))""")
    conn.execute("create index if not exists commitment_by_capture on commitment_sources(capture_id)")
    conn.execute("create index if not exists commitment_by_status on commitments(status,due)")
    conn.execute("""create table if not exists commitment_events(
        id integer primary key autoincrement,task_id integer not null references commitments(id) on delete cascade,
        action text not null, revision integer not null,actor text not null,title text not null,
        due text,created_at text not null,unique(task_id,revision))""")
    conn.execute("""create trigger if not exists commitment_cleanup after delete on commitment_sources
        when not exists(select 1 from commitment_sources where task_id=old.task_id)
        begin delete from commitments where id=old.task_id; end""")
    for row in conn.execute("""select distinct capture_id from library_documents
            where zone in ('正文','消息') and instr(body,'我')>0 order by capture_id"""):
        sync(conn, row[0])


REQUEST = re.compile(r"^(?:请(?:你|您)?|麻烦(?:你|您)?|劳烦(?:你|您)?|记得|别忘了)(?:帮忙|帮我|把|在|于|给我)?")
REQUEST_ACTION = re.compile(r"提交|发送|发给我|发我|给我发|确认|补发|安排|整理|联系|跟进|提供|处理|回复|转给|准备|归还|寄给|交付|付款|签署|带上|同步|提醒|开会|参加|见面")
REQUEST_SKIP = re.compile(r"不必|不用|不需要|别再|无需|取消|不要|已经|已发|已处理|已完成|如果|假如|有空再|请问|请查收|收到请|验证码|登录|请勿|这条消息|系统提示|转述|[「“>]|他说|她说|[？?]")


APPOINTMENT = re.compile(r"(?:今天|明天|后天|周[一二三四五六日]|星期[一二三四五六日]|\d{1,2}月\d{1,2}日|\d{1,2}(?:点|[:：]\d{2})).{0,18}(?:开会|见面|面谈|碰面|到访|楼下见|会议室见|视频会议|电话沟通|线上会议)")


def requests(text):
    """Explicit direct requests are candidates, never automatic assignments."""
    for raw in re.split(r"[。！;；\n]",text):
        clause=re.sub(r"^(?:我|对方)[:：]\s*", "", raw.strip())
        if not 5<=len(clause)<=180 or REQUEST_SKIP.search(clause) or re.search(r"完成了|过了|开过|不用|改天|不能|不去|暂缓|改期|不见|不开|开完|建议|可能|要不要|能否",clause):
            continue
        action=REQUEST_ACTION.search(clause)
        if not FINISHED.search(clause) and ((REQUEST.match(clause) and action and action.start()<35) or (APPOINTMENT.search(clause) and not list(promises(clause)))):
            if re.search(r"(?:提供|提交|发送|整理|补发|带上|转给)$",clause):
                full=next((line.strip() for line in text.splitlines() if clause in line),"")
                if len(full)>len(clause)+2 and len(full)<=180 and not REQUEST_SKIP.search(full):
                    clause=full
                else:
                    continue
            yield clause


def sync(conn, capture_id, *, add_only=False):
    """Reconcile evidence in the ingest/review transaction. Keep unchanged decisions."""
    existing = {(r[0], r[1]): r[2] for r in conn.execute("""
        select s.task_id,s.slot,t.status from commitment_sources s
        join commitments t on t.id=s.task_id where s.capture_id=?""", (capture_id,))}
    rows = conn.execute("""select d.slot,d.body,d.speaker,d.message_at,d.stamp,d.occurrence,
               c.person_id,p.name,c.captured_at,i.interaction_at,c.source
        from library_documents d join captures c on c.id=d.capture_id join people p on p.id=c.person_id
        left join capture_interactions i on i.capture_id=c.id
        where d.capture_id=? and (d.zone='消息' or
          (d.zone='正文' and not exists(select 1 from library_documents m
           where m.capture_id=d.capture_id and m.zone='消息'))) order by d.slot""", (capture_id,))
    for slot, body, speaker, when, stamp, occurrence, owner, name, captured, interaction, source in rows:
        if name in UNASSIGNED or source.startswith("pending:"):
            continue
        event = when or interaction
        from . import structuring as _st
        def _extractable_line(ln):
            st = ln.strip()
            st = re.sub(r"^\s*(?:我|" + re.escape(name) + r"|对方)\s*[：:]\s*", "", st)
            return _st.classify(st)["extractable"]
        rendered_lines = []
        for ln in body.splitlines():
            st_ln = ln.strip()
            clean_st = re.sub(r"^\s*(?:我|" + re.escape(name) + r"|对方)\s*[：:]\s*", "", st_ln)
            info_ln = _st.classify(clean_st)
            if info_ln["extractable"]:
                rendered_lines.append(info_ln["body"] or info_ln["summary"])
        text_body = "\n".join(rendered_lines)
        clauses = list(promises(text_body))
        if direct.acceptable(name) and source in ("manual","dashboard-text","workbuddy-watch","verified:workbuddy-watch","watch"):
            request_body = re.sub(r"(?m)^\s*" + re.escape(name) + r"[:：]\s*", "", text_body)
            clauses.extend(requests(request_body))
            if source in ("watch", "workbuddy-watch") and not stamp and not when:
                # Only join visual line wraps inside a single bubble, never across speakers.
                from .timeline import bubbles
                from .observations import OCRObservation
                from .layout import split_window
                points = [OCRObservation(*r[:7], sequence=r[7], role=r[8], subrole=r[9])
                          for r in conn.execute("""select text,confidence,bbox_x,bbox_y,bbox_width,bbox_height,
                              source,sequence,role,subrole from ocr_observations where capture_id=? order by sequence""",(capture_id,))]
                win = split_window(points)
                if win and not win.history and not conn.execute(
                        "select 1 from library_documents where capture_id=? and reviewed=1",(capture_id,)).fetchone():
                    for bubble in bubbles(win, parse_datetime(captured)):
                        if "\n" not in bubble.body:
                            continue
                        joined = bubble.body.replace("\n","")
                        for clause in (*promises(joined), *requests(joined)):
                            if clause not in clauses and not any(c in clause for c in clauses):
                                clauses.append(clause)
        from . import task_extract, crm22
        has_meta = crm22.has_tables(conn)

        def _dir_of(raw_line):
            st = raw_line.strip()
            if st.startswith("我：") or st.startswith("我:"):
                return "outgoing"
            if st.startswith(name + "：") or st.startswith(name + ":") or st.startswith("对方："):
                return "incoming"
            if speaker == "我":
                return "outgoing"
            if speaker and speaker == name:
                return "incoming"
            return "unknown"

        orig_lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
        meta_map = {}

        def _meta_for(text, line_dir):
            m = task_extract.analyze_turn(text, line_dir, event)
            due = m["due"] or due_date(text, event)
            basis = m["due_basis"] if m["due"] else ("explicit_date" if due and re.search(r"\d{1,2}月", text) else "unknown")
            if m["outcome"] in ("candidate", "historical_review") and m["title"]:
                executor = m["executor"] if m["executor"] in ("me", "other") else "unknown"
                return dict(joint=int(m["joint"]), historical=int(m["outcome"] == "historical_review"),
                            followup_actor=executor, due_basis=basis, due=due)
            joint = bool(task_extract.MEET_WORD.search(text) and task_extract.TIME_WORD.search(text)
                         and not task_extract.REQUEST_CUE.search(text))
            hist = False
            if due and event:
                try:
                    hist = due < parse_datetime(event).date().isoformat()
                except (ValueError, TypeError):
                    hist = False
            req = bool(task_extract.REQUEST_CUE.search(text))
            self_p = bool(re.search(r"(?:^|[，,\s])(?:我|由我)(?:会|来|负责|将|再|把|明天|后天|今天|下周|周五|周)", text))
            if self_p:
                exec_side = "me" if line_dir == "outgoing" else "other" if line_dir == "incoming" else "unknown"
            elif req:
                exec_side = "me" if line_dir == "incoming" else "other" if line_dir == "outgoing" else "unknown"
            else:
                exec_side = "unknown"
            return dict(joint=int(joint), historical=int(hist and joint), followup_actor=exec_side,
                        due_basis=basis if basis != "unknown" else ("relative_day" if due and any(w in text for w in ("明天", "今天", "后天")) else basis),
                        due=due)

        def _norm(t):
            return re.sub(r"\s+", "", t)

        base_clauses = list(dict.fromkeys(clauses))
        for c in base_clauses:
            ln = next((l for l in orig_lines if c in l), body)
            meta_map[c] = _meta_for(c, _dir_of(ln))

        permitted_source = direct.acceptable(name) and source in (
            "manual", "dashboard-text", "workbuddy-watch", "verified:workbuddy-watch", "watch")
        if permitted_source and has_meta:
            for ln in orig_lines:
                clean_ln = re.sub(r"^\s*(?:我|" + re.escape(name) + r"|对方)\s*[：:]\s*", "", ln).strip()
                st_info = _st.classify(clean_ln)
                if not st_info["extractable"]:
                    continue
                m = task_extract.analyze_turn(st_info["body"] or st_info["summary"], _dir_of(ln), event)
                if m["outcome"] not in ("candidate", "historical_review") or not m["title"]:
                    continue
                title = m["title"]
                nt = _norm(title)
                if any(nt and (nt in _norm(c) or _norm(c) in nt) for c in meta_map):
                    continue
                title_due = m["due"]
                meta_map[title] = dict(joint=int(m["joint"]), historical=int(m["outcome"] == "historical_review"),
                                      followup_actor=m["executor"] if m["executor"] in ("me", "other") else "unknown",
                                      due_basis=m["due_basis"], due=title_due)
                clauses.append(title)

        for clause in dict.fromkeys(clauses):
            meta = meta_map.get(clause) or _meta_for(clause, "unknown")
            # A repeated history screenshot may be additional evidence for the same task.
            # Keep the original first-occurrence key so unchanged, previously
            # confirmed evidence survives a duplicate ingest after upgrade.
            identity = [owner, when, speaker, occurrence, clause, 1,
                        None if stamp else capture_id]
            digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
            # Same request visible in two adjacent passive screenshots. Keep both
            # evidence references and retain any confirmed or dismissed decision.
            if not when and source in ("watch","workbuddy-watch","verified:workbuddy-watch"):
                candidates=conn.execute("""select t.id,d.body from commitments t
                     join commitment_sources s on s.task_id=t.id join captures c on c.id=s.capture_id
                     join library_documents d on d.capture_id=c.id and d.slot=s.slot
                     where t.owner_id=? and t.evidence=? and t.speaker=? and c.source=?
                     and c.id!=? and abs(julianday(c.captured_at)-julianday(?))<=900.0/86400
                     and not exists(select 1 from commitments where fingerprint=?) order by c.id desc limit 20""",
                     (owner,clause,speaker,source,capture_id,captured,digest))
                context={line.strip() for line in body.splitlines() if len(line.strip())>=6 and clause not in line}
                repeated=next((r for r in candidates if r[1]==body or
                               len(context.intersection(line.strip() for line in r[1].splitlines()))>=2),None)
                if repeated:
                    tid=repeated[0]
                    conn.execute("insert or ignore into commitment_sources values(?,?,?)",(tid,capture_id,slot))
                    existing.pop((tid,slot),None)
                    continue
            due_val = meta["due"] if meta.get("due") is not None else due_date(clause, event)
            conn.execute("""insert or ignore into commitments
                (fingerprint,owner_id,evidence,speaker,event_at,due,title,updated_at)
                values(?,?,?,?,?,?,?,?)""", (digest,owner,clause,speaker,event,due_val,clause,captured))
            tid = conn.execute("select id from commitments where fingerprint=?", (digest,)).fetchone()[0]
            conn.execute("insert or ignore into commitment_sources values(?,?,?)", (tid,capture_id,slot))
            if has_meta:
                conn.execute("""insert or ignore into crm22_task_meta
                    (task_id,joint,historical_review,followup_actor,due_basis) values(?,?,?,?,?)""",
                    (tid, meta["joint"], meta["historical"], meta["followup_actor"], meta["due_basis"]))
            existing.pop((tid,slot),None)
    if add_only:
        return
    for (tid,slot), state in existing.items():
        if state == "open" and conn.execute(
            "select count(*) from commitment_sources where task_id=?", (tid,)
        ).fetchone()[0] == 1:
            raise ValueError("此操作会移除待办的唯一证据，请先完成或忽略该待办。")
        conn.execute("delete from commitment_sources where task_id=? and capture_id=? and slot=?",
                     (tid,capture_id,slot))


def _completion_hint(conn, item):
    if not item["event_at"]:
        return None
    objects = set(OBJECTS.findall(item["evidence"]))
    if not objects:
        return None
    rows = conn.execute("""select m.capture_id,m.message_at,m.body from message_records m
        where m.owner_id=? and m.speaker=? and julianday(m.message_at)>julianday(?)
        order by julianday(m.message_at) desc limit 100""",
        (item["owner_id"],item["speaker"],item["event_at"]))
    for cid, at, body in rows:
        for part in re.split(r"[。；;！!\n]",body):
            if (FINISHED.search(part) and objects.intersection(OBJECTS.findall(part))
                    and not re.search(r"[?？]|没有|尚未|还没|是否|未完成|未发",part)):
                return dict(capture_id=cid, message_at=at, excerpt=part[:160])
    return None


def list_tasks(db, *, status="all", query="", page=1, as_of=None):
    if status not in (*STATES,"all") or type(page) is not int or not 1 <= page <= 1000000:
        raise ValueError("无效的待办状态或页码。")
    if not isinstance(query,str) or len(query)>200:
        raise ValueError("请使用不超过 200 字的关键词。")
    today = (parse_datetime(as_of).date() if as_of else date.today()).isoformat()
    result = dict(items=[],counts=dict.fromkeys(STATES,0),overdue=0,total=0,page=page,more=False)
    path = Path(db).resolve()
    if not path.is_file():
        return result
    with closing(direct.connect(path.as_uri()+"?mode=ro",uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("pragma query_only=on")
        conn.execute("pragma trusted_schema=off")
        conn.execute("begin")
        if not conn.execute("select 1 from sqlite_master where type='table' and name='commitments'").fetchone():
            raise ValueError("请先用 upgrade-copy 建立 v1.7 资料库副本。")
        base = """ from commitments t join people p on p.id=t.owner_id
            left join contact_links l on l.member_id=p.id left join people a on a.id=l.primary_id
            where (:q='' or instr(t.title,:q)>0 or instr(p.name,:q)>0 or instr(a.name,:q)>0 or instr(t.speaker,:q)>0)"""
        args = dict(q=query.strip(), status=status,today=today,skip=(page-1)*40)
        for state,count,late in conn.execute("select t.status,count(*),sum(case when t.due<:today then 1 else 0 end)"+base+" group by t.status",args):
            result["counts"][state] = count
            if state == "open":
                result["overdue"] = late
        result["total"] = sum(result["counts"].values()) if status=="all" else result["counts"][status]
        result["more"] = result["total"] > page*40
        rows = conn.execute("""select t.id,t.owner_id,t.evidence,t.speaker,t.event_at,t.due,t.title,t.actor,
            t.status,t.revision,t.updated_at,p.name as owner,coalesce(a.name,p.name) as name,
            (select count(*) from commitment_sources s where s.task_id=t.id) as source_count,
            (select max(capture_id) from commitment_sources s where s.task_id=t.id) as capture_id"""
            +base+""" and (:status='all' or t.status=:status)
            order by case t.status when 'open' then 0 when 'candidate' then 1 else 2 end,
            t.due is null,t.due,t.id desc limit 40 offset :skip""",args)
        for row in rows:
            item = dict(row)
            item["overdue"] = bool(item["status"]=="open" and item["due"] and item["due"]<today)
            item["hint"] = _completion_hint(conn,item) if item["status"]=="open" else None
            result["items"].append(redact_payload(item))
    return result


def update_task(db, *, task_id, revision, action, confirmed=False, confirmation_text="",
                actor=None, due=None, title=None):
    from .store import connect, now_iso
    if confirmed is not True or confirmation_text != CONFIRMATION:
        raise ValueError("请明确确认这一次待办变更。")
    if (type(task_id) is not int or type(revision) is not int or not isinstance(action,str)
            or action not in TRANSITIONS or not Path(db).is_file()):
        raise ValueError("待办或操作无效。")
    if due not in (None,""):
        if not isinstance(due,str) or not re.fullmatch(r"\d{4}-\d\d-\d\d",due):
            raise ValueError("截止日请使用 YYYY-MM-DD。")
        date.fromisoformat(due)
    if action != "confirm" and (actor is not None or title is not None):
        raise ValueError("只能在确认时指定责任人和事项。")
    if action not in ("confirm","postpone") and due is not None:
        raise ValueError("此操作不能修改截止日。")
    with connect(db) as conn:
        conn.execute("begin immediate")
        if not conn.execute("select 1 from sqlite_master where type='table' and name='commitments'").fetchone():
            raise ValueError("请先用 upgrade-copy 建立 v1.7 资料库副本。")
        row = conn.execute("select * from commitments where id=?", (task_id,)).fetchone()
        if not row or row["revision"] != revision:
            raise ValueError("记录已变化，请刷新。")
        allowed, new_state = TRANSITIONS[action]
        if row["status"] not in allowed:
            raise ValueError("当前状态不允许该操作。")
        if action == "confirm":
            if actor not in ("me","other"):
                raise ValueError("请明确责任人是我还是对方。")
            if title is not None and (not isinstance(title,str) or not 1<=len(title.strip())<=220):
                raise ValueError("请填写 1 至 220 字的事项。")
        if action == "postpone" and (not due or due <= (row["due"] or "")):
            raise ValueError("请填写晚于原截止日的新日期。")
        new_due = row["due"] if due is None else due or None
        owner = actor or row["actor"]
        if action == "reopen":
            owner = "unknown"
        text = title.strip() if title else row["title"]
        now = now_iso()
        conn.execute("""update commitments set status=?,actor=?,due=?,title=?,revision=revision+1,
            updated_at=? where id=?""",(new_state,owner,new_due,text,now,task_id))
        conn.execute("""insert into commitment_events(task_id,action,revision,actor,title,due,created_at)
            values(?,?,?,?,?,?,?)""",(task_id,action,revision+1,owner,text,new_due,now))
    return {"id":task_id,"status":new_state,"revision":revision+1,"due":new_due,"actor":owner}


def dispatch(db, operation, payload):
    if operation == "list":
        if set(payload) - {"status", "query", "page"}:
            raise ValueError("未知的待办筛选字段。")
        return list_tasks(db, **payload)
    if operation != "update" or set(payload) - {
        "task_id", "revision", "action", "confirmed", "confirmation_text", "actor", "due", "title"
    } or not {"task_id", "revision", "action"} <= set(payload):
        raise ValueError("请提供待办编号、版本和操作。")
    return update_task(db, **payload)
