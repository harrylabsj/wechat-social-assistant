"""Evidence-backed promises. Extraction never creates an active task or sends messages."""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta
import calendar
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
PROGRESS_STATES = ("not_started", "in_progress", "waiting", "blocked", "done", "cancelled")
TRANSITIONS = {
    "confirm": ({"candidate"}, "open"),
    "progress": ({"candidate", "open"}, "open"),
    "complete": ({"open"}, "done"),
    "postpone": ({"open"}, "open"),
    "ignore": ({"candidate", "open"}, "ignored"),
    "reopen": ({"done", "ignored"}, "candidate"),
}
CONFIRMATION = "update local commitment"
PROGRESS_SCHEMA = """create table if not exists commitment_progress(
    task_id integer primary key references commitments(id) on delete cascade,
    progress_status text not null default '' check(progress_status in ('','not_started','in_progress','waiting','blocked','done','cancelled')),
    progress_note text not null default '',
    updated_at text not null)"""


def ensure_progress_table(conn):
    conn.execute(PROGRESS_SCHEMA)


def load_progress_map(conn):
    if not conn.execute("select 1 from sqlite_master where type='table' and name='commitment_progress'").fetchone():
        return {}
    return {
        int(r[0]): dict(progress_status=r[1] or "", progress_note=r[2] or "", progress_updated_at=r[3])
        for r in conn.execute("select task_id,progress_status,progress_note,updated_at from commitment_progress")
    }


def normalize_progress(progress_status=None, progress_note=None):
    status_val = None
    if progress_status is not None:
        if not isinstance(progress_status, str):
            raise ValueError("进展状态须为文字。")
        cleaned = progress_status.strip()
        if cleaned and cleaned not in PROGRESS_STATES:
            raise ValueError("进展状态仅支持 not_started、in_progress、waiting、blocked、done 或 cancelled。")
        status_val = cleaned
    note_val = None
    if progress_note is not None:
        if not isinstance(progress_note, str) or len(progress_note) > 500 or any(ord(c) < 32 and c not in "\r\n\t" for c in progress_note):
            raise ValueError("进展备注须为 500 字以内的纯文本。")
        note_val = progress_note.strip()
    return status_val, note_val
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
        month_end = re.search(r"(下月|下个月|本月|这个月|月)(?:底|末)",text)
        if month_end:
            month = anchor.month + int(month_end[1].startswith("下"))
            year = anchor.year + int(month == 13)
            month = 1 if month == 13 else month
            return date(year, month, calendar.monthrange(year, month)[1]).isoformat()
        if re.search(r"下下(?:周|星期)", text):
            return None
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


def _norm_text(value):
    return re.sub(r"\s+", "", value or "")


def _match_clause_key(value):
    return _norm_text(value).replace("＠", "@")


