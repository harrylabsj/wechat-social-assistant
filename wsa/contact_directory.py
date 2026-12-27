"""WSA's read-only, evidence-qualified contact directory for consumer applications."""
from collections import Counter, defaultdict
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


def _eligible(conn, path, *, slim=False):
    """One row per eligible capture. Never infer eligibility from a people row alone."""
    noise = load_local_noise_terms(path)
    sql = """
        select a.cid,a.title,c.captured_at,c.source,{body} as body,p.name as owner,c.person_id as person_id,
               coalesce(t.name,a.title) as display_name, coalesce(l.primary_id,c.person_id) as resolved_person_id,
               l.member_id as link_member_id, l.primary_id as link_primary_id, i.interaction_at, mt.message_at as exact_message_at
          from allowed a join captures c on c.id=a.cid
          join people p on p.id=c.person_id
          join library_documents d on d.capture_id=c.id and d.zone='正文'
          left join contact_links l on l.member_id=c.person_id
          left join people t on t.id=l.primary_id
          left join capture_interactions i on i.capture_id=c.id
          left join message_times mt on mt.capture_id=c.id
         where trim(d.body)!=''
           and not exists(select 1 from library_dirty where capture_id=c.id)
           and not exists(select 1 from library_documents x where x.capture_id=c.id and x.zone='待确认')
           and (c.source in ('manual','dashboard-text') or exists(
                 select 1 from ocr_observations o where o.capture_id=c.id and (o.bbox_y>=.94 or o.source='vision-right-validated')))
         order by julianday(c.captured_at) desc,c.id desc"""
    if slim:
        sql=sql.replace("join library_documents d on d.capture_id=c.id and d.zone='正文'", "")
        sql=sql.replace("trim(d.body)!=''", "exists(select 1 from main.library_documents d where d.capture_id=a.cid and d.zone='正文' and trim(d.body)!='')")
    from . import directory_index
    delta_previews = {}
    if slim and directory_index.valid(conn):
        # Keep existing previews while evaluating only newly captured rows live.
        roster = """select r.cid,r.title,r.captured_at,r.source,null as body,r.owner,r.person_id,
                    r.display_name,r.resolved_person_id,r.link_member_id,r.link_primary_id,
                    r.interaction_at,r.exact_message_at,r.preview from directory_roster r
                    join allowed a on a.cid=r.cid"""
        if conn.execute("select 1 from directory_delta").fetchone():
            delta_previews = directory_index.delta_previews(conn)
            delta = sql.rsplit("order by",1)[0].replace(
                "as exact_message_at", "as exact_message_at, null as preview")
            roster += " union all " + delta + " and a.cid in (select cid from directory_delta)"
        sql = "select * from (" + roster + ") order by julianday(captured_at) desc,cid desc"
    checked={}
    for row in conn.execute(sql.format(body="null" if slim else "d.body")):
        title,display=row["title"],row["display_name"]
        if title not in checked:
            checked[title]=not _crm_noise_name(title,extra=noise) and direct.acceptable(title)
        if display not in checked:
            checked[display]=not _crm_noise_name(display,extra=noise) and direct.acceptable(display)
        if checked[title] and checked[display]:
            if row["cid"] in delta_previews:
                yield dict(row, preview=delta_previews[row["cid"]])
            else:
                yield row


_DRAWER_NOISE_RE = re.compile(
    r"^(?:查找聊天内容|消息免打扰|置顶聊天|折叠该聊天|清空聊天记录|设置当前聊天背景|投诉|\+|添加)$"
)
_UNKNOWN_CARD_CHROME_RE = re.compile(
    r"^(?:[•·●○0OoVv口♥♡↓↑→←C□■△▲◆◇★☆]\s*[，,.:：]?\s*\S{1,16}|[A-Z]{2,5}\s+\S{2,10}|\d{4})$"
)


