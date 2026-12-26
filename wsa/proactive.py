"""Local daily brief. Explicit commitments come before inferred follow-ups."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3
from . import direct
import re
import hashlib

from .commitments import _completion_hint, OBJECTS
from .layout import UNASSIGNED
from .memory_cards import _evidence, _key
from .parser import extract_signals, is_noise_line
from .privacy import redact_payload
from .profiles import is_group_chat_name
from .suggestions import _evidence_query, _soften_draft
from .timefmt import parse_datetime

CONFIRM = "record brief feedback"
ACTIONS = ("tomorrow", "week", "dismiss", "gentler", "useful")
DEFAULT_TIME = "09:00"
# Zero clears the indicator. A ready but empty brief must not imply a contact.
EMPTY_READY = -1
_RESOLVED = re.compile(r"(?:已(?:经)?|刚刚?|后来|现在|终于)(?:给[你您我])?(?:回复|回了|答复|处理|解决|确认|搞定)|(?:无需|不用|不必|别再)(?:再)?(?:回复|回答|答复|跟进)|(?:回复|答复|处理|解决)好了")
_DIRECT = re.compile(
    r"(?:^|[，。？！、,;；：:\s])(?:[你您](?:这边)?(?:之前|上次|一直|怎么|好像|是不是|都|又|还|也|至今|仍然|可能|忘了)*"
    r"(?:没回复|未回复|欠回复|(?:没回|忘了回)(?=我|消息|邮件|信息|微信|信|电话|复))|我(?:还|一直|之前|上次|都|仍然|也)*(?:没回复|未回复|没回|忘了回)[你您])"
)


def _reply_signals(text):
    """Require direct evidence for a reply reminder, especially in reported speech."""
    if _RESOLVED.search(text):
        return set()
    signals = {s.kind for s in extract_signals(text)}
    if "needs_reply" in signals and not _DIRECT.search(text):
        return set()
    return signals


def _clock(now=None):
    return now.astimezone() if now else datetime.now().astimezone()


def _private(name):
    return name not in UNASSIGNED and not is_group_chat_name(name) and not is_noise_line(name)


def _empty(now):
    return dict(date=now.date().isoformat(), generated_at=now.isoformat(timespec="seconds"),
                counts=dict(overdue=0, due_today=0, waiting=0, replies=0, review=0),
                items=[], remaining=0, deferred=0)


def _brief(conn, now):
    from . import crm, memory_cards
    memory_cards._check(conn)
    result = _empty(now)
    counts = result["counts"]
    today = now.date()
    tomorrow = (today + timedelta(days=1)).isoformat()
    stamp = now.isoformat()
    hidden = crm.hidden_names(conn)
    people = {r[0]: (r[1], r[2]) for r in conn.execute(
        """select p.id,p.name,coalesce(l.primary_id,p.id) from people p
           left join contact_links l on l.member_id=p.id""")}
    blocked, quiet, tone, previous = set(), set(), {}, {}
    for pid, (pname, primary_id) in people.items():
        if pname in hidden or people.get(primary_id, ("",))[0] in hidden:
            blocked.add(primary_id)
    for row in conn.execute("""select p.id,f.action,f.until_at,f.created_at
             from contact_feedback f join people p on p.name=f.person_name
             where julianday(f.created_at)<=julianday(?) order by julianday(f.created_at),f.id""", (stamp,)):
        contact = people[row[0]][1]
        if row[1] == "do_not_contact":
            blocked.add(contact)
        elif row[1] == "snooze" and row[2] and parse_datetime(row[2]) > now:
            quiet.add(contact)
        elif row[1] in ("wrong_person", "mark_done", "not_relevant", "already_close"):
            previous[contact] = parse_datetime(row[3])
        elif row[1] in ("too_pushy", "good_draft"):
            tone[contact] = "gentler" if row[1] == "too_pushy" else "useful"

    snoozed = set()
    if conn.execute("select 1 from sqlite_master where type='table' and name='brief_feedback'").fetchone():
        for row in conn.execute("""select owner_id,item_key,action,resume_on from brief_feedback
                where julianday(created_at)<=julianday(?) order by id""", (stamp,)):
            if row[2] in ("gentler","useful"):
                tone[people[row[0]][1]] = row[2]
            elif row[2] == "dismiss" or row[3] > result["date"]:
                snoozed.add(row[1])

    ranked = []
    def offer(owner, kind, ref, version, priority, action, reason, evidence, capture, at,
              draft="", due=None, actor=None):
        name, contact = people[owner]
        primary = people[contact][0]
        if not _private(name) or not _private(primary) or contact in blocked:
            return
        # Bind feedback to the reviewed evidence and current contact mapping.
        fingerprint = hashlib.sha256(str((contact,evidence,capture)).encode()).hexdigest()[:16]
        key = f"{kind}-{owner}-{ref}-{version}-{fingerprint}"
        if contact in quiet or key in snoozed:
            result["deferred"] += 1
            return
        if kind != "task" and at and contact in previous and previous[contact] >= parse_datetime(at):
            return
        preference = tone.get(contact)
        if draft and preference == "gentler":
            draft = _soften_draft(draft)
        if kind != "task":
            priority += {"gentler":-5, "useful":3}.get(preference,0)
        ranked.append(dict(key=key,kind=kind,ref=ref,revision=version,owner_id=owner,contact_id=contact,
                           name=primary,owner=name,action=action,reason=reason,evidence=evidence[:180],
                           capture_id=capture,event_at=at,draft=draft,actor=actor,due=due,
                           tone=preference,priority=priority))

    from .group_friends import group_source_map
    group_ids = group_source_map(conn)
    # Unconfirmed candidates are a review count, never a reason to contact anyone.
    counts["review"] = conn.execute("select count(*) from commitments where status='candidate'").fetchone()[0]
    for task in conn.execute("""select t.*,
          (select max(capture_id) from commitment_sources where task_id=t.id) as capture_id
          from commitments t where status='open' order by due is null,due,id"""):
        if task["capture_id"] in group_ids:
            continue
        due = task["due"]
        mine = task["actor"] == "me"
        late = bool(due and due < result["date"])
        counts["overdue"] += int(late)
        counts["due_today"] += int(due == result["date"])
        counts["waiting"] += int(not mine)
        if due and due > tomorrow:
            continue
        if not mine and due == tomorrow:
            continue
        priority = (110 if late else 100 if due == result["date"] else 78 if due else 60) - (0 if mine else 10)
        label = "已逾期" if late else "今天到期" if due == result["date"] else "明天到期" if due else "未设截止日"
        action = "履行承诺" if mine else "核对对方进展"
        reason = f"{label} · {task['title']}"
        subject = OBJECTS.search(task["title"])
        topic = subject[0] if subject else "上次约好的事"
        draft = (f"关于{topic}，我想和你同步一下进度。" if mine else
                 f"上次说的{subject[0] if subject else '事'}，方便时能否同步一下进展？")
        hint = _completion_hint(conn, task)
        capture, excerpt, event = task["capture_id"], task["evidence"], task["event_at"]
        if hint and parse_datetime(hint["message_at"]) <= now:
            action, draft = "核对完成线索", ""
            capture, excerpt, event = hint["capture_id"], hint["excerpt"], hint["message_at"]
        offer(task["owner_id"],"task",task["id"],task["revision"],priority,action,reason,
              excerpt,capture,event,draft,due,task["actor"])

    # Inspect only the latest eligible direct interaction per linked contact.
    # A newer message supersedes a stale unanswered-question inference.
    latest = set()
    query = _evidence_query(conn)
    for row in conn.execute(query + """ and (i.interaction_at is not null or (i.capture_id is null and c.source='manual'))
             and julianday(?) - julianday(event_at) between 0 and 7
             and not exists(select 1 from library_dirty where capture_id=c.id)
             and not exists(select 1 from library_documents d where d.capture_id=c.id and d.zone='待确认')
             order by julianday(event_at) desc,c.id desc""", (stamp,7,stamp)):
        owner = row["person_id"]
        contact = people[owner][1]
        if contact in latest or not _private(row["chat_name"]) or not _private(people[contact][0]):
            continue
        latest.add(contact)
        if contact in blocked or conn.execute("select 1 from commitment_sources where capture_id=? limit 1",
                                               (row["id"],)).fetchone():
            continue
        signals = _reply_signals(row["clean_text"])
        if "needs_reply" in signals or "question" in signals:
            explicit = "needs_reply" in signals
            counts["replies"] += 1
            offer(owner,"reply",row["id"],0,90 if explicit else 65,"核对是否需要回复",
                  "最近互动提到未回复" if explicit else "最近互动有问句，方向待核对",
                  row["clean_text"],row["id"],row["event_at"],"关于上次聊的事，我想再和你确认一下。")

    for fact in conn.execute("""select * from contact_memories where category='next' and archived=0
             and (expires_on is null or expires_on>=?) and julianday(updated_at)<=julianday(?)""",
             (result["date"],stamp)):
        if fact["capture_id"]:
            r = _evidence(conn, fact["capture_id"],fact["owner_id"])
            if not r or _key(r)!=fact["evidence_key"]:
                continue
        offer(fact["owner_id"],"memory",fact["id"],fact["revision"],50,"延续上次话题",
              "来自你确认的下次交流计划",fact["content"],fact["capture_id"],fact["updated_at"],
              "上次聊到的事，你这边最近怎么样？")
    ranked.sort(key=lambda r:(-r["priority"], r["due"] or "9999-12-31", r["contact_id"], -r["ref"]))
    best = {}
    for item in ranked:
        best.setdefault(item["contact_id"],item)
    result["remaining"] = max(0,len(best)-3)
    result["items"] = list(best.values())[:3]
    return redact_payload(result)


def daily(db, now=None):
    path = Path(db).resolve()
    now = _clock(now)
    if not path.is_file():
        return _empty(now)
    with closing(direct.connect(path.as_uri()+"?mode=ro",uri=True,timeout=2)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("pragma trusted_schema=off")
        conn.execute("pragma query_only=on")
        conn.execute("begin")
        return _brief(conn,now)


def respond(db, *, key, action, confirmed=False, confirmation_text="", now=None):
    from .store import init_db, connect
    if confirmed is not True or confirmation_text != CONFIRM:
        raise ValueError("需明确确认本次简报反馈。")
    if action not in ACTIONS or not isinstance(key,str) or not Path(db).is_file():
        raise ValueError("无效的简报操作。")
    now = _clock(now)
    init_db(db)
    with connect(db) as conn:
        conn.execute("begin immediate")
        item = next((r for r in _brief(conn,now)["items"] if r["key"]==key),None)
        if not item:
            raise ValueError("建议已变化，请刷新后再操作。")
        if action in ("gentler","useful") and not item["draft"]:
            raise ValueError("此项没有可评价的草稿。")
        if action == "dismiss" and item["kind"] == "task":
            raise ValueError("已确认的待办只能稍后提醒，请到承诺与待办核对或完成。")
        days = {"tomorrow":1,"week":7}.get(action)
        until = (now.date()+timedelta(days=days)).isoformat() if days else None
        refs = {item["kind"]:item["ref"]}
        conn.execute("""insert into brief_feedback
             (owner_id,item_key,action,resume_on,created_at,task_id,memory_id,capture_id)
             values(?,?,?,?,?,?,?,?)""",(item["owner_id"],key,action,until,now.isoformat(timespec="seconds"),
                                        refs.get("task"),refs.get("memory"),refs.get("reply")))
    return dict(key=key,action=action,resume_on=until)


def dispatch(db, payload):
    if not payload:
        return daily(db)
    allowed = {"key","action","confirmed","confirmation_text"}
    if set(payload) != allowed:
        raise ValueError("请提供当前建议编号、反馈动作与明确确认。")
    return respond(db, **payload)


class BriefReminder:
    """Count-only menu indicator. The local dashboard starts only after a click."""
    def __init__(self, db, log):
        from threading import Lock
        self.db = db
        self.log = log
        self.lock = Lock()
        self.read_date = None
        self.last_check = None
        self.server = None
        self.closed = False
        self.pending = None

    def tick(self, menu, brief_at, *, paused=False, now=None):
        from threading import Thread
        current = _clock(now)
        day = current.date()
        active = (not paused and brief_at != "off" and current.strftime("%H:%M") >= brief_at)
        with self.lock:
            if self.closed:
                return
            if not active or self.read_date == day:
                self.pending = self.last_check = None
                menu.badge(0)
                return
            check = (day, brief_at, current.hour, current.minute // 15)
            if self.last_check == check:
                return
            self.last_check = check
            self.pending = check
        Thread(target=self._refresh, args=(menu,current,check),daemon=True).start()

    def _refresh(self, menu, current, check):
        try:
            report = daily(self.db,current)
            count = len(report["items"]) or EMPTY_READY
        except (ValueError,OSError,sqlite3.Error) as exc:
            self.log("brief",type(exc).__name__)
            count = 0
        with self.lock:
            if not self.closed and self.pending == check and self.read_date != current.date():
                menu.badge(count)
                self.pending = None

    def open(self, menu):
        import webbrowser
        from threading import Thread
        from .web import DashboardHTTPServer, DashboardHandler
        from .settings import resolve_captures_dir
        with self.lock:
            if self.closed:
                return
            if self.server is None:
                self.server = DashboardHTTPServer(("127.0.0.1",0),DashboardHandler,db_path=self.db,
                    captures_dir=resolve_captures_dir(self.db),log_file=self.db.parent/"watch.log")
                Thread(target=self.server.serve_forever,daemon=True).start()
            url = f"http://127.0.0.1:{self.server.server_port}/#today"
        if webbrowser.open(url):
            with self.lock:
                self.read_date = _clock().date()
                menu.badge(0)
        else:
            self.log("brief","browser unavailable")

    def close(self):
        with self.lock:
            self.closed = True
            server = self.server
        if server:
            server.shutdown()
            server.server_close()
