"""Time provenance for contact analysis. Never equate a frame with a speech event."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import re


def precision(raw):
    if not raw:
        return "unknown"
    raw = str(raw).replace("：",":")
    if re.search(r"\d{1,2}:\d{2}:\d{2}", raw):
        return "second"
    return "minute" if ":" in raw else "day"


def annotate(item):
    """Derive dates in the source timezone; keep the capture day independently."""
    exact = item.get("message_at")
    mark = item.get("time_anchor")
    basis = item.get("time_basis")
    item["capture_date"] = item["captured_at"][:10]
    item["message_date"] = None
    item["estimated_date"] = None
    item["time_precision"] = "unknown"
    item["date_source"] = "unknown"
    if exact:
        item["message_date"] = exact[:10]
        item["time_precision"] = precision(item.get("original_stamp") or exact)
        item["date_source"] = "history" if item.get("original_stamp") else "provided"
        if item["time_precision"] == "day":
            item["message_at"] = None
        elif item["time_precision"] == "minute":
            item["message_at"] = datetime.fromisoformat(exact).isoformat(timespec="minutes")
    elif mark and basis in ("relative","dated","inferred_year"):
        item["estimated_date"] = mark[:10]
        item["date_source"] = basis
        item["time_precision"] = "segment"
    elif item.get("anchor_raw") or basis == "inferred_day":
        item["date_source"] = "clock_only" if basis == "inferred_day" else "unknown"
    return item


def group_mark(raw, captured):
    from .timeline import separator, CLOCK, normalized
    token = (raw or "").partition("\n")[0].strip()
    if token and CLOCK.fullmatch(normalized(token)):
        return separator(token, datetime.fromisoformat(captured)),token
    return None,None


def record(conn, cid, manual, documents, layout, reviewed):
    """Index time metadata in the existing schema, in the same transaction as ingestion."""
    from . import crm22, timeline, bubble_pixels, structuring, direct
    import json
    if not crm22.has_tables(conn):
        return
    extractor = "speech-v26"
    prior = conn.execute("select message_id from crm22_sources where capture_id=? and extractor=?",
                         (cid,extractor)).fetchall()
    if prior:
        conn.execute("delete from crm22_sources where capture_id=? and extractor=?", (cid,extractor))
        conn.executemany("delete from crm22_messages where message_id=? and not exists "
                         "(select 1 from crm22_sources where message_id=crm22_messages.message_id)", prior)
    if not documents or not any(row[2]=="正文" for row in documents):
        return
    owner,name,stamp,raw = conn.execute("""select c.person_id,p.name,c.captured_at,c.raw_text
        from captures c join people p on p.id=c.person_id where c.id=?""",(cid,)).fetchone()
    if not direct.acceptable(name):
        return
    items = []
    def add(direction, kind, *, exact=None, anchor=None, label=None, source=None):
        basis = source or (anchor[1] if anchor else "unknown")
        items.append(dict(message_id=f"st26_{cid}_{len(items)}",owner_id=owner,kind=kind,direction=direction,
                          anchor_raw=label,time_basis=basis,time_anchor=anchor[0] if anchor else None,
                          message_at=exact))
    if layout and not layout.history and not reviewed and not manual:
        row = conn.execute("select boxes from capture_bubble_layouts where capture_id=?",(cid,)).fetchone() if bubble_pixels.has_layouts(conn) else None
        for b in timeline.bubbles(layout,datetime.fromisoformat(stamp),bboxes=json.loads(row[0]) if row else None):
            info = structuring.classify(b.body)
            add(b.direction, info["kind"], anchor=b.anchor, label=b.anchor_raw)
    else:
        group = conn.execute("select 1 from sqlite_master where name='capture_group_sources'").fetchone() and conn.execute(
            "select 1 from capture_group_sources where capture_id=?",(cid,)).fetchone()
        anchor,label = group_mark(raw,stamp) if group else (None,None)
        for doc in documents:
            _,_,zone,_,body,when,speaker,original,*_ = doc
            if original and zone=="消息":
                direction = "incoming" if speaker==name else "outgoing" if speaker=="我" else "unknown"
                add(direction,structuring.classify(body)["kind"],exact=when,source="history",label=original)
            elif zone=="正文" and not (layout and layout.history):
                for line in body.splitlines():
                    if not line.strip() or timeline.CLOCK.fullmatch(timeline.normalized(line)):
                        continue
                    match = re.match(r"^(我|对方|"+re.escape(name)+r")\s*[:：]",line.strip())
                    direction = ("incoming" if group else "unknown") if not match else ("outgoing" if match[1]=="我" else "incoming")
                    add(direction,structuring.classify(line)["kind"],exact=manual,anchor=anchor,label=label,
                        source="provided" if manual else None)
    crm22.index_messages(conn,cid,items,extractor=extractor)


def report(db, data):
    from .contact_directory import read_directory
    if set(data)-{"view","name","page","direction","month","include_groups"}:
        raise ValueError("发言时间查询仅支持 name、direction、month、include_groups 和 page。")
    name = data.get("name")
    direction = data.get("direction","incoming")
    month = data.get("month")
    page = data.get("page",1)
    groups = data.get("include_groups",False)
    if (not isinstance(name,str) or not name.strip() or direction not in ("incoming","outgoing","unknown","all")
            or type(page) is not int or page<1 or type(groups) is not bool
            or (month is not None and (not isinstance(month,str) or not re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])",month)))):
        raise ValueError("请指定准确姓名和有效筛选条件，月份用 YYYY-MM。")
    card = read_directory(db,name=name)["contact"]
    if not card or card.get("identity_warning"):
        raise ValueError("请先核实私聊联系人身份。")
    rows = []
    for e in card["timeline"]:
        if (direction!="all" and e["direction"]!=direction) or (e.get("group_name") and not groups):
            continue
        if month and (e["message_date"] or e["estimated_date"] or "")[:7]!=month:
            continue
        rows.append({k:e.get(k) for k in ("evidence_id","capture_id","direction","message_date","message_at","estimated_date",
                    "date_source","time_precision","estimated_hour","date_uncertainty","anchor_raw","time_anchor","captured_at","capture_date","group_name","first_seen_at","time_window")})
    def key(r):
        day = r["message_date"] or r["estimated_date"] or ""
        if r["estimated_hour"] is not None:
            return day, f"{day}T{r['estimated_hour']:02d}"
        return day, r["message_at"] or r["time_anchor"] or ""
    rows.sort(key=key, reverse=True)
    counts = Counter("exact" if r["message_at"] else "date_only" if r["message_date"] else
                     "estimated" if r["estimated_date"] else "unknown" for r in rows)
    return dict(view="message_times",name=name,total=len(rows),page=page,more=len(rows)>page*30,
                counts={k:counts[k] for k in ("exact","date_only","estimated","unknown")},
                items=rows[(page-1)*30:page*30])


def corrections(conn):
    """Overrides are bound to one visible capture and bubble, never to a display name alone."""
    import json
    if not conn.execute("select 1 from sqlite_master where name='contact_feedback'").fetchone():
        return {}
    results = {}
    for action, raw in conn.execute("""select action,note from contact_feedback
            where action in ('confirm_message_time','clear_message_time') order by id"""):
        try:
            note = json.loads(raw)
            key = (int(note["capture_id"]), str(note["evidence_id"]))
            if action == "clear_message_time":
                results.pop(key,None)
            else:
                datetime.fromisoformat(note["at"])
                results[key] = note["at"]
        except (ValueError, KeyError, TypeError):
            continue
    return results


def correct(db, data):
    from .contact_directory import read_directory
    from .store import connect, now_iso
    import json
    clear = data["action"] == "clear_message_time"
    expected = {"person_name","action","evidence_id"}
    if not clear:
        expected.add("message_at")
    if set(data)!=expected or not isinstance(data["evidence_id"],str):
        raise ValueError("请核对联系人、消息引用和发言日期。")
    with connect(db) as conn:
        conn.execute("begin immediate")
        card = read_directory(db,name=data["person_name"])["contact"]
        if not card or card.get("identity_warning"):
            raise ValueError("请先核对联系人身份。")
        hits=[e for e in card["timeline"] if e["evidence_id"]==data["evidence_id"] and not e.get("group_name")]
        if len(hits)!=1:
            raise ValueError("仅可核对当前联系人可见的唯一私聊消息。")
        event=hits[0]
        note = dict(capture_id=event["capture_id"],evidence_id=event["evidence_id"])
        if clear:
            if event["date_source"]!="confirmed":
                raise ValueError("该消息没有可撤销的时间补录。")
        else:
            raw=data["message_at"]
            if not isinstance(raw,str) or not re.fullmatch(r"\d{4}-\d\d-\d\d(?:[ T]\d\d:\d\d(?::\d\d)?(?:Z|[+-]\d\d:\d\d)?)?",raw):
                raise ValueError("请提供 YYYY-MM-DD 或 ISO 日期时间。")
            dt=datetime.fromisoformat(raw).astimezone()
            captured=datetime.fromisoformat(event["captured_at"]).astimezone()
            if dt>captured or dt>datetime.now().astimezone():
                raise ValueError("发言时间不能晚于采集时间或当前时间。")
            note["at"]=raw if len(raw)==10 else dt.isoformat(timespec=precision(raw)+"s")
        cur=conn.execute("insert into contact_feedback(person_name,action,note,created_at) values(?,?,?,?)",
                         (card["name"],data["action"],json.dumps(note),now_iso()))
        return dict(id=cur.lastrowid,action=data["action"],evidence_id=event["evidence_id"],
                    message_date=note["at"][:10] if not clear else None)


def resolve_windows(messages):
    """Retain observation bounds. Only interpolate a day between agreeing anchors."""
    from collections import defaultdict
    from .timefmt import parse_datetime
    streams = defaultdict(list)
    for batch in messages.values():
        for e in batch:
            e["first_seen_at"] = e["captured_at"]
            e["time_window"] = None
            streams[e["source_chat"],e.get("group_name")].append(e)
    for seq in streams.values():
        seq.sort(key=lambda e: parse_datetime(e["captured_at"]))
        left = None
        for i, event in enumerate(seq):
            day = event.get("message_date") or event.get("estimated_date")
            if not day:
                continue
            if left is not None and 1 < i-left <= 12:
                a = seq[left]
                same_day = day == (a.get("message_date") or a.get("estimated_date"))
                frames = {e["capture_id"] for e in seq[left:i+1]}
                gap = (parse_datetime(event["captured_at"])-parse_datetime(a["captured_at"])).total_seconds()
                lo,hi = a.get("message_at"),event.get("message_at")
                if len(frames)==1:
                    lo=lo or a.get("time_anchor")
                    hi=hi or event.get("time_anchor")
                    if any(v and len(v)==10 for v in (lo,hi)):
                        lo=hi=None
                # Different viewports may be a history scroll. Require independent exact endpoints.
                if same_day and (len(frames)==1 or (gap<=90 and lo and hi)):
                    bounded = lo and hi and parse_datetime(lo)<=parse_datetime(hi)
                    if lo and hi and not bounded:
                        left=i
                        continue
                    for mid in seq[left+1:i]:
                        if mid.get("anchor_raw") and mid.get("date_source")!="clock_only":
                            continue
                        if mid.get("date_source")=="clock_only":
                            if not bounded or not mid.get("time_anchor"):
                                continue
                            clock=mid["time_anchor"][11:16]
                            if not lo[11:16]<=clock<=hi[11:16]:
                                continue
                        mid.update(estimated_date=day, date_source="bounded", time_precision="segment",
                                   time_window={"start":lo,"end":hi} if bounded else None)
            left = i


def enrich_overlaps(frames):
    """Use two adjacent matching bubbles in repeated private viewports, never a clock alone."""
    from collections import Counter, defaultdict
    from .timeline import normalized
    votes=defaultdict(set)
    targets={}
    previous={}
    for owner,at,rows in frames:
        keys=[(r["direction"],normalized(r["summary"])) for r in rows]
        pairs=list(zip(keys,keys[1:]))
        freq=Counter(pairs)
        eligible={key:i for i,key in enumerate(pairs) if freq[key]==1 and
                  all(d in ("incoming","outgoing") and len(t)>=4 and "[" not in t for d,t in key)
                  and key[0]!=key[1]}
        if owner in previous:
            prev_at,prev_rows,prev_keys=previous[owner]
            if at.date()==prev_at.date() and 0<=(at-prev_at).total_seconds()<=120:
                for pair in eligible.keys() & prev_keys.keys():
                    for offset in (0,1):
                        left=prev_rows[prev_keys[pair]+offset]
                        right=rows[eligible[pair]+offset]
                        for src,dst in ((left,right),(right,left)):
                            if (dst.get("message_date") or dst.get("estimated_date") or not dst.get("evidence_id")
                                    or src.get("time_basis") not in ("relative","dated","inferred_year")):
                                continue
                            anchor=src.get("time_anchor")
                            if not anchor or anchor[:10]>dst["capture_date"]:
                                continue
                            if dst.get("anchor_raw") and (not dst.get("time_anchor") or
                                    dst["time_anchor"][11:16]!=anchor[11:16]):
                                continue
                            key=(dst["capture_id"],dst["evidence_id"])
                            targets[key]=dst
                            votes[key].add(anchor[:10])
        previous[owner]=(at,rows,eligible)
    for key,days in votes.items():
        if len(days)==1:
            targets[key].update(estimated_date=next(iter(days)),date_source="overlap",time_precision="segment")


def estimate_frame(rows, captured_at, *, old_frame=False):
    """Last resort for a live foreground frame. Never assign a precise speech instant."""
    from datetime import timedelta
    from .timeline import CLOCK, normalized
    captured = datetime.fromisoformat(captured_at)
    today = captured.date().isoformat()
    old_frame = old_frame or any(
        day and day != today for row in rows for day in
        (row.get("message_date"), row.get("estimated_date"))
        if row.get("date_source") not in ("screenshot", "screenshot_clock")
    )
    for row in rows:
        if row.get("message_date") or row.get("message_at") or row.get("estimated_date"):
            continue
        if old_frame:
            row["date_uncertainty"] = "mixed_history"
            continue
        raw = row.get("anchor_raw")
        if raw:
            m = CLOCK.fullmatch(normalized(raw))
            if not m or m["day_only"] or m["month"] or m["relative"]:
                row["date_uncertainty"] = "invalid_marker"
                continue
            hour, minute, second = int(m["h"]), int(m["m"]), int(m["s"] or 0)
            if m["period"]:
                if not 1 <= hour <= 12:
                    continue
                if m["period"] == "中午":
                    hour = hour if hour >= 11 else hour + 12
                else:
                    hour = hour % 12 + (12 if m["period"] in ("下午","晚上") else 0)
            try:
                approx = captured.replace(hour=hour,minute=minute,second=second,microsecond=0)
            except ValueError:
                row["date_uncertainty"] = "invalid_marker"
                continue
            if approx > captured:
                approx -= timedelta(days=1)
                if captured - approx > timedelta(hours=2):
                    row["date_uncertainty"] = "clock_conflict"
                    continue
            source = "screenshot_clock"
        else:
            if captured.hour < 2:
                row["date_uncertainty"] = "midnight"
                continue
            approx = captured
            source = "screenshot"
        row.update(estimated_date=approx.date().isoformat(), estimated_hour=approx.hour,
                   time_precision="hour", date_source=source)


def old_viewport(batch, at):
    """Inspect even duplicate bubbles that Stream.delta may discard."""
    return any(b.anchor and b.anchor[1] in ("relative","dated","inferred_year")
               and b.anchor[0][:10] != at.date().isoformat() for b in batch)