def _message_text(body, title, *, before_speaker=False):
    """Keep short replies and multi-line bubbles, but exclude interface and file-card chrome text."""
    from .timeline import filter_file_fragment_lines
    lines = []
    for raw in filter_file_fragment_lines(body).splitlines():
        line = raw.strip()
        if (not line or line == title or (_crm_content_noise(line) and not CLOCK.fullmatch(normalized(line)))
                or _DRAWER_NOISE_RE.fullmatch(line) or line == f"{title}添加"
                or re.search(r'^(?:我是|我通过|来自|通过|你通过|对方通过|你已添加).{0,15}群|群聊[“「【"]|群公告|群成员', line)
                or re.search(r'微信电脑版|微信网页版|^发送$|^搜索$|长按触控板|^语音输入$', line)):
            continue
        lines.append(line)
    text = "\n".join(lines)
    return text if before_speaker else redact_text(text)


def conversation_events(conn, groups):
    return _conversation(conn, groups)


def _conversation(conn, groups):
    """Keep capture order and, within each frame, top-to-bottom bubble order."""
    from . import group_friends, speech_time
    from .timeline import frames, Stream
    by_id = {r["cid"]: r for rows in groups.values() for r in rows}
    group_by_cid = group_friends.group_source_map(conn)
    overrides = speech_time.corrections(conn)
    history = defaultdict(list)
    scope = ",".join(str(int(i)) for i in by_id) or "-1"
    for cid,body,speaker,instant,stamp in conn.execute(f"""
            select capture_id,body,speaker,message_at,stamp from library_documents
            where capture_id in ({scope}) and +zone='消息' and stamp!=''
            and message_at is not null order by capture_id,slot"""):
        history[cid].append((body,speaker,instant,stamp))
    group_marks = {}
    if group_by_cid:
        for cid,raw,at in conn.execute("""select c.id,c.raw_text,c.captured_at from captures c
                join capture_group_sources g on g.capture_id=c.id"""):
            if cid in by_id:
                group_marks[cid] = speech_time.group_mark(raw,at)
    stream = Stream()
    seen_frames = set()
    messages = defaultdict(list)

    id_counters = defaultdict(int)
    seen_ids = set()

    def append(row, text, direction, *, anchor=None, inferred=False, anchor_raw=None, salt="", instant=None, original=None):
        body = _message_text(text, row["title"])
        if not body or (row["cid"] in group_marks and CLOCK.fullmatch(normalized(body)) and body == group_marks[row["cid"]][1]):
            return None
        if direction == "unknown" and inferred:
            compact = re.sub(r"[\s\W_]+", "", body)
            if len(compact) <= 2 or _UNKNOWN_CARD_CHROME_RE.fullmatch(body.strip()):
                return None
        info = structuring.classify(body)
        if info["kind"] in ("system", "file"):
            return None
        sp_name = (row["display_name"] if "display_name" in row.keys() else row["title"]) or row["title"]
        speaker = {"incoming": sp_name, "outgoing": "我", "unknown": "发送者待确认"}[direction]
        if not anchor and row["cid"] in group_marks:
            anchor, anchor_raw = group_marks[row["cid"]]
        basis = anchor[1] if anchor else "unknown"
        quality = "clock_only" if basis == "inferred_day" else basis
        summary = redact_text(info["summary"])
        ikey = (row["cid"], info["kind"], direction, summary, anchor_raw or "")
        occ = id_counters[ikey]
        id_counters[ikey] += 1
        # Keep existing references for the first occurrence. Disambiguate
        # equal text replayed as a genuinely new turn in a later capture.
        eid = structuring.message_id(row["person_id"], info["kind"], summary, direction, anchor_raw, occ, salt)
        if eid in seen_ids:
            eid = structuring.message_id(row["person_id"], info["kind"], summary, direction,
                                         anchor_raw, occ, str(row["cid"]))
        seen_ids.add(eid)
        gname = group_by_cid.get(row["cid"])
        event = speech_time.annotate(dict(
            capture_id=row["cid"], captured_at=row["captured_at"], source_chat=gname or row["title"],
            group_name=gname, speaker=speaker,
            direction=direction, inferred=inferred, summary=summary,
            time_anchor=anchor[0] if anchor else None, time_basis=basis,
            kind=info["kind"], body=summary if info["kind"] in ("text", "quote") else "",
            quote_text=redact_text(info["quote_text"]) if info["quote_text"] else None,
            extractable=info["extractable"], anchor_raw=anchor_raw,
            time_quality=quality, message_at=instant or (row["exact_message_at"] if "exact_message_at" in row.keys() else None),
            original_stamp=original, evidence_id=eid,
        ))
        messages[row["cid"]].append(event)
        return summary

    history_frames = set()
    overlap_frames=[]
    # Manual/history-only selections never require an OCR viewport or global calibration.
    needs_frames = any(r["source"] in ("watch","workbuddy-watch","ocr","reprocess")
                       for r in by_id.values())
    for cid, owner, _, at, batch in (frames(conn,include_ids=by_id) if needs_frames else ()):
        if cid not in by_id:
            continue
        if not batch:
            # Never recover cropped-off text from the raw transcript of an occluded frame.
            if sum(label in by_id[cid]["body"] for label in ("查找聊天内容","消息免打扰","置顶聊天","清空聊天记录","折叠该聊天"))>=3:
                seen_frames.add(cid)
            continue
        seen_frames.add(cid)
        if speech_time.old_viewport(batch, at):
            history_frames.add(cid)
        emitted={}
        for bubble in stream.delta(owner, at, batch):
            if append(by_id[cid], bubble.body, bubble.direction, anchor=bubble.anchor,
                      inferred=True, anchor_raw=bubble.anchor_raw):
                emitted[bubble.slots] = messages[cid][-1]
        screen = speech_time.viewport(batch, emitted)
        overlap_frames.append(((owner,by_id[cid]["title"]),at,screen))

    for cid, row in by_id.items():
        if cid in seen_frames:
            continue
        if history.get(cid):
            for body,speaker,instant,stamp in history[cid]:
                direction = "incoming" if speaker==row["title"] else "outgoing" if speaker=="我" else "unknown"
                append(row,body,direction,instant=instant,original=stamp,salt=instant)
            continue
        # No usable geometry (manual entries, reviewed text, legacy records).
        # Never infer authorship from a pronoun or the owner of a capture.
        # Compare the original speaker prefix locally. append() redacts before exposure.
        cleaned_body = _message_text(row["body"], row["title"], before_speaker=True)
        if row["source"] in ("manual", "dashboard-text"):
            for line in cleaned_body.splitlines():
                direction = "unknown"
                match = re.match(r"^\s*(我|对方|" + re.escape(row["title"]) + r")\s*[:：]\s*(.+)$", line)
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
    from .governance import apply_overlays
    speech_time.resolve_windows(messages)
    speech_time.enrich_overlaps(overlap_frames)
    for cid, events in messages.items():
        if (cid in seen_frames and by_id[cid]["source"] in ("watch","workbuddy-watch")) or cid in group_by_cid:
            speech_time.estimate_frame(events, by_id[cid]["captured_at"], old_frame=cid in history_frames)
        for event in events:
            speech_time.finalize(event)
            override = overrides.get((cid,event["evidence_id"]))
            if override:
                speech_time.apply_confirmation(event,override)
    apply_overlays(conn, messages)
    return messages


