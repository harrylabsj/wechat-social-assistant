"""Read-only reconstruction of visible bubbles. Never promotes inferred times to facts."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from itertools import groupby
from pathlib import Path
import re
import sqlite3
from . import direct
import unicodedata

from .layout import split_window, UNASSIGNED
from .observations import OCRObservation


def normalized(text):
    return "".join(unicodedata.normalize("NFKC", text).split()).casefold()


CLOCK = re.compile(
    r"(?:(?P<relative>今天|昨天|前天|(?:星期|周)[一二三四五六日天])|"
    r"(?:(?P<year>\d{4})[年./-])?(?P<month>\d{1,2})[月./-](?P<day>\d{1,2})日?)?"
    r"(?P<period>上午|下午|晚上|中午|凌晨)?(?P<h>\d{1,2}):(?P<m>\d{2})(?::(?P<s>\d{2}))?")


def separator(text, at):
    """Return a display anchor, not an individual message timestamp."""
    m = CLOCK.fullmatch(normalized(text))
    if not m:
        return None
    hour, minute, second = int(m["h"]), int(m["m"]), int(m["s"] or 0)
    if m["period"]:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if m["period"] in ("下午", "晚上", "中午") else 0)
    try:
        t = at.replace(hour=hour, minute=minute, second=second, microsecond=0)
        if m["month"]:
            t = t.replace(year=int(m["year"] or at.year), month=int(m["month"]), day=int(m["day"]))
            if not m["year"] and t > at:
                t = t.replace(year=t.year - 1)
            kind = "dated" if m["year"] else "inferred_year"
        elif m["relative"]:
            day = m["relative"]
            delta = {"今天": 0, "昨天": 1, "前天": 2}.get(day)
            if delta is None:
                delta = (at.weekday() - "一二三四五六日".index(day[-1].replace("天","日"))) % 7
                if not delta and t > at:
                    delta = 7
            t -= timedelta(days=delta)
            kind = "relative"
        else:
            kind = "inferred_day"
        if t > at:
            return None
        return t.isoformat(timespec="seconds"), kind
    except (ValueError, OverflowError):
        return None


@dataclass
class Bubble:
    body: str
    direction: str
    speaker: str
    anchor: tuple[str, str] | None
    slots: tuple[int, ...]
    anchor_raw: str | None = None


def bubbles(layout, at):
    """Group aligned direct-chat text. Direction is inferred, never a verified identity."""
    if not layout or layout.history:
        return []
    rows = [(i, r) for i, r in enumerate(layout.body)
            if r.bbox and .115 < r.bbox_y < (1 if r.source=="vision-right-body" else .94) and r.bbox_height >= .010
            and r.bbox_x < .96 and r.text.strip() and r.text.strip() not in ('发送', '表情', '按住说话')]
    rows.sort(key=lambda v: -v[1].bbox_y)
    out = []
    mark = None
    mark_raw = None
    prev = None
    for i, row in rows:
        x, y, width, height = row.bbox
        right = x + width
        if .43 < x+width/2 < .70 and width < .23 and CLOCK.fullmatch(normalized(row.text)):
            mark = separator(row.text, at)
            mark_raw = row.text
            prev = None
            continue
        left = .18 <= x <= .41
        margin = .92 <= right <= .965 and height >= .013
        side = "outgoing" if margin and not left else "incoming" if left and not margin else "unknown"
        gap = prev.bbox_y - y if prev else 1
        if (prev and .009 <= gap <= .030 and abs(prev.bbox_x-x) < .014
                and not (out[-1].direction == "incoming" and side == "outgoing")):
            out[-1].body += "\n" + row.text
            out[-1].slots += (i,)
            prev = row
            continue
        if side == "unknown" or (left and height < .012) or (x > .5 and right > .965):
            prev = None
            continue
        out.append(Bubble(row.text, side, "", mark, (i,), mark_raw))
        prev = row
    return out


def equivalent(a, b, *, context=False):
    if a.direction != b.direction or (a.anchor and b.anchor and a.anchor[0] != b.anchor[0]):
        return False
    if a.speaker and b.speaker and normalized(a.speaker) != normalized(b.speaker):
        if not context or SequenceMatcher(None, normalized(a.speaker), normalized(b.speaker)).ratio() < .80:
            return False
    x, y = normalized(a.body), normalized(b.body)
    if x == y:
        return True
    # Never fuzzy-merge changed amounts or times.
    return (12 <= min(len(x), len(y)) and max(len(x), len(y)) <= 500
            and re.findall(r"\d+", x) == re.findall(r"\d+", y)
            and SequenceMatcher(None, x, y, autojunk=False).ratio() >= .90)


def overlap(old, new):
    """Match a continuous scroll offset. Single short acknowledgments are ambiguous."""
    best = {}
    for shift in range(1-len(new), len(old)):
        candidates = {}
        for j in range(max(0, -shift), min(len(new), len(old)-shift)):
            k = j + shift
            if equivalent(old[k], new[j], context=True):
                candidates[j] = k
        exact = [j for j, k in candidates.items()
                 if normalized(new[j].body) == normalized(old[k].body)]
        if not exact or len({normalized(new[j].body) for j in candidates}) < 2:
            continue
        aligned = {}
        for j, k in candidates.items():
            neighbors = sum(t in candidates for t in (j-1, j+1))
            # A weak OCR name requires independent aligned content on this screen.
            if not equivalent(old[k], new[j]) and (len(exact) < 2 or len(candidates) < 4):
                continue
            if neighbors or (j in exact and len(exact) >= 3 and len(normalized(new[j].body)) >= 10):
                aligned[j] = k
        if len(aligned) >= 2 and len(aligned) > len(best):
            best = aligned
    return best


class Stream:
    """Bounded per-conversation comparison. Retain raw evidence even for reused bubbles."""
    def __init__(self):
        self.previous = {}

    def add(self, owner, at, batch):
        old_at, old = self.previous.get(owner, (at, []))
        self.previous[owner] = at, batch
        seconds = (at-old_at).total_seconds()
        if not 0 <= seconds <= 48*3600:
            return {}
        matches = overlap(old, batch)
        if seconds > 900:
            # Redisplaying yesterday's viewport needs stronger evidence than a scroll.
            exact = {normalized(batch[j].body) for j,k in matches.items()
                     if normalized(batch[j].body) == normalized(old[k].body)}
            if len(exact) < 4 or sum(map(len, exact)) < 30:
                return {}
        return matches


def frames(conn, since=None, until=None, watch_only=False):
    where, args = [], []
    if since:
        where.append("julianday(c.captured_at)>=julianday(?)")
        args.append(since.isoformat())
    if until:
        where.append("julianday(c.captured_at)<=julianday(?)")
        args.append(until.isoformat())
    if watch_only:
        where.append("c.source='workbuddy-watch'")
    if not direct.ACTIVE.get():
        ids = [str(int(cid)) for cid,_,_ in direct.visible(conn)]
        where.append("c.id in (" + ",".join(ids or ["-1"]) + ")")
    query = """select c.id,c.person_id,p.name,c.captured_at,o.text,o.confidence,o.bbox_x,
                 o.bbox_y,o.bbox_width,o.bbox_height,o.source,o.sequence,o.role,o.subrole
          from captures c join people p on p.id=c.person_id
          join ocr_observations o on o.capture_id=c.id
          where c.source in ('watch','workbuddy-watch','ocr','reprocess') and c.corrected_text is null
            and not exists(select 1 from library_dirty where capture_id=c.id)
            and not exists(select 1 from library_documents d where d.capture_id=c.id
                           and (d.zone in ('消息','待确认') or d.reviewed=1))
            and o.bbox_x is not null"""
    if where:
        query += " and " + " and ".join(where)
    query += " order by julianday(c.captured_at),c.id,o.sequence"
    for cid, records in groupby(conn.execute(query, args), key=lambda r:r[0]):
        rows = list(records)
        _, owner, name, stamp = rows[0][:4]
        layout = split_window([OCRObservation(*r[4:11],sequence=r[11],role=r[12],subrole=r[13]) for r in rows])
        if not layout or layout.history or layout.title in UNASSIGNED:
            continue
        try:
            at = datetime.fromisoformat(stamp)
        except ValueError:
            continue
        if at.tzinfo is None:
            at = at.astimezone()
        yield cid, (owner, layout.title), layout.title if name in UNASSIGNED else name, at, bubbles(layout, at)


def reconstruct(conn, since=None, until=None, watch_only=False):
    stream = Stream()
    for cid, owner, name, at, batch in frames(conn, since, until, watch_only):
        reused = stream.add(owner, at, batch)
        for j, msg in enumerate(batch):
            if j in reused:
                continue
            yield dict(capture_id=cid, captured_at=at.isoformat(), name=name, direction=msg.direction,
                       speaker=msg.speaker, message_at=None, time_anchor=msg.anchor[0] if msg.anchor else None,
                       time_basis=msg.anchor[1] if msg.anchor else "unknown", body=msg.body, inferred=True)


def recent(db, data):
    from .privacy import redact_text
    page = data.get("page", 1)
    summary = data.get("summary_only", False)
    if (set(data)-{"page","summary_only"} or type(page) is not int or not 1 <= page <= 100000
            or type(summary) is not bool):
        raise ValueError("仅接受正整数 page 和布尔值 summary_only。")
    end = datetime.now().astimezone().replace(microsecond=0)
    start = datetime.fromtimestamp(end.timestamp()-3600).astimezone()
    with closing(direct.connect(Path(db).as_uri()+"?mode=ro", uri=True)) as conn:
        conn.execute("pragma query_only=on")
        conn.execute("pragma trusted_schema=off")
        conn.execute("begin")
        rows = [r for r in reconstruct(conn, start - timedelta(hours=48), end, True)
                if datetime.fromisoformat(r["captured_at"]) >= start]
    result = dict(start=start.isoformat(), end=end.isoformat(), total=len(rows),
                  unknown_time=sum(not r["time_anchor"] for r in rows))
    if not summary:
        rows.sort(key=lambda r:r["captured_at"], reverse=True)
        items = rows[(page-1)*10:page*10]
        for r in items:
            r["excerpt"] = redact_text(r.pop("body"))[:300]
        result.update(items=items, page=page, more=page*10<len(rows))
    return result


def repeated_view(old, new):
    """A scroll or closing overlay may hide old bubbles. Never collapse a new one."""
    if len(new) < 2 or len({normalized(b.body) for b in new}) < 2:
        return False
    matches = overlap(old, new)
    return len(matches) == len(new) and all(
        normalized(new[j].body) == normalized(old[k].body)
        and (not new[j].anchor or old[k].anchor == new[j].anchor)
        for j,k in matches.items()
    )


def repeated_capture(db, text, stamp):
    """Check only the preceding eligible viewport for this exact conversation."""
    win = split_window(getattr(text, "observations", ()))
    if not win or win.history or not Path(db).is_file():
        return False
    at = datetime.fromisoformat(stamp)
    current = bubbles(win, at)
    if len(current) < 2:
        return False
    with closing(sqlite3.connect(Path(db).resolve().as_uri()+"?mode=ro", uri=True)) as conn:
        conn.execute("pragma trusted_schema=off")
        conn.execute("pragma query_only=on")
        conn.execute("begin")
        row = conn.execute("""select c.id,c.captured_at from captures c join people p on p.id=c.person_id
             where p.name=? and c.source='workbuddy-watch' and c.corrected_text is null
             and julianday(?) - julianday(c.captured_at) between 0 and 120.0/86400
             and not exists(select 1 from library_dirty where capture_id=c.id)
             and not exists(select 1 from library_documents where capture_id=c.id and reviewed=1)
             order by julianday(c.captured_at) desc,c.id desc limit 1""",(win.title,stamp)).fetchone()
        if not row:
            return False
        rows = [OCRObservation(*r[:7],sequence=r[7],role=r[8],subrole=r[9]) for r in conn.execute(
            """select text,confidence,bbox_x,bbox_y,bbox_width,bbox_height,source,sequence,role,subrole
               from ocr_observations where capture_id=? order by sequence""",(row[0],))]
        prior = split_window(rows)
        return bool(prior and prior.title==win.title and direct.header(rows)
                    and repeated_view(bubbles(prior, datetime.fromisoformat(row[1])), current))
