"""Time provenance for contact analysis. Never equate a frame with a speech event."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import re

TIME_ALGORITHM = "3.3.1"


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
                    "date_source","time_precision","estimated_hour","date_uncertainty","anchor_raw","time_anchor","captured_at","capture_date","group_name","first_seen_at","time_window","date_bounds","date_confidence","time_algorithm")})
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


def apply_confirmation(row, value):
    # Score the blind prediction, never the value that the reviewer supplied.
    if row.get("date_source") != "confirmed":
        row["prediction"] = dict(day=row.get("estimated_date"), hour=row.get("estimated_hour"),
                                 source=row.get("date_source"))
    row.update(message_at=value, original_stamp=None, estimated_hour=None, time_window=None)
    row.pop("date_uncertainty", None)
    row.pop("date_bounds", None)
    annotate(row)
    row.update(date_source="confirmed", date_confidence="confirmed")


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
            note["at"] = reference_time(data["message_at"], event["captured_at"])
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


def viewport(batch, emitted):
    """Include non-emitted rows for geometry only. Never expose pixel fingerprints."""
    from .privacy import redact_text
    rows = []
    for b in batch:
        row = emitted.get(b.slots)
        if row is None:
            row = dict(direction=b.direction, summary=redact_text(b.body),
                       time_basis=b.anchor[1] if b.anchor else None,
                       time_anchor=b.anchor[0] if b.anchor else None)
        row.update(_ink=b.ink, _position=b.position)
        rows.append(row)
    return rows


def finalize(row):
    for key in ("_position", "_ink", "_arrival", "_clock_tail"):
        row.pop(key, None)
    row["time_algorithm"] = TIME_ALGORITHM
    row["date_confidence"] = ("confirmed" if row.get("message_date") else
        "low" if row.get("date_source") in ("screenshot", "segment_clock") else
        "estimated" if row.get("estimated_date") else "unknown")
    row.setdefault("first_seen_at", row.get("captured_at"))


def _marked_day(row):
    if row.get("message_date"):
        return row["message_date"]
    if row.get("time_basis") in ("relative", "dated", "inferred_year") and row.get("time_anchor"):
        return row["time_anchor"][:10]
    return None


def _bounds(rows, at):
    """Use the complete viewport including repeated bubbles suppressed by Stream."""
    following = None
    for row in reversed(rows):
        row["_next_day"] = following
        if day := _marked_day(row):
            following = day
    previous = None
    clocks = [r["time_anchor"] for r in rows if r.get("time_basis") == "inferred_day" and r.get("time_anchor")]
    ordered = all(a <= b for a,b in zip(clocks,clocks[1:]))
    # A clock at the top of a partial scroll is not a current-day tail.
    bottom = rows[-1].get("_position") if rows else None
    reaches_bottom = bottom is not None and bottom[1] <= .50
    for row in rows:
        following = row.pop("_next_day")
        day = _marked_day(row)
        if day:
            previous = day
            continue
        if not row.get("capture_id") or row.get("estimated_date"):
            continue
        if previous or following:
            ceiling = following or at.date().isoformat()
            if previous and previous > ceiling:
                row["date_uncertainty"] = "order_conflict"
                continue
            row["date_bounds"] = dict(earliest=previous, latest=ceiling)
            # In a live WeChat view, a final run of clock-only separators
            # can follow old messages. Never borrow today for an undated prefix.
            if previous and previous < ceiling and not following and row.get("time_basis") == "inferred_day":
                if not ordered:
                    row["date_uncertainty"] = "order_conflict"
                elif reaches_bottom:
                    row["_clock_tail"] = True


def _matching_keys(rows):
    from .timeline import normalized
    from collections import Counter
    keys = [(r["direction"], normalized(r["summary"])) for r in rows]
    pairs = list(zip(keys, keys[1:]))
    freq = Counter(pairs)
    return {pair: i for i, pair in enumerate(pairs)
            if freq[pair] == 1 and pair[0] != pair[1]
            and all(d in ("incoming", "outgoing") and len(t) >= 4 and "[" not in t for d,t in pair)}


def _arrival(previous, current, start, at):
    """Require anchored stationary neighbours, no scrolling and a new bottom bubble."""
    if not (2 <= len(previous) < len(current) and 0 < (at-start).total_seconds() <= 20
            and start.date() == at.date() and start.utcoffset() == at.utcoffset()):
        return
    old = _matching_keys(previous)
    new = _matching_keys(current)
    if not any(i == len(previous)-2 and new.get(k) == i for k,i in old.items()):
        return
    for a,b in zip(previous,current):
        if (a["direction"] != b["direction"] or a["summary"] != b["summary"]
                or a.get("time_anchor") != b.get("time_anchor")
                or not a.get("_position") or not b.get("_position")
                or max(abs(x-y) for x,y in zip(a["_position"],b["_position"])) > .008
                or (a.get("_ink") and b.get("_ink") != a["_ink"])):
            return
    for row in current[len(previous):]:
        if (not row.get("_position") or row["_position"][1] >= previous[-1]["_position"][1]
                or row.get("anchor_raw") or row["direction"] == "unknown"
                or row.get("message_date") or row.get("estimated_date")):
            continue
        row["_arrival"] = dict(start=start.isoformat(), end=at.isoformat())


def enrich_overlaps(frames):
    """Vote across bounded same-chat windows, requiring stronger evidence after a gap."""
    from collections import defaultdict, deque
    votes = defaultdict(set)
    targets = {}
    history = defaultdict(lambda: deque(maxlen=12))
    for owner, at, rows in frames:
        _bounds(rows, at)
        eligible = _matching_keys(rows)
        prior = history[owner]
        if prior:
            then, old, keys = prior[-1]
            _arrival(old, rows, then, at)
            # Scrolling up moves the same two bubbles down in Vision coordinates.
            # Do not project the capture date onto the newly revealed history.
            for pair in keys.keys() & eligible.keys():
                if not 0 <= (at-then).total_seconds() <= 120:
                    break
                positions = [(old[keys[pair]+k].get("_position"), rows[eligible[pair]+k].get("_position"))
                             for k in (0,1)]
                if all(a and b and a[1]-b[1] > .045 for a,b in positions):
                    for row in rows:
                        if not row.get("estimated_date") and not row.get("message_date"):
                            row["date_uncertainty"] = "history_scroll"
                    break
        for prev_at, previous, pairs in prior:
            elapsed = (at-prev_at).total_seconds()
            if prev_at.date()!=at.date() or not 0 <= elapsed <= 1800:
                continue
            for pair in eligible.keys() & pairs.keys():
                i,j = pairs[pair],eligible[pair]
                if elapsed > 120 and not all(
                        rows[j+k].get("_ink") and rows[j+k]["_ink"] == previous[i+k].get("_ink")
                        for k in (0,1)):
                    continue
                for k in (0,1):
                    a,b = previous[i+k],rows[j+k]
                    for src,dst in ((a,b),(b,a)):
                        day = _marked_day(src)
                        if not day or not dst.get("evidence_id") or dst.get("message_date") or dst.get("estimated_date"):
                            continue
                        if day > dst["capture_date"]:
                            continue
                        if dst.get("anchor_raw") and (not dst.get("time_anchor") or not src.get("time_anchor")
                                or dst["time_anchor"][11:16] != src["time_anchor"][11:16]):
                            continue
                        key = (dst["capture_id"],dst["evidence_id"])
                        targets[key] = dst
                        votes[key].add(day)
        prior.append((at,rows,eligible))
    for key,days in votes.items():
        row = targets[key]
        bounds = row.get("date_bounds", {})
        day = min(days)
        if (len(days) != 1 or (bounds.get("earliest") or "") > day
                or bounds.get("latest", day) < day or row.get("date_uncertainty")):
            row["date_uncertainty"] = "overlap_conflict"
        else:
            row.update(estimated_date=day,date_source="overlap",time_precision="segment")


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
        if row.get("date_uncertainty"):
            continue
        if row.get("_arrival") and not old_frame:
            row.update(estimated_date=today, estimated_hour=captured.hour, date_source="first_seen",
                       time_precision="hour", time_window=row["_arrival"])
            continue
        if old_frame and not row.get("_clock_tail"):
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
            if row.get("_clock_tail") and approx.date().isoformat() < row["date_bounds"]["earliest"]:
                row["date_uncertainty"] = "clock_conflict"
                continue
            source = "segment_clock" if row.get("_clock_tail") else "screenshot_clock"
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


def audit_sample(cards, args):
    """Stable, source-stratified review queue. No raw transcript in the queue."""
    from collections import defaultdict
    from hashlib import sha256
    from itertools import zip_longest
    state = args["state"]
    if state not in ("unknown", "estimated", "verified", "sample"):
        raise ValueError("请选择 unknown、estimated、verified 或 sample。")
    buckets = defaultdict(list)
    for card in cards:
        if args.get("name") and args["name"] != card["name"]:
            continue
        for e in card["timeline"]:
            if e.get("group_name") or e["direction"] != "incoming":
                continue
            source = e["date_source"]
            if args.get("source") and args["source"] != source:
                continue
            if e["message_date"]:
                if state != "verified" or source != "confirmed":
                    continue
            elif state != "sample" and state != ("estimated" if e["estimated_date"] else "unknown"):
                continue
            row = {k:e.get(k) for k in ("evidence_id","capture_date","date_source","estimated_date",
                "estimated_hour","message_date","date_bounds","date_uncertainty","date_confidence","prediction")}
            row.update(name=card["name"], reviewable=not card.get("identity_warning") and e["kind"]=="text")
            buckets[source].append(row)
    ordered = [sorted(buckets[key], key=lambda r:sha256(r["evidence_id"].encode()).digest())
               for key in sorted(buckets)]
    return [row for group in zip_longest(*ordered) for row in group if row]


def reference_time(raw, captured_at):
    """Interpret an unzoned reference on the source's calendar, not the host's."""
    if not isinstance(raw, str) or not re.fullmatch(
            r"\d{4}-\d\d-\d\d(?:[ T]\d\d:\d\d(?::\d\d)?(?:Z|[+-]\d\d:\d\d)?)?", raw):
        raise ValueError("请提供 YYYY-MM-DD 或 ISO 日期时间。")
    captured = datetime.fromisoformat(captured_at)
    if captured.tzinfo is None:
        captured = captured.astimezone()
    dt = datetime.fromisoformat(raw)
    local = dt.astimezone(captured.tzinfo) if dt.tzinfo else dt.replace(tzinfo=captured.tzinfo)
    if local > captured or local > datetime.now(captured.tzinfo):
        raise ValueError("发言时间不能晚于采集时间或当前时间。")
    return raw if len(raw) == 10 else local.isoformat(timespec=precision(raw)+"s")


def check_value(event, raw):
    """Freeze the old estimate with a human-supplied reference. Never edit the message."""
    if (event["direction"] != "incoming" or event.get("group_name") or event["kind"] != "text"
            or event.get("message_date") or not event.get("estimated_date")):
        raise ValueError("仅可核验尚未确认且有日期估算的私聊来信。")
    return dict(reference=reference_time(raw, event["captured_at"]),
                day=event["estimated_date"], hour=event.get("estimated_hour"),
                source=event["date_source"], algorithm=event["time_algorithm"])


def check_report(cards, history, args):
    """Count active checks on visible events once. Never pool model versions."""
    from collections import defaultdict
    from hashlib import sha256
    from itertools import zip_longest
    from .privacy import redact_text
    state = args.get("state", "summary")
    if state not in ("summary", "blind", "disagreements"):
        raise ValueError("核验仅支持 summary、blind 或 disagreements。")
    if state == "blind" and args.get("source"):
        raise ValueError("盲核不提供推算来源筛选。")
    from datetime import date
    since, until = args.get("since","0001-01-01"), args.get("until","9999-12-31")
    if (date.fromisoformat(since).isoformat() != since or date.fromisoformat(until).isoformat() != until
            or since > until):
        raise ValueError("请按 YYYY-MM-DD 提供正确的采集日期区间。")
    buckets = defaultdict(list)
    by_version = defaultdict(lambda: defaultdict(Counter))
    pending = 0
    for card in cards:
        if args.get("name") and args["name"] != card["name"]:
            continue
        if card.get("identity_warning"):
            continue
        for event in card["timeline"]:
            if event.get("group_name") or event["direction"] != "incoming" or event["kind"] != "text":
                continue
            if not since <= event["capture_date"] <= until:
                continue
            eid = event["evidence_id"]
            saved = history.get((event["capture_id"], eid, "time_check"), {}).get("value")
            source = saved["source"] if saved else event["date_source"]
            if args.get("source") and source != args["source"]:
                continue
            if not saved:
                if not event.get("estimated_date") or event.get("message_date"):
                    continue
                pending += 1
                if state == "blind":
                    buckets[source].append(dict(evidence_id=eid, name=card["name"],
                                                excerpt=redact_text(event["summary"])[:60]))
                continue
            ref = saved["reference"]
            matched = saved["day"] == ref[:10]
            stats = by_version[saved["algorithm"]][source]
            stats["checked"] += 1
            stats["matched"] += int(matched)
            within = None
            if saved["hour"] is not None and len(ref) > 10:
                actual = datetime.fromisoformat(ref).replace(tzinfo=None)
                predicted = datetime.fromisoformat(saved["day"]).replace(hour=saved["hour"])
                within = abs((actual-predicted).total_seconds()) <= 3600
                stats["hour_checked"] += 1
                stats["hour_matched"] += int(within)
            if state == "disagreements" and (not matched or within is False):
                buckets[source].append(dict(name=card["name"], evidence_id=eid, **saved))
    def metrics(counts):
        def percent(n, d):
            return round(100*counts[n]/counts[d], 1) if counts[d] else None
        return dict(checked=counts["checked"], matched=counts["matched"],
                    agreement_percent=percent("matched","checked"),
                    hour_checked=counts["hour_checked"], hour_matched=counts["hour_matched"],
                    within_hour_percent=percent("hour_matched","hour_checked"))
    results = {}
    for version in sorted(set(by_version) | {TIME_ALGORITHM}):
        groups = by_version[version]
        results[version] = dict(**metrics(sum(groups.values(), Counter())),
                                sources={k:metrics(v) for k,v in groups.items()})
    ordered = [sorted(buckets[k], key=lambda row:sha256(row["evidence_id"].encode()).digest())
               for k in sorted(buckets)]
    rows = [r for group in zip_longest(*ordered) for r in group if r]
    return rows, dict(algorithm=TIME_ALGORITHM, pending=pending, versions=results)