def _prepare(conn,path,*,slim=False):
    from . import identity_review
    metadata = _crm_enrichment_map(conn)
    groups_all = defaultdict(list)
    hidden = crm.hidden_names(conn)
    for row in _eligible(conn, path, slim=slim):
        if row["title"] in hidden or row["owner"] in hidden or row["display_name"] in hidden:
            continue
        groups_all[row["display_name"]].append(row)
    confirmed_links = set()
    if conn.execute("select 1 from sqlite_master where type='table' and name='contact_link_confirmations'").fetchone():
        confirmed_links = {(r[0], r[1]) for r in conn.execute("select member_id,primary_id from contact_link_confirmations")}
    people_wechat_ids = {}
    people_cols = {r[1] for r in conn.execute("pragma table_info(people)")}
    if "wechat_id" in people_cols:
        for pid, wid in conn.execute("select id, wechat_id from people where wechat_id is not null and trim(wechat_id)!=''"):
            people_wechat_ids[int(pid)] = wid
    from . import friend_card as _fc, group_friends as _gf, portrait, profile_advisor
    group_by_cid = _gf.group_source_map(conn)
    friend_cards_all, _ = _fc.directory_friend_cards(conn)
    hidden = crm.hidden_names(conn)
    if hidden:
        from .identity import links
        linked = links(conn)
        hidden.update(n for n,primary in linked.items() if primary in hidden)
        hidden_ids = {pid for pid,n in conn.execute("select id,name from people") if n in hidden}
        friend_cards_all = [fc for fc in friend_cards_all if fc.get("person_id") not in hidden_ids
                            and not any(fc.get(k) in hidden for k in ("nickname","remark","display_name"))]
    # An unlinked roster with distinct normalized names and no account or
    # card evidence has no possible alias pairs. Still enforce all normal
    # visibility checks above and per-contact person-ID checks below.
    if (slim and not friend_cards_all and not people_wechat_ids
            and not any(f.get("wechat_id") for f in metadata.values())
            and all(row["title"] == name and row["link_member_id"] is None
                    for name, rows in groups_all.items() for row in rows)
            and len({identity_review.key(n) for n in groups_all}) == len(groups_all)):
        return (groups_all,metadata,confirmed_links,people_wechat_ids,group_by_cid,[],{}, {}, {})
    cards_meta = []
    for name, rows in groups_all.items():
        fields = metadata.get(name, {})
        labels = {r["title"] for r in rows} | {name}
        identifiers = {identity_review.key(x) for x in (
            *(metadata.get(label, {}).get("wechat_id") for label in labels),
            *(people_wechat_ids.get(r["person_id"]) for r in rows)
        ) if identity_review.key(x)}
        cards_meta.append(dict(name=name, wechat_id=next(iter(identifiers)) if len(identifiers)==1 else "",
                              id_conflict=len(identifiers)>1, source_chats=labels, remark=fields.get("remark") or "",
                              person_ids={r["person_id"] for r in rows},
                              resolved_person_ids={r["resolved_person_id"] for r in rows}))
    aliases, warnings = identity_review.review(cards_meta, friend_cards_all,
                                               identity_review.history_names(conn, friend_cards_all))
    card_to_contact = _fc.match_friend_cards_to_contacts(friend_cards_all, cards_meta)
    card_pub_by_id = {c["card_id"]: c for c in friend_cards_all}
    contact_card_map = {}
    for cid, cname in card_to_contact.items():
        if cid in card_pub_by_id:
            contact_card_map[cname] = card_pub_by_id[cid]

    for info in cards_meta:
        name = info["name"]
        fc = contact_card_map.get(name)
        if not fc or warnings.get(name) or aliases.get(name):
            continue
        if len(info["resolved_person_ids"]) != 1 or any(
                r["link_member_id"] is not None and (r["link_member_id"],r["link_primary_id"]) not in confirmed_links
                for r in groups_all[name]):
            continue
        if fc.get("person_id") is None and not (info["wechat_id"] and
                info["wechat_id"] == identity_review.key(fc.get("wechat_id"))):
            warnings[name] = "仅姓名匹配，请核对资料卡身份"
            continue
        fields = metadata.setdefault(name, {})
        cleared = profile_advisor.cleared_fields(conn, name)
        inherited = {k:v for k,v in crm.card_defaults(fc).items()
                     if k not in cleared and not fields.get(k,"").strip()}
        fields.update(inherited)
        fields["_inherited"] = inherited
        fields["_cleared"] = cleared

    return (groups_all,metadata,confirmed_links,people_wechat_ids,group_by_cid,friend_cards_all,
            aliases,warnings,contact_card_map)


