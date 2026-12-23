"""WSA's read-only, evidence-qualified contact directory for consumer applications."""
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import re
import sqlite3

from . import direct, proactive, crm, crm22, structuring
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
        select a.cid,a.title,c.captured_at,c.source,d.body,p.name as owner,c.person_id as person_id,
               coalesce(t.name,a.title) as display_name, coalesce(l.primary_id,c.person_id) as resolved_person_id,
               l.member_id as link_member_id, l.primary_id as link_primary_id, i.interaction_at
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


def _message_text(body, title):
    """Keep short replies and multi-line bubbles, but exclude interface and file-card chrome text."""
    from .timeline import filter_file_fragment_lines
    lines = []
    for raw in filter_file_fragment_lines(body).splitlines():
        line = raw.strip()
        if (not line or line == title or _crm_content_noise(line) or CLOCK.fullmatch(normalized(line))
                or re.search(r'^(?:我是|我通过|来自|通过|你通过|对方通过|你已添加).{0,15}群|群聊[“「【"]|群公告|群成员', line)
                or re.search(r'微信电脑版|微信网页版|^发送$|^搜索$|长按触控板|^语音输入$', line)):
            continue
        lines.append(line)
    return redact_text("\n".join(lines))


def conversation_events(conn, groups):
    return _conversation(conn, groups)