def sync(conn, capture_id, *, add_only=False, model_items=None):
    """Reconcile evidence in the ingest/review transaction. Keep unchanged decisions.

    Extraction runs per structured bubble (with bubble geometry direction) for
    layout captures, or per classified text line for manual/text captures.
    Never auto-confirms tasks; never writes formal actor on candidates.
    """
    from . import task_extract, crm22, structuring
    from .observations import OCRObservation
    from .layout import split_window
    from .timeline import bubbles

    has_meta = crm22.has_tables(conn)
    today_iso = date.today().isoformat()
    existing = {(r[0], r[1]): r[2] for r in conn.execute("""
        select s.task_id,s.slot,t.status from commitment_sources s
        join commitments t on t.id=s.task_id where s.capture_id=?""", (capture_id,))}
    rows = conn.execute("""select d.slot,d.body,d.speaker,d.message_at,d.stamp,d.occurrence,
               c.person_id,p.name,c.captured_at,i.interaction_at,c.source
        from library_documents d join captures c on c.id=d.capture_id join people p on p.id=c.person_id
        left join capture_interactions i on i.capture_id=c.id
        where d.capture_id=? and (d.zone='消息' or
          (d.zone='正文' and not exists(select 1 from library_documents m
           where m.capture_id=d.capture_id and m.zone='消息'))) order by d.slot""", (capture_id,)).fetchall()

    # Geometry bubbles computed once per capture (same function as contact_directory timeline).
    obs_rows = conn.execute("""select text,confidence,bbox_x,bbox_y,bbox_width,bbox_height,source,sequence,role,subrole
        from ocr_observations where capture_id=? and bbox_x is not null order by sequence""", (capture_id,)).fetchall()
    bubble_units = None
    if obs_rows and rows:
        points = [OCRObservation(*tuple(r[:7]), sequence=r[7], role=r[8], subrole=r[9]) for r in obs_rows]
        win = split_window(points)
        cap_stamp = rows[0][8]
        if win and not win.history and direct.acceptable(win.title) and not rows[0][4]:
            try:
                at = parse_datetime(cap_stamp)
                from . import bubble_pixels
                saved = conn.execute("select boxes from capture_bubble_layouts where capture_id=?",
                                     (capture_id,)).fetchone() if bubble_pixels.has_layouts(conn) else None
                batch = bubbles(win, at, bboxes=json.loads(saved[0]) if saved else None)
                bubble_units = []
                for b in batch:
                    info = structuring.classify(b.body)
                    if info["kind"] not in ("text", "quote") or not info["extractable"]:
                        continue
                    txt = (info["body"] or info["summary"]).replace("\n", "").strip()
                    anchor_day = (b.anchor[0][:10] if b.anchor and b.anchor[1] != "inferred_day" else None)
                    bubble_units.append((txt, b.direction, anchor_day))
            except (ValueError, TypeError):
                bubble_units = None

    model_by_capture = list(model_items or [])
    has_groups = conn.execute("select 1 from sqlite_master where name='capture_group_sources'").fetchone()
    group = conn.execute("select group_name from capture_group_sources where capture_id=?",
                         (capture_id,)).fetchone() if has_groups else None
    channel = group[0] if group else None

    for row in rows:
        slot, body, speaker, when, stamp, occurrence, owner, name, captured, interaction, source = tuple(row)
        if name in UNASSIGNED or source.startswith("pending:"):
            continue
        event = when or interaction

        if bubble_units is not None:
            units = list(bubble_units)
        else:
            units = []
            for ln in (body or "").splitlines():
                st = ln.strip()
                if not st:
                    continue
                direction = "unknown"
                m_pre = re.match(r"^\s*(我|" + re.escape(name) + r"|对方)\s*[：:]\s*(.+)$", st)
                clean_st = st
                if m_pre:
                    direction = "outgoing" if m_pre.group(1) == "我" else "incoming"
                    clean_st = m_pre.group(2).strip()
                elif speaker == "我":
                    direction = "outgoing"
                elif speaker and speaker == name:
                    direction = "incoming"
                info = structuring.classify(clean_st)
                if info["kind"] in ("text", "quote") and info["extractable"]:
                    units.append((info["body"] or info["summary"], direction, None))

        entries = []
        seen_norm = []

        def _add_entry(clause, meta, *, overwrite=False):
            nc = _match_clause_key(clause)
            if not nc:
                return
            for idx_n, prev in enumerate(seen_norm):
                if nc == prev or (len(nc) >= 4 and (nc in prev or prev in nc)):
                    if overwrite or len(nc) < len(prev):
                        entries[idx_n] = (clause, meta)
                        seen_norm[idx_n] = nc
                    return
            seen_norm.append(nc)
            entries.append((clause, meta))

        def _fallback_meta(clause, u_dir):
            m2 = task_extract.analyze_turn(clause, u_dir, event, review_day=today_iso)
            if m2["outcome"] in ("candidate", "historical_review") and m2["title"]:
                return dict(joint=int(m2["joint"]), historical=int(m2["outcome"] == "historical_review"),
                            followup_actor=m2["executor"] if m2["executor"] in ("me", "other") else "unknown",
                            due_basis=m2["due_basis"], due=m2["due"])
            due = due_date(clause, event)
            basis = "explicit_date" if due else "unknown"
            return dict(joint=0, historical=0, followup_actor=task_extract.actor_for_clause(clause, u_dir),
                        due_basis=basis, due=due)

        # Split independent sentences without splitting conditional clauses or quoted text.
        self_names = task_extract.group_self_names(conn) if channel else ()
        for text, u_dir, anchor_day in units:
            if task_extract.INJECTION.search(text) or task_extract.THIRD_PARTY.search(text):
                continue
            if channel:
                scope = task_extract.group_task_scope(text, self_names)
                if scope == "skip":
                    continue
                text = task_extract.strip_mentions(text)
                if not text:
                    continue
                u_dir = "incoming"
            for u_text in task_extract.action_sentences(text):
                m = task_extract.analyze_turn(u_text, u_dir, event, anchor_day=anchor_day, review_day=today_iso)
                if m["outcome"] in ("candidate", "historical_review") and m["title"]:
                    meta = dict(joint=int(m["joint"]), historical=int(m["outcome"] == "historical_review"),
                                followup_actor=m["executor"] if m["executor"] in ("me", "other") else "unknown",
                                due_basis=m["due_basis"], due=m["due"])
                    _add_entry(m["title"], meta)
                if m["outcome"] in ("conditional", "untrusted", "reschedule_signal", "done_signal") or task_extract.NEGATION.search(u_text):
                    continue
                # Preserve legacy promise phrasing only when it is clean and non-duplicative.
                for pc in promises(u_text):
                    if task_extract.is_noise_statement(pc) or task_extract.NEGATION.search(pc):
                        continue
                    nc = _norm_text(pc)
                    if any(nc and (nc in p or p in nc) for p in seen_norm):
                        continue
                    _add_entry(pc, _fallback_meta(pc, u_dir))

        # Model-assisted validated items (precomputed outside write transaction).
        for ev_item, m_res in model_by_capture:
            if m_res.get("outcome") in ("candidate", "historical_review") and m_res.get("title"):
                title = m_res["title"].strip()[:180]
                if channel:
                    scope = task_extract.group_task_scope(title, self_names)
                    if scope == "skip":
                        continue
                    title = task_extract.strip_mentions(title) or title
                due = m_res.get("due")
                meta = dict(joint=int(bool(m_res.get("joint"))),
                            historical=int(m_res.get("outcome") == "historical_review"),
                            followup_actor=m_res.get("executor") if m_res.get("executor") in ("me", "other") else "unknown",
                            due_basis=m_res.get("due_basis") or ("model" if due else "unknown"), due=due)
                _add_entry(title, meta, overwrite=False)

        for clause, meta in entries:
            identity = [owner, when, speaker, occurrence, clause, 1,
                        None if stamp else capture_id]
            if channel and stamp:
                identity.append(channel)
            digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
            tid_row = conn.execute("select id from commitments where fingerprint=?", (digest,)).fetchone()
            tid = tid_row[0] if tid_row else None
            due_val = meta["due"] if meta.get("due") is not None else due_date(clause, event)

            if tid is None:
                # Merge identical candidate evidence from nearby frames of the same person.
                if direct.acceptable(name) and source in ("manual", "dashboard-text", "workbuddy-watch", "verified:workbuddy-watch", "watch"):
                    cand_dups = conn.execute("""select t.id,t.title,s2.capture_id from commitments t
                        join commitment_sources s2 on s2.task_id=t.id
                        join captures c2 on c2.id=s2.capture_id
                        where t.owner_id=? and t.status='candidate' and t.due is ?
                            and abs(julianday(c2.captured_at)-julianday(?))<=2.0""",
                        (owner, due_val, captured)).fetchall()
                    nc_clause = _match_clause_key(clause)
                    for dup_id, dup_title, dup_cid in cand_dups:
                        if has_meta:
                            actor_row = conn.execute("select followup_actor from crm22_task_meta where task_id=?",
                                                     (dup_id,)).fetchone()
                            if actor_row and actor_row[0] != meta["followup_actor"]:
                                continue
                        if _match_clause_key(dup_title) != nc_clause:
                            continue
                        other = conn.execute("select group_name from capture_group_sources where capture_id=?",
                                             (dup_cid,)).fetchone() if has_groups else None
                        if (other[0] if other else None) == channel:
                            tid = dup_id
                            break

            if tid is None:
                nc_clause = _match_clause_key(clause)
                if len(nc_clause) >= 12:
                    from . import group_friends
                    group_map = group_friends.group_source_map(conn)
                    prior = conn.execute("""select t.id,t.title,s2.capture_id,c2.captured_at,d.stamp,d.message_at
                        from commitments t
                        join commitment_sources s2 on s2.task_id=t.id
                        join captures c2 on c2.id=s2.capture_id
                        left join library_documents d on d.capture_id=s2.capture_id and d.slot=s2.slot
                        where t.owner_id=? order by t.id asc, s2.capture_id asc""", (owner,)).fetchall()
                    seen_prior = set()
                    for ptid, ptitle, pcid, pcap_time, pstamp, pwhen in prior:
                        if ptid in seen_prior:
                            continue
                        seen_prior.add(ptid)
                        if _match_clause_key(ptitle or "") != nc_clause:
                            continue
                        if group_map.get(pcid) != channel:
                            continue
                        pstamp, pwhen = (pstamp or "").strip(), (pwhen or "").strip()
                        cstamp, cwhen = (stamp or "").strip(), (when or "").strip()
                        if pstamp and cstamp:
                            same_msg = (pstamp == cstamp)
                        elif pwhen and cwhen:
                            same_msg = (pwhen == cwhen)
                        else:
                            same_msg = None
                        within = conn.execute(
                            "select abs(julianday(?)-julianday(?))<=30.0", (pcap_time, captured)
                        ).fetchone()[0]
                        if same_msg is False or not within:
                            continue
                        tid = ptid
                        break

            if tid is None:
                conn.execute("""insert or ignore into commitments
                    (fingerprint,owner_id,evidence,speaker,event_at,due,title,updated_at)
                    values(?,?,?,?,?,?,?,?)""", (digest, owner, clause, speaker, event, due_val, clause, captured))
                tid = conn.execute("select id from commitments where fingerprint=?", (digest,)).fetchone()[0]

            conn.execute("insert or ignore into commitment_sources values(?,?,?)", (tid, capture_id, slot))
            if has_meta:
                conn.execute("""insert or ignore into crm22_task_meta
                    (task_id,joint,historical_review,followup_actor,due_basis) values(?,?,?,?,?)""",
                    (tid, meta["joint"], meta["historical"], meta["followup_actor"], meta["due_basis"]))
            existing.pop((tid, slot), None)

    if add_only:
        return
    for (tid, slot), state in existing.items():
        if state == "open" and conn.execute(
            "select count(*) from commitment_sources where task_id=?", (tid,)
        ).fetchone()[0] == 1:
            raise ValueError("此操作会移除待办的唯一证据，请先完成或忽略该待办。")
        conn.execute("delete from commitment_sources where task_id=? and capture_id=? and slot=?",
                     (tid, capture_id, slot))