def _directory(conn, path, now, requested, *, maintenance_at=None, full=False, prepared=None, names=None):
    from . import care, portrait, profile_advisor
    if maintenance_at is not None:
        preferences = care.preferences(conn, maintenance_at)
    (groups_all,metadata,confirmed_links,people_wechat_ids,group_by_cid,friend_cards_all,
     aliases,warnings,contact_card_map) = prepared or _prepare(conn,path)
    groups = groups_all if requested is None else ({requested: groups_all[requested]} if requested in groups_all else {})
    if names is not None:
        groups={n:groups_all[n] for n in names if n in groups_all}
    if prepared is not None:
        scope=",".join(str(int(r["cid"])) for rows in groups.values() for r in rows) or "-1"
        bodies=dict(conn.execute(f"select capture_id,body from library_documents where capture_id in ({scope}) and zone='正文'"))
        groups={n:[dict(r,body=bodies[r["cid"]]) for r in rows] for n,rows in groups.items()}
    messages = _conversation(conn, groups) if groups else {}
    tasks = crm.task_view(conn, groups, messages, now.date().isoformat())
    by_name = defaultdict(list)
    for task in tasks:
        by_name[task["name"]].append(task)
    # Only WSA's private evidence may influence recommendations. Do not use
    # scores or summaries computed over the mixed legacy people directory.
    actions = {} if prepared is not None else {r["name"]: r for r in proactive._brief(conn, now)["items"]}
    cards = []
    active = followups = count = 0
    for name, rows in groups.items():
        ids = {r["cid"] for r in rows}
        count += len(ids)
        manual = any(r["source"] in ("manual", "dashboard-text") and r["cid"] not in group_by_cid for r in rows)
        all_group = bool(ids) and all(cid in group_by_cid for cid in ids)
        timeline = [ev for row in reversed(rows) for ev in messages[row["cid"]]]
        all_events = timeline
        preview_texts = [
            (f"[群聊：{e['group_name']}] {e['summary']}" if e.get("group_name") else e["summary"])
            for e in timeline if e["kind"] in ("text", "quote") and e["summary"]
        ]
        preview = ("；".join(preview_texts[-2:])[:160] if preview_texts else "暂无可展示的私聊摘要")
        total = len(timeline)
        if requested is None and not full:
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
        warning = warnings.get(name, "")
        if unconfirmed_link:
            warning = "原有关联未经确认，请核对"
        if len(person_ids)>1:
            warning = "同名显示名对应多个联系人记录，请核对"
        linked_tasks = by_name[name]
        tag_list = crm.tags(fields.get("tags",""))
        _fc_match = contact_card_map.get(name)
        db_wechat_id = next((people_wechat_ids[pid] for pid in person_ids if pid in people_wechat_ids), "")
        identifiers = {str(v).strip().casefold() for v in
                       [fields.get("wechat_id"), (_fc_match or {}).get("wechat_id"),
                        *(people_wechat_ids.get(r["person_id"]) for r in rows)] if v}
        if len(identifiers) > 1:
            warning = "同一档案有多个微信号，请核对"
        identity_warn = bool(warning)
        if identity_warn:
            _fc_match = None
        resolved_wechat_id = (fields.get("wechat_id") or "").strip() or db_wechat_id or ((_fc_match.get("wechat_id") or "") if _fc_match else "")
        field_values = {field: redact_text(fields.get(field,"")) for field in (*crm.FIELDS,"tags")}
        if resolved_wechat_id and "wechat_id" not in fields.get("_cleared", ()):
            field_values["wechat_id"] = resolved_wechat_id
        cards.append(dict(name=name, kind="direct", is_valid_contact=True,
                          tag_list=[redact_text(t) for t in tag_list], tasks=linked_tasks,
                          missing_fields=[k for k in ("category","tags","notes") if not fields.get(k,"").strip()],
                          open_count=sum(t["status"] in ("open","promised") for t in linked_tasks),
                          candidate_count=sum(t["status"]=="candidate" for t in linked_tasks),
                          contact_status="manual_entry" if manual else "direct_evidence",
                          interaction_known=last is not None,
                          identity_warning=warning,
                          kind_label="手动录入" if manual else ("群聊好友识别" if all_group else "私聊识别"),
                          last_seen_at=rows[0]["captured_at"], last_interaction_at=last.isoformat() if last else None,
                          interaction_count=len(ids), summary=preview, timeline=timeline, message_count=total,
                          next_action=next_action, source_chats=list(dict.fromkeys(r["title"] for r in rows)),
                          **field_values))
        if _fc_match is not None:
            cards[-1]["friend_card"] = _fc_match
        card = cards[-1]
        card["alias_candidates"] = aliases.get(name, [])
        cleared = profile_advisor.cleared_fields(conn, name)
        card["profile_candidates"] = portrait.dossier(card, all_events, cleared)
        card["review_count"] = sum(x["conflict"] for x in card["profile_candidates"]) + len(card["alias_candidates"])
        if maintenance_at is not None:
            card["maintenance"] = care.describe(card, all_events, preferences.get(name, {}), maintenance_at)
        if requested and _fc_match and not identity_warn:
            card["card_changes"] = portrait.card_changes(conn, _fc_match["card_id"])
    unknown_interaction = sum(1 for c in cards if not c["interaction_known"])
    stats = dict(contacts=len(cards), interactions=count, captures=count, active_7d=active,
                 active_7d_confirmed=active, interaction_unknown_count=unknown_interaction, followups=followups)
    capabilities = crm22.capabilities(conn)
    return dict(policy=POLICY, generated_at=now.isoformat(timespec="seconds"), capabilities=capabilities, friend_cards=friend_cards_all,
                crm=dict(stats=stats, contacts=cards, tasks=tasks, capabilities=capabilities,
                         friend_cards=friend_cards_all, **crm.dimensions(cards)),
                overview=dict(counts=dict(contacts=len(cards),captures=count)),
                outreach=[])


