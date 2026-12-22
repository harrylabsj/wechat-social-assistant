"""WSA's read-only, evidence-qualified contact directory for consumer applications."""
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import re
import sqlite3

from . import direct, proactive
from .privacy import redact_text
from .timefmt import parse_datetime
from .web import _crm_content_noise, _crm_enrichment_map, _crm_noise_name, load_local_noise_terms
from .timeline import CLOCK, normalized

POLICY = "wsa.direct.v1"


def _summary(body, title):
    """Keep group referral notices and WeChat chrome out of directory previews."""
    lines = []
    for raw in body.splitlines():
        text = raw.strip()
        if (not text or text == title or _crm_content_noise(text) or CLOCK.fullmatch(normalized(text))
                or re.search(r"^(?:我是|我通过|来自|通过|你通过|对方通过|你已添加).{0,15}群|群聊[“「【\"]|群公告|群成员", text)
                or re.search(r"微信电脑版|微信网页版|^发送$|^搜索$|https?://", text)
                or not re.search(r"[一-龥]{2}|[a-zA-Z]{4}", text)):
            continue
        if text not in lines:
            lines.append(text)
    return "；".join(redact_text(line) for line in lines[-2:])[:160] or "暂无可展示的私聊摘要"


def _eligible(conn, path):
    """One row per eligible capture. Never infer eligibility from a people row alone."""
    noise = load_local_noise_terms(path)
    rows = conn.execute("""
        select a.cid,a.title,c.captured_at,c.source,d.body,p.name as owner,
               coalesce(t.name,a.title) as display_name, i.interaction_at
          from allowed a join captures c on c.id=a.cid
          join people p on p.id=c.person_id
          join library_documents d on d.capture_id=c.id and d.zone='正文'
          left join contact_links l on l.member_id=c.person_id
          left join people t on t.id=l.primary_id
          left join capture_interactions i on i.capture_id=c.id
         where trim(d.body)!=''
           and not exists(select 1 from library_dirty where capture_id=c.id)
           and not exists(select 1 from library_documents x where x.capture_id=c.id and x.zone='待确认')
           and (c.source in ('manual','dashboard-text') or exists(
                 select 1 from ocr_observations o where o.capture_id=c.id and (o.bbox_y>=.94 or o.source='vision-right-validated')))
         order by julianday(c.captured_at) desc,c.id desc""")
    for row in rows:
        if all(direct.acceptable(n) and not _crm_noise_name(n, extra=noise)
               for n in (row["title"], row["display_name"])):
            yield row


def _directory(conn, path, now, limit):
    groups = defaultdict(list)
    for row in _eligible(conn, path):
        groups[row["display_name"]].append(row)
    metadata = _crm_enrichment_map(conn)
    # Only WSA's private evidence may influence recommendations. Do not use
    # scores or summaries computed over the mixed legacy people directory.
    actions = {r["name"]: r for r in proactive._brief(conn, now)["items"]}
    cards = []
    active = followups = count = 0
    for name, rows in groups.items():
        ids = {r["cid"] for r in rows}
        count += len(ids)
        manual = any(r["source"] in ("manual", "dashboard-text") for r in rows)
        timeline = []
        for r in rows[:limit]:
            summary = _summary(r["body"], r["title"])
            timeline.append(dict(captured_at=r["captured_at"], source_chat=r["title"],
                                 source="手动录入" if r["source"] in ("manual","dashboard-text") else "私聊采集",
                                 summary=summary))
        times = [parse_datetime(r["interaction_at"]) for r in rows if r["interaction_at"]]
        last = max(times, default=None)
        active += int(last is not None and now-timedelta(days=7) <= last <= now)
        action = actions.get(name)
        next_action = {"action": ""}
        if action and (action.get("capture_id") is None or action["capture_id"] in ids):
            next_action = dict(action=action["action"],why=action["reason"],draft=action["draft"])
            followups += 1
        fields = metadata.get(name, {})
        cards.append(dict(name=name, kind="direct", is_valid_contact=True,
                          contact_status="manual_entry" if manual else "direct_evidence",
                          kind_label="手动录入" if manual else "私聊识别",
                          last_seen_at=rows[0]["captured_at"], last_interaction_at=last.isoformat() if last else None,
                          interaction_count=len(ids), summary=timeline[0]["summary"], timeline=timeline,
                          next_action=next_action, source_chats=list(dict.fromkeys(r["title"] for r in rows)),
                          **{field: redact_text(fields.get(field,"")) for field in ("category","tags","notes")}))
    stats = dict(contacts=len(cards), interactions=count, captures=count, active_7d=active, followups=followups)
    return dict(policy=POLICY, generated_at=now.isoformat(timespec="seconds"),
                crm=dict(stats=stats, contacts=cards), overview=dict(counts=dict(contacts=len(cards),captures=count)),
                outreach=[])


def read_directory(db, *, name=None):
    """An unlisted name never becomes accessible by guessing a detail URL."""
    path = Path(db).resolve()
    token = direct.ACTIVE.set(True)
    try:
        with closing(direct.connect(path.as_uri()+"?mode=ro",uri=True,timeout=3)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("pragma query_only=on")
            conn.execute("begin")
            result = _directory(conn, path, datetime.now().astimezone(), 30 if name is not None else 12)
    finally:
        direct.ACTIVE.reset(token)
    if name is None:
        return result
    return {"policy": POLICY, "contact": next((r for r in result["crm"]["contacts"] if r["name"]==name), None)}