def _conversation(conn, groups):
    """Keep capture order and, within each frame, top-to-bottom bubble order."""
    from .timeline import frames, Stream
    by_id = {r["cid"]: r for rows in groups.values() for r in rows}
    stream = Stream()
    seen_frames = set()
    messages = defaultdict(list)

    id_counters = defaultdict(int)
    cap_state = {}

    def append(row, text, direction, *, anchor=None, inferred=False, anchor_raw=None, salt=""):
        body = _message_text(text, row["title"])
        if not body:
            return None
        info = structuring.classify(body)
        if info["kind"] in ("system", "file"):
            return None
        sp_name = (row["display_name"] if "display_name" in row.keys() else row["title"]) or row["title"]
        speaker = {"incoming": sp_name, "outgoing": "我", "unknown": "发送者待确认"}[direction]
        basis = anchor[1] if anchor else "unknown"
        quality = "clock_only" if basis == "inferred_day" else basis
        summary = redact_text(info["summary"])
        ikey = (row["cid"], info["kind"], direction, summary, anchor_raw or "")
        occ = id_counters[ikey]
        id_counters[ikey] += 1
        messages[row["cid"]].append(dict(
            captured_at=row["captured_at"], source_chat=row["title"], speaker=speaker,
            direction=direction, inferred=inferred, summary=summary,
            time_anchor=anchor[0] if anchor else None, time_basis=basis,
            kind=info["kind"], body=summary if info["kind"] in ("text", "quote") else "",
            quote_text=redact_text(info["quote_text"]) if info["quote_text"] else None,
            extractable=info["extractable"], anchor_raw=anchor_raw,
            time_quality=quality, message_at=None,
            evidence_id=structuring.message_id(row["person_id"], info["kind"], summary, direction, anchor_raw, occ, salt),
        ))
        return summary

    for cid, owner, _, at, batch in frames(conn):
        if cid not in by_id or not batch:
            continue
        seen_frames.add(cid)
        overlap = stream.add(owner, at, batch)
        from difflib import SequenceMatcher
        from .timeline import normalized as _tn
        row_meta = by_id[cid]
        person_id = row_meta["person_id"]
        try:
            cap_ts = parse_datetime(row_meta["captured_at"]).timestamp()
        except (ValueError, TypeError, OSError):
            cap_ts = None
        st = cap_state.get(person_id)
        if st is None or st["cur_cid"] != cid:
            st = {
                "cur_cid": cid, "ts": cap_ts,
                "prev_cid": st["cur_cid"] if st else None,
                "prev_ts": st["ts"] if st else None,
                "prev_lines": st["cur_lines"] if st else [],
                "prev_bubbles": st["cur_bubbles"] if st else [],
                "cur_lines": [], "cur_bubbles": [],
            }
            cap_state[person_id] = st
        dedupe_ok = (st["prev_cid"] is not None and st["prev_cid"] != cid
                     and st["prev_ts"] is not None and cap_ts is not None
                     and abs(cap_ts - st["prev_ts"]) <= 120)

        for index, bubble in enumerate(batch):
            if index in overlap:
                continue
            direction = bubble.direction
            b_body = bubble.body
            if getattr(bubble, "kind", "text") != "text":
                emitted = append(row_meta, b_body, direction, anchor=bubble.anchor, inferred=True,
                                 anchor_raw=getattr(bubble, "anchor_raw", None))
                if emitted:
                    st["cur_bubbles"].append((_tn(emitted), direction, re.findall(r"\d+", _tn(emitted))))
                continue

            cleaned = _message_text(b_body, row_meta["title"])
            if not cleaned:
                continue
            norm_b = _tn(cleaned)
            digs = re.findall(r"\d+", norm_b)
            if dedupe_ok:
                dup = False
                for p_norm, p_dir, p_digs in st["prev_bubbles"]:
                    if p_dir != direction or p_digs != digs:
                        continue
                    if norm_b == p_norm or (len(norm_b) >= 20 and SequenceMatcher(None, norm_b, p_norm, autojunk=False).ratio() >= .93):
                        dup = True
                        break
                if dup:
                    continue
                lines = [ln for ln in cleaned.splitlines() if ln.strip()]
                norms = [_tn(ln) for ln in lines]
                prev_ls = st["prev_lines"]
                cut = 0
                for k in range(min(len(lines), len(prev_ls)), 0, -1):
                    if k == 1 and len(norms[0]) < 6:
                        continue
                    seg = prev_ls[-k:]
                    if [x[0] for x in seg] == norms[:k] and all(x[1] == direction for x in seg):
                        cut = k
                        break
                if cut >= len(lines) and cut > 0:
                    continue
                if cut > 0:
                    cleaned = "\n".join(lines[cut:])
            emitted = append(row_meta, cleaned, direction, anchor=bubble.anchor, inferred=True,
                             anchor_raw=getattr(bubble, "anchor_raw", None))
            if emitted:
                st["cur_bubbles"].append((_tn(emitted), direction, re.findall(r"\d+", _tn(emitted))))
                for ln in emitted.splitlines():
                    t = _tn(ln)
                    if t:
                        st["cur_lines"].append((t, direction))

    for cid, row in by_id.items():
        if cid in seen_frames:
            continue
        # No usable geometry (manual entries, reviewed text, legacy records).
        # Never infer authorship from a pronoun or the owner of a capture.
        cleaned_body = _message_text(row["body"], row["title"])
        if row["source"] in ("manual", "dashboard-text"):
            for line in cleaned_body.splitlines():
                direction = "unknown"
                match = re.match(r"^\s*(我|" + re.escape(row["title"]) + r")\s*[:：]\s*(.+)$", line)
                if match:
                    direction = "outgoing" if match[1] == "我" else "incoming"
                    line = match[2]
                append(row, line, direction, salt=row["captured_at"])
        else:
            from .timeline import CLOCK as _CLOCK, normalized as _tnorm
            blocks: list[str] = []
            cur: list[str] = []
            for ln in cleaned_body.splitlines():
                t = ln.strip()
                if not t:
                    continue
                m_sp = re.match(r"^\s*(我|" + re.escape(row["title"]) + r")\s*[:：]\s*(.+)$", t)
                if m_sp or _CLOCK.fullmatch(_tnorm(t)):
                    if cur:
                        blocks.append("\n".join(cur))
                        cur = []
                    if m_sp:
                        blocks.append(t)
                    continue
                cur.append(t)
            if cur:
                blocks.append("\n".join(cur))
            for b in blocks:
                direction = "unknown"
                line = b
                m_sp = re.match(r"^\s*(我|" + re.escape(row["title"]) + r")\s*[:：]\s*(.+)$", b)
                if m_sp:
                    direction = "outgoing" if m_sp.group(1) == "我" else "incoming"
                    line = m_sp.group(2)
                append(row, line, direction, salt=row["captured_at"])
    return messages