def read_directory(db, *, name=None, portrait_provider=None, maintenance_at=None, full=False):
    """An unlisted name never becomes accessible by guessing a detail URL."""
    path = Path(db).resolve()
    token = direct.ACTIVE.set(True)
    try:
        with closing(direct.connect(path.as_uri()+"?mode=ro",uri=True,timeout=3)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("pragma query_only=on")
            conn.execute("begin")
            result = _directory(conn, path, datetime.now().astimezone(), name, maintenance_at=maintenance_at, full=full)
    finally:
        direct.ACTIVE.reset(token)
    if name is None:
        return result
    card = next((r for r in result["crm"]["contacts"] if r["name"] == name), None)
    if card and portrait_provider is not None:
        from . import portrait
        from .maintenance import _blocked_names
        card["outreach_paused"] = name in _blocked_names(path, datetime.now().astimezone())
        card["portrait"] = portrait.build(card, portrait_provider)
    return {"policy": POLICY, "contact": card}


class Catalog:
    """A generation-scoped contact roster. Keep qualified identities, not a million events."""
    def __init__(self, db, clock):
        self.path = Path(db).resolve()
        self.clock = clock
        with self._reader() as conn:
            self.prepared = _prepare(conn,self.path,slim=True)
            self.capabilities = crm22.capabilities(conn)
            self.listing = self._list(conn)

    def _reader(self):
        token = direct.ACTIVE.set(True)
        try:
            c = direct.connect(self.path.as_uri()+"?mode=ro",uri=True,timeout=3)
            c.row_factory = sqlite3.Row
            c.execute("pragma query_only=on")
            c.execute("begin")
            return closing(c)
        finally:
            direct.ACTIVE.reset(token)

    def _read(self, conn, *, name=None, names=None):
        token = direct.ACTIVE.set(True)
        try:
            return _directory(conn,self.path,self.clock,name,maintenance_at=self.clock,
                              prepared=self.prepared,names=names,full=True)["crm"]
        finally:
            direct.ACTIVE.reset(token)

    def detail(self,name):
        if name not in self.prepared[0]:
            return None
        with self._reader() as conn:
            return self._read(conn,name=name)["contacts"][0]

    def _list(self,conn):
        groups,metadata,confirmed,accounts,_,friends,aliases,warnings,linked=self.prepared
        task_ids={r[0] for r in conn.execute("select distinct capture_id from commitment_sources")}
        task_names=[n for n,rows in groups.items() if any(r["cid"] in task_ids for r in rows)] if task_ids else []
        tasks=[]
        counts=defaultdict(Counter)
        for i in range(0,len(task_names),64):
            for task in self._read(conn,names=task_names[i:i+64])["tasks"]:
                counts[task["name"]][task["status"]]+=1
                tasks.append(task)
        cards=[]
        for name,rows in groups.items():
            first=rows[0]
            fields=metadata.get(name,{})
            item=dict(name=name,last_seen_at=first["captured_at"],tag_list=[],
                      category="",open_count=0,candidate_count=0)
            if fields:
                for field in ("company","role","industry","region","category","priority","wechat_id"):
                    if fields.get(field):
                        item[field]=redact_text(fields[field])
                item["tag_list"]=[redact_text(t) for t in crm.tags(fields.get("tags",""))]
            if name in counts:
                item.update(open_count=counts[name]["open"]+counts[name]["promised"],candidate_count=counts[name]["candidate"])
            if "preview" in first.keys() and first["preview"]:
                item["summary"]=first["preview"]
            if first["interaction_at"]:
                item["last_interaction_at"]=first["interaction_at"]
            warning=warnings.get(name)
            ids={r["resolved_person_id"] for r in rows}
            if len(ids)>1 or any(r["link_member_id"] is not None and
                    (r["link_member_id"],r["link_primary_id"]) not in confirmed for r in rows):
                warning="原有关联需核对"
            fc=linked.get(name)
            wx={accounts[r["person_id"]] for r in rows if r["person_id"] in accounts}
            wx.update(x for x in (fields.get("wechat_id"),(fc or {}).get("wechat_id")) if x)
            if len({x.strip().casefold() for x in wx})>1:
                warning="同一档案有多个微信号，请核对"
            if warning:
                item["identity_warning"]=warning
            elif fc:
                item["friend_card"]={"card_id":fc["card_id"]}
            if wx and not warning and "wechat_id" not in fields.get("_cleared", ()):
                item["wechat_id"]=next(iter(wx))
            if name in aliases:
                item["review_count"]=len(aliases[name])
            elif fc and not warning:
                from . import portrait
                conflicts = portrait.dossier(dict(fields, name=name, friend_card=fc), [], fields.get("_cleared", set()))
                item["review_count"] = sum(x["conflict"] for x in conflicts)
            if first["title"]!=name or len(rows)>1:
                item["source_chats"]=list(dict.fromkeys(r["title"] for r in rows))
            cards.append(item)
        caps=self.capabilities
        return dict(crm=dict(contacts=cards,friend_cards=[dict(f) for f in friends],tasks=tasks,
                             capabilities=caps,compact=True,**crm.dimensions(cards)),
                    generated_at=self.clock.isoformat(timespec="seconds"),capabilities=caps)