def _completion_hint(conn, item):
    if not item["event_at"]:
        return None
    from .group_friends import group_source_map
    group_ids = group_source_map(conn)
    if group_ids and any(r[0] in group_ids for r in conn.execute(
            "select capture_id from commitment_sources where task_id=?", (item["id"],))):
        return None
    objects = set(OBJECTS.findall(item["evidence"]))
    if not objects:
        return None
    rows = conn.execute("""select m.capture_id,m.message_at,m.body from message_records m
        where m.owner_id=? and m.speaker=? and julianday(m.message_at)>julianday(?)
        order by julianday(m.message_at) desc limit 100""",
        (item["owner_id"],item["speaker"],item["event_at"]))
    for cid, at, body in rows:
        if cid in group_ids:
            continue
        for part in re.split(r"[。；;！!\n]",body):
            if (FINISHED.search(part) and objects.intersection(OBJECTS.findall(part))
                    and not re.search(r"[?？]|没有|尚未|还没|是否|未完成|未发",part)):
                return dict(capture_id=cid, message_at=at, excerpt=part[:160])
    return None


def list_tasks(db, *, status="all", query="", page=1, as_of=None, projections=None):
    states = STATES if projections is None else (*STATES,"waiting","promised","scheduled")
    if status not in (*states,"all") or type(page) is not int or not 1 <= page <= 1000000:
        raise ValueError("无效的待办状态或页码。")
    if not isinstance(query,str) or len(query)>200:
        raise ValueError("请使用不超过 200 字的关键词。")
    today = (parse_datetime(as_of).date() if as_of else date.today()).isoformat()
    result = dict(items=[],counts=dict.fromkeys(states,0),overdue=0,total=0,page=page,more=False)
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
        from . import crm
        hidden = crm.hidden_names(conn)
        progress_map = load_progress_map(conn)
        args = dict(q=query.strip(), status=status,today=today,skip=(page-1)*40)
        rows = conn.execute("""select t.id,t.owner_id,t.evidence,t.speaker,t.event_at,t.due,t.title,t.actor,
            t.status,t.revision,t.updated_at,p.name as owner,coalesce(a.name,p.name) as name,
            (select count(*) from commitment_sources s where s.task_id=t.id) as source_count,
            (select max(capture_id) from commitment_sources s where s.task_id=t.id) as capture_id"""
            +base+"""
            order by case t.status when 'open' then 0 when 'candidate' then 1 else 2 end,
            t.due is null,t.due,t.id desc""",args).fetchall()
        visible_rows = [row for row in rows if row["owner"] not in hidden and row["name"] not in hidden]
        if projections is not None:
            visible_rows = [dict(row,**{k:v for k,v in projections[row["id"]].items()
                            if k in ("status","stage","stored_status","status_label","next_step","decision","resolution_ref","agreement")})
                            for row in visible_rows if row["id"] in projections]
        for row in visible_rows:
            st = row["status"]
            result["counts"][st] += 1
            if st == "open" and row["due"] and row["due"] < today:
                result["overdue"] += 1
        filtered_rows = [row for row in visible_rows if status == "all" or row["status"] == status]
        result["total"] = len(filtered_rows)
        result["more"] = result["total"] > page*40
        for row in filtered_rows[args["skip"]:args["skip"]+40]:
            item = dict(row)
            prog = progress_map.get(int(row["id"]), {})
            item["progress_status"] = prog.get("progress_status", "")
            item["progress_note"] = prog.get("progress_note", "")
            item["progress_updated_at"] = prog.get("progress_updated_at")
            item["overdue"] = bool(item["status"]=="open" and item["due"] and item["due"]<today)
            item["hint"] = _completion_hint(conn,item) if item["status"]=="open" else None
            result["items"].append(redact_payload(item))
    return result