def _directory(conn, path, now, requested):
    groups_all = defaultdict(list)
    for row in _eligible(conn, path):
        groups_all[row["display_name"]].append(row)
    confirmed_links = set()
    if conn.execute("select 1 from sqlite_master where type='table' and name='contact_link_confirmations'").fetchone():
        confirmed_links = {(r[0], r[1]) for r in conn.execute("select member_id,primary_id from contact_link_confirmations")}
    metadata = _crm_enrichment_map(conn)
    from . import friend_card as _fc
    friend_cards_all, _ = _fc.directory_friend_cards(conn)
    cards_meta = []
    for name, rows in groups_all.items():
        fields = metadata.get(name, {})
        cards_meta.append(dict(name=name, remark=fields.get("remark") or "",
                              person_ids={r["person_id"] for r in rows},
                              resolved_person_ids={(r["resolved_person_id"] if "resolved_person_id" in r.keys() else r["person_id"]) for r in rows}))
    card_to_contact = _fc.match_friend_cards_to_contacts(friend_cards_all, cards_meta)
    card_pub_by_id = {c["card_id"]: c for c in friend_cards_all}
    contact_card_map = {}
    for cid, cname in card_to_contact.items():
        if cid in card_pub_by_id:
            contact_card_map[cname] = card_pub_by_id[cid]

    groups = groups_all if requested is None else ({requested: groups_all[requested]} if requested in groups_all else {})
    messages = _conversation(conn, groups) if groups else {}
    tasks = crm.task_view(conn, groups, messages, now.date().isoformat())
    by_name = defaultdict(list)
    for task in tasks:
        by_name[task["name"]].append(task)
    # Only WSA's private evidence may influence recommendations. Do not use
    # scores or summaries computed over the mixed legacy people directory.
    actions = {r["name"]: r for r in proactive._brief(conn, now)["items"]}
    cards = []
    active = followups = count = 0
    for name, rows in groups.items():
        ids = {r["cid"] for r in rows}
        count += len(ids)
        manual = any(r["source"] in ("manual", "dashboard-text") for r in rows)
        timeline = [ev for row in reversed(rows) for ev in messages[row["cid"]]]
        preview_texts = [e["summary"] for e in timeline if e["kind"] in ("text", "quote") and e["summary"]]
        preview = ("；".join(preview_texts[-2:])[:160] if preview_texts else "暂无可展示的私聊摘要")
        total = len(timeline)
        if requested is None:
            timeline = [dict(ev, summary=ev["summary"][:160]) for ev in timeline[-12:]]
        times = [parse_datetime(r["interaction_at"]) for r in rows if r["interaction_at"]]
        last = max(times, default=None)
        active += int(last is not None and now-timedelta(days=7) <= last <= now)
        action = actions.get(name)
        next_action = {"action": ""}
        if action and (action.get("capture_id") is None or action["capture_id"] in ids):
            next_action = dict(action=action["action"],why=action["reason"],draft=action["draft"])
            followups += 1
        fields = metadata.get(name, {})
        person_ids = {(r["resolved_person_id"] if "resolved_person_id" in r.keys() else r["person_id"]) for r in rows}
        unconfirmed_link = any(
            ("link_member_id" in r.keys()) and r["link_member_id"] is not None
            and (r["link_member_id"], r["link_primary_id"]) not in confirmed_links
            for r in rows)
        identity_warn = bool(len(person_ids) > 1 or unconfirmed_link)
        linked_tasks = by_name[name]
        tag_list = crm.tags(fields.get("tags",""))
        _fc_match = contact_card_map.get(name)
        cards.append(dict(name=name, kind="direct", is_valid_contact=True,
                          tag_list=[redact_text(t) for t in tag_list], tasks=linked_tasks,
                          missing_fields=[k for k in ("category","tags","notes") if not fields.get(k,"").strip()],
                          open_count=sum(t["status"]=="open" for t in linked_tasks),
                          candidate_count=sum(t["status"]=="candidate" for t in linked_tasks),
                          contact_status="manual_entry" if manual else "direct_evidence",
                          interaction_known=last is not None,
                          identity_warning="同名显示名对应多个联系人记录，请核对" if identity_warn else "",
                          kind_label="手动录入" if manual else "私聊识别",
                          last_seen_at=rows[0]["captured_at"], last_interaction_at=last.isoformat() if last else None,
                          interaction_count=len(ids), summary=preview, timeline=timeline, message_count=total,
                          next_action=next_action, source_chats=list(dict.fromkeys(r["title"] for r in rows)),
                          **{field: redact_text(fields.get(field,"")) for field in (*crm.FIELDS,"tags")}))
        if _fc_match is not None:
            cards[-1]["friend_card"] = _fc_match
    unknown_interaction = sum(1 for c in cards if not c["interaction_known"])
    stats = dict(contacts=len(cards), interactions=count, captures=count, active_7d=active,
                 active_7d_confirmed=active, interaction_unknown_count=unknown_interaction, followups=followups)
    capabilities = crm22.capabilities(conn)
    return dict(policy=POLICY, generated_at=now.isoformat(timespec="seconds"), capabilities=capabilities, friend_cards=friend_cards_all,
                crm=dict(stats=stats, contacts=cards, tasks=tasks, capabilities=capabilities,
                         friend_cards=friend_cards_all, **crm.dimensions(cards)),
                overview=dict(counts=dict(contacts=len(cards),captures=count)),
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
            result = _directory(conn, path, datetime.now().astimezone(), name)
    finally:
        direct.ACTIVE.reset(token)
    if name is None:
        return result
    return {"policy": POLICY, "contact": next((r for r in result["crm"]["contacts"] if r["name"]==name), None)}