def validate_transition(action, state, actor, progress):
    if action in ("progress","update") and (state == "open" or action == "progress") and actor not in ("me", "other"):
        raise ValueError("进行中的待办需明确责任人。")
    expected = {"complete":"done", "ignore":"cancelled", "reopen":"not_started"}
    if progress is not None and action in expected and progress != expected[action]:
        raise ValueError("进展与待办状态不一致。")
    if progress in ("done", "cancelled") and action not in ("complete","ignore"):
        raise ValueError("完成或取消请分别使用 complete 或 ignore。")


def projected_transition(task, action):
    """Permit explicit user actions on a still-current derived state."""
    if not task or task.get("stored_status")!="candidate" or task.get("revision"):
        return False
    if action=="reopen":
        return task["status"] in ("done","ignored")
    return action in ("complete","postpone") and task["status"] in ("waiting","promised")


def update_task(db, *, task_id, revision, action, confirmed=False, confirmation_text="",
                actor=None, due=None, title=None, progress_status=None, progress_note=None):
    from .store import connect, now_iso
    if confirmed is not True or confirmation_text != CONFIRMATION:
        raise ValueError("请明确确认这一次待办变更。")
    if (type(task_id) is not int or type(revision) is not int or not isinstance(action,str)
            or action not in TRANSITIONS or not Path(db).is_file()):
        raise ValueError("待办或操作无效。")
    status_val, note_val = normalize_progress(progress_status, progress_note)
    if due not in (None,""):
        if not isinstance(due,str) or not re.fullmatch(r"\d{4}-\d\d-\d\d",due):
            raise ValueError("截止日请使用 YYYY-MM-DD。")
        date.fromisoformat(due)
    if action not in ("confirm", "progress") and (actor is not None or title is not None):
        raise ValueError("只能在确认或更新进展时指定责任人和事项。")
    if action not in ("confirm", "progress", "postpone") and due is not None:
        raise ValueError("此操作不能修改截止日。")
    if action == "progress" and all(v is None for v in (status_val, note_val, actor, due, title)):
        raise ValueError("更新进展时请至少提供进展状态、进展备注、责任人、截止日或事项之一。")
    with connect(db) as conn:
        conn.execute("begin immediate")
        if not conn.execute("select 1 from sqlite_master where type='table' and name='commitments'").fetchone():
            raise ValueError("请先用 upgrade-copy 建立 v1.7 资料库副本。")
        row = conn.execute("select * from commitments where id=?", (task_id,)).fetchone()
        if not row or row["revision"] != revision:
            raise ValueError("记录已变化，请刷新。")
        allowed, new_state = TRANSITIONS[action]
        derived = None
        if row["status"] not in allowed:
            if row["status"]=="candidate" and action in ("complete","postpone","reopen"):
                from .contact_directory import read_directory
                derived = next((t for t in read_directory(db)["crm"]["tasks"] if t["task_id"]==task_id),None)
            if not projected_transition(derived,action):
                raise ValueError("当前状态不允许该操作。")
        if action == "confirm":
            if actor not in ("me","other"):
                raise ValueError("请明确责任人是我还是对方。")
        elif action == "progress" and actor is not None and actor not in ("me", "other", "unknown"):
            raise ValueError("责任人须为 me、other 或 unknown。")
        if title is not None and (not isinstance(title,str) or not 1<=len(title.strip())<=220):
            raise ValueError("请填写 1 至 220 字的事项。")
        if action == "postpone" and (not due or due <= (row["due"] or "")):
            raise ValueError("请填写晚于原截止日的新日期。")
        new_due = row["due"] if due is None else due or None
        owner = actor if actor is not None else row["actor"]
        if derived:
            owner=derived["suggested_actor"]
        if action == "reopen":
            owner = "unknown"
        validate_transition(action, row["status"], owner, status_val)
        text = title.strip() if title else row["title"]
        now = now_iso()
        prev_prog = load_progress_map(conn).get(int(task_id), {})
        if status_val is not None:
            final_prog_status = status_val
        elif action == "complete":
            final_prog_status = "done"
        elif action == "ignore":
            final_prog_status = "cancelled"
        elif action == "reopen":
            final_prog_status = "not_started"
        else:
            final_prog_status = prev_prog.get("progress_status", "")
        final_prog_note = note_val if note_val is not None else prev_prog.get("progress_note", "")
        conn.execute("""update commitments set status=?,actor=?,due=?,title=?,revision=revision+1,
            updated_at=? where id=?""",(new_state,owner,new_due,text,now,task_id))
        conn.execute("""insert into commitment_events(task_id,action,revision,actor,title,due,created_at)
            values(?,?,?,?,?,?,?)""",(task_id,action,revision+1,owner,text,new_due,now))
        if final_prog_status or final_prog_note or status_val is not None or note_val is not None:
            ensure_progress_table(conn)
            conn.execute("""insert into commitment_progress(task_id,progress_status,progress_note,updated_at)
                values(?,?,?,?) on conflict(task_id) do update set
                progress_status=excluded.progress_status,progress_note=excluded.progress_note,
                updated_at=excluded.updated_at""", (task_id, final_prog_status, final_prog_note, now))
    return {"id":task_id,"status":new_state,"revision":revision+1,"due":new_due,"actor":owner,
            "progress_status":final_prog_status,"progress_note":final_prog_note}


def dispatch(db, operation, payload):
    if operation == "list":
        if set(payload) - {"status", "query", "page"}:
            raise ValueError("未知的待办筛选字段。")
        return list_tasks(db, **payload)
    if operation != "update" or set(payload) - {
        "task_id", "revision", "action", "confirmed", "confirmation_text", "actor", "due", "title",
        "progress_status", "progress_note",
    } or not {"task_id", "revision", "action"} <= set(payload):
        raise ValueError("请提供待办编号、版本和操作。")
    return update_task(db, **payload)
