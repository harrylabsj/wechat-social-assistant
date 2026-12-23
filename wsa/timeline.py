"""Read-only reconstruction of visible bubbles. Never promotes inferred times to facts."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from itertools import groupby
from pathlib import Path
import statistics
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
    kind: str = "text"


FILE_EXT = re.compile(r"\.[A-Za-z0-9]{2,4}$")
FILE_SIZE = re.compile(r"^\d+(?:\.\d+)?\s*[KMGT]B?(?:\s*(?:对方\s*)?(?:上传中|下载中|发送中|传输中|已过期|未下载))?$", re.I)
FILE_BADGE = re.compile(r"^(?:PDF|DOCX?|XLSX?|PPTX?|ZIP|RAR|7Z)$", re.I)
SYMBOL_ONLY = re.compile(r"^[■□●○▪▫◆◇]{1,4}$")
ICON_LETTER = re.compile(r"^[Ww]{1,2}$")
DOC_FILENAME_EXT = re.compile(r"[.,，。](?:pdf|docx?|xlsx?|pptx?|zip|rar|7z|csv|txt|pages|key|numbers)[\"'”’)\]]*$", re.I)
FILE_CAPTION_RE = re.compile(r"微信电脑版|微信网页版")
VOICE_OCR = re.compile(r"^[^\u4e00-\u9fff]{0,6}?(\d{1,3})\s*[\"″'’]+[^\u4e00-\u9fff]{0,6}$")
CHROME_OCR = re.compile(r"^(?:[•*·\s]*转文字|[“\"‘']?微信电脑版|.*长按触控板.*|.*语音输入.*)$")


def is_pure_filename_bubble(text: str) -> bool:
    """True when a bubble contains only wrapped file-name line(s), no prose/colon."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not 1 <= len(lines) <= 4:
        return False
    joined = "\n".join(lines)
    if len(joined) > 180 or any("：" in ln or ":" in ln for ln in lines):
        return False
    if any(ln.endswith(("。", "！", "？", "!", "?")) for ln in lines):
        return False
    return bool(DOC_FILENAME_EXT.search(lines[-1]))


def is_file_bubble_body(text: str, kind: str = "") -> bool:
    t = (text or "").strip()
    return (kind == "file" or t.startswith("[文件") or FILE_SIZE.fullmatch(t) is not None
            or is_pure_filename_bubble(t))

def _is_doc_filename_line(text: str) -> bool:
    t = (text or "").strip().strip('“”"‘\'').strip()
    if len(t) > 140 or not DOC_FILENAME_EXT.search(t):
        return False
    return bool(re.search(r"[\u4e00-\u9fffA-Za-z]", t))


def file_fragment_indices(texts: list[str]) -> set[int]:
    """Return indices of lines belonging to file-attachment card chrome/names/sizes.

    Text-only policy: pure file sizes (e.g. 196.6K), bare PDF/DOCX type badges and
    WeChat PC source captions are dropped directly; filenames (with an optional
    wrapped continuation line above) and adjacent icon letters like W are dropped
    when corroborated by a file-card companion cue nearby.
    """
    n = len(texts)
    drop: set[int] = set()
    cue: set[int] = set()
    icon: set[int] = set()
    for i, raw in enumerate(texts):
        t = (raw or "").strip()
        if not t:
            continue
        if FILE_SIZE.fullmatch(t) or FILE_BADGE.fullmatch(t) or FILE_CAPTION_RE.search(t):
            drop.add(i)
            cue.add(i)
        elif ICON_LETTER.fullmatch(t):
            icon.add(i)

    for i, raw in enumerate(texts):
        if not _is_doc_filename_line(raw):
            continue
        lo, hi = max(0, i - 4), min(n, i + 5)
        near_cue = any(j in cue for j in range(lo, hi))
        near_icon = any(j in icon for j in range(max(0, i - 3), min(n, i + 4)))
        if not (near_cue or near_icon):
            continue
        drop.add(i)
        # One wrapped filename line above (no trailing sentence punctuation).
        prev = texts[i - 1].strip() if i > 0 else ""
        unclosed = (prev.count("《") > prev.count("》") or prev.count("（") > prev.count("）")
                    or prev.count("(") > prev.count(")"))
        if (i - 1 not in cue and prev and len(prev) <= 45 and unclosed
                and not prev.endswith(("。", "！", "？", "!", "?"))
                and not CLOCK.fullmatch(normalized(prev))):
            drop.add(i - 1)

    out = set(drop)
    for i in icon:
        if any(abs(i - d) <= 4 for d in drop):
            out.add(i)
    return out


def filter_file_fragment_lines(text: str) -> str:
    lines = (text or "").splitlines()
    if not lines:
        return ""
    drop = file_fragment_indices(lines)
    kept = [line for i, line in enumerate(lines) if i not in drop]
    return "\n".join(kept).strip()


def _voice_seconds(text: str, width: float) -> int | None:
    t = text.strip()
    if width > .13 or re.search(r"[\u4e00-\u9fff]", t):
        return None
    m = VOICE_OCR.fullmatch(t)
    if not m:
        return None
    dur = int(m.group(1))
    return dur if 1 <= dur <= 600 else None


def _panel_cluster_mode(vals, tol=.016):
    """Largest dense cluster center of numeric positions (window-width tolerant)."""
    if not vals:
        return None
    vals = sorted(vals)
    groups, cur = [], [vals[0]]
    for v in vals[1:]:
        if v - cur[-1] <= tol:
            cur.append(v)
        else:
            groups.append(cur)
            cur = [v]
    groups.append(cur)
    best = max(groups, key=lambda g: (len(g), -abs(statistics.median(g))))
    return statistics.median(best)


def bubbles(layout, at):
    """Group aligned direct-chat text and classify non-text blocks from layout evidence."""
    if not layout or layout.history:
        return []
    all_rows = [(i, r) for i, r in enumerate(layout.body)
                if r.bbox and .115 < r.bbox_y < (1 if r.source == "vision-right-body" else .94)
                and r.text.strip()]
    all_rows.sort(key=lambda v: -v[1].bbox_y)

    def side_of(x, width):
        right = x + width
        left = .18 <= x <= .41
        margin = .90 <= right <= .965 and width >= .015
        return "outgoing" if margin and not left else "incoming" if left and not margin else "unknown"

    # 1. Pre-group file cards: filename line(s) plus size / type badge / WeChat PC caption.
    # Coordinates are judged by column alignment and companion cues rather than a
    # narrow hardcoded x band, since sidebar width shifts bubble text x across windows.
    file_first = {}
    file_consumed = set()
    for idx, er in all_rows:
        if idx in file_consumed or not FILE_EXT.search(er.text.strip()):
            continue
        fx = er.bbox_x
        band = [(ci, cr) for ci, cr in all_rows
                if ci not in file_consumed and ci != idx
                and er.bbox_y - .075 <= cr.bbox_y <= er.bbox_y + .042
                and (fx - .025 <= cr.bbox_x <= fx + .30)
                and not (CLOCK.fullmatch(normalized(cr.text)) and .35 < cr.bbox_x + cr.bbox_width / 2 < .85)]
        texts = [cr.text.strip() for _, cr in band]
        has_size = any(FILE_SIZE.fullmatch(t) for t in texts)
        has_badge = any(FILE_BADGE.fullmatch(t) for t in texts)
        has_caption = any("微信电脑版" in t or "微信网页版" in t for t in texts)
        if not (has_size or has_badge or has_caption):
            continue
        size_ys = [cr.bbox_y for _, cr in band if FILE_SIZE.fullmatch(cr.text.strip())]
        badge_ys = [cr.bbox_y for _, cr in band if FILE_BADGE.fullmatch(cr.text.strip())]
        lowest_main = min(size_ys or badge_ys or [er.bbox_y])
        bottom_main = lowest_main - .012
        win = []
        for j, r in all_rows:
            if j in file_consumed or j == idx:
                continue
            t = r.text.strip()
            if CLOCK.fullmatch(normalized(t)):
                continue
            in_main_y = bottom_main <= r.bbox_y <= (er.bbox_y + .042)
            near_col = abs(r.bbox_x - fx) <= .022
            is_part = bool(FILE_SIZE.fullmatch(t) or FILE_BADGE.fullmatch(t) or "微信电脑版" in t or "微信网页版" in t)
            is_icon = bool(ICON_LETTER.fullmatch(t) and (fx - .01 <= r.bbox_x <= fx + .30))
            if (in_main_y and (near_col or is_part or is_icon)) or ("微信电脑版" in t and bottom_main - .055 <= r.bbox_y <= er.bbox_y and abs(r.bbox_x - fx) < .045):
                win.append((j, r))
        # Ensure the anchor row itself is included once.
        if not any(j == idx for j, _ in win):
            win.append((idx, er))
        # Require at least a size or badge or caption still present in selected window.
        wtexts = [r.text.strip() for _, r in win]
        if not any(FILE_SIZE.fullmatch(t) or FILE_BADGE.fullmatch(t) or "微信电脑版" in t or "微信网页版" in t for t in wtexts):
            continue
        name_parts = []
        for j, r in sorted(win, key=lambda v: -v[1].bbox_y):
            t = r.text.strip().lstrip('“"‘')
            if FILE_SIZE.fullmatch(t) or FILE_BADGE.fullmatch(t) or "微信电脑版" in t or "微信网页版" in t or ICON_LETTER.fullmatch(t):
                continue
            if SYMBOL_ONLY.fullmatch(t) or not re.search(r"[\u4e00-\u9fffA-Za-z]", t):
                continue
            name_parts.append(t)
        fname = "".join(name_parts).strip()[:120]
        body = f"[文件 {fname}]" if fname else "[文件]"
        slots = tuple(sorted(j for j, _ in win))
        mean_x = sum(r.bbox_x for _, r in win) / len(win)
        direction = "outgoing" if fx >= .58 else "incoming"
        for j, _ in win:
            file_consumed.add(j)
        first = max((j for j, _ in win), key=lambda j: layout.body[j].bbox_y)
        file_first[first] = Bubble(body, direction, "", None, slots, None, "file")

    # 2. Pre-group image blocks: dense tiny-height OCR runs, or geometric glyph + screenshot text.
    img_first = {}
    img_consumed = set()
    tiny_runs = []
    cur = []
    for item in all_rows:
        i, r = item
        if i in file_consumed or CHROME_OCR.fullmatch(r.text.strip()) or CLOCK.fullmatch(normalized(r.text)):
            if cur:
                tiny_runs.append(cur)
                cur = []
            continue
        if r.bbox_height < .0135 and not SYMBOL_ONLY.fullmatch(r.text.strip()):
            if cur and (r.bbox_y - cur[-1][1].bbox_y < -.026 or cur[-1][1].bbox_y - r.bbox_y > .024
                        or abs(r.bbox_x - cur[-1][1].bbox_x) > .04):
                tiny_runs.append(cur)
                cur = []
            cur.append(item)
        else:
            if cur:
                tiny_runs.append(cur)
                cur = []
    if cur:
        tiny_runs.append(cur)
    for run in tiny_runs:
        if len(run) >= 3 and not (set(j for j, _ in run) & img_consumed):
            first = max((j for j, _ in run), key=lambda j: layout.body[j].bbox_y)
            side = side_of(layout.body[first].bbox_x, layout.body[first].bbox_width)
            slots = tuple(j for j, _ in run)
            for j in slots:
                img_consumed.add(j)
            img_first[first] = Bubble("[图片]", side, "", None, slots, None, "image")

    # Symbol glyphs in screenshot/payment blocks merge with nearest adjacent text row into one image block.
    for i, r in all_rows:
        if i in file_consumed or i in img_consumed or not SYMBOL_ONLY.fullmatch(r.text.strip()):
            continue
        rside = side_of(r.bbox_x, r.bbox_width)
        near = None
        for j, other in all_rows:
            if j == i or j in file_consumed or j in img_consumed or j in [k for grp in img_first.values() for k in grp.slots]:
                continue
            if CLOCK.fullmatch(normalized(other.text)) or CHROME_OCR.fullmatch(other.text):
                continue
            if abs(other.bbox_y - r.bbox_y) <= .12 and side_of(other.bbox_x, other.bbox_width) in (rside, "unknown", rside):
                near = (j, other)
                break
        group_slots = tuple(sorted({i} | ({near[0]} if near else set())))
        first = max(group_slots, key=lambda k: layout.body[k].bbox_y)
        side = rside if rside != "unknown" else (side_of(near[1].bbox_x, near[1].bbox_width) if near else "unknown")
        for k in group_slots:
            img_consumed.add(k)
        img_first[first] = Bubble("[图片]", side, "", None, group_slots, None, "image")

    # Estimate left text column and right bubble right-edge per frame relative to
    # the chat pane (clock separators sit at the pane's horizontal center).
    _clock_centers = [r.bbox_x + r.bbox_width / 2 for _, r in all_rows
                      if r.bbox_width < .23 and .25 < r.bbox_x + r.bbox_width / 2 < .88
                      and CLOCK.fullmatch(normalized(r.text))]
    _C = statistics.median(_clock_centers) if _clock_centers else None
    _cand = [(i, r) for i, r in all_rows
             if i not in file_consumed and i not in img_consumed and r.bbox_height >= .012
             and not CLOCK.fullmatch(normalized(r.text)) and not CHROME_OCR.fullmatch(r.text.strip())]
    _L_in = _R_out = None
    if _C is not None:
        _left_xs = [r.bbox_x for _, r in _cand if r.bbox_x < _C - .06]
        _right_xs = [r.bbox_x + r.bbox_width for _, r in _cand if r.bbox_x + r.bbox_width > _C + .08]
        _rx = _panel_cluster_mode(_right_xs)
        if _rx is not None:
            _R_out = _rx
            _target_l = 2 * _C - _R_out
            _near_ls = [x for x in _left_xs if abs(x - _target_l) <= .035]
            _L_in = _panel_cluster_mode(_near_ls) if _near_ls else _target_l
            if _L_in >= _C - .05 or _R_out <= _C + .05:
                _L_in = _R_out = None
    elif _cand:
        _L_in = _panel_cluster_mode([r.bbox_x for _, r in _cand])
        if _L_in is not None:
            _right_xs = [r.bbox_x + r.bbox_width for _, r in _cand if r.bbox_x + r.bbox_width > _L_in + .28]
            _R_out = _panel_cluster_mode(_right_xs) if _right_xs else None

    def _panel_side(row):
        x, y, width, height = row.bbox
        right = x + width
        left0 = .18 <= x <= .41
        margin0 = .92 <= right <= .965 and height >= .013
        s0 = "outgoing" if margin0 and not left0 else "incoming" if left0 and not margin0 else "unknown"
        if _L_in is not None and _R_out is not None:
            near_left = abs(x - _L_in) <= .026 and (_C is None or x < _C)
            near_right = abs(right - _R_out) <= .026 and (_C is None or right > _C)
            if near_left and not near_right:
                return "incoming"
            if near_right and not near_left:
                return "outgoing"
        return s0

    # 3. Emit ordered bubbles, classifying voice rows before text grouping.
    rows = [(i, r) for i, r in all_rows
            if i not in file_consumed or i in file_first
            if r.bbox_height >= .010]
    out = []
    mark = None
    mark_raw = None
    prev = None
    for i, row in rows:
        if i in file_first:
            b = file_first[i]
            out.append(Bubble(b.body, b.direction, "", mark, b.slots, mark_raw, b.kind))
            prev = None
            continue
        if i in img_first:
            b = img_first[i]
            out.append(Bubble(b.body, b.direction, "", mark, b.slots, mark_raw, b.kind))
            prev = None
            continue
        if i in file_consumed or i in img_consumed:
            continue
        x, y, width, height = row.bbox
        right = x + width
        text = row.text.strip()
        if .25 < x+width/2 < .88 and width < .23 and CLOCK.fullmatch(normalized(text)):
            mark = separator(text, at)
            mark_raw = row.text
            prev = None
            continue
        if CHROME_OCR.fullmatch(text) or text in ('发送', '表情', '按住说话'):
            prev = None
            continue
        dur = _voice_seconds(text, width)
        if dur is not None:
            side = _panel_side(row)
            out.append(Bubble(f"[语音 {dur}秒]", side, "", mark, (i,), mark_raw, "voice"))
            prev = None
            continue
        if height < .0135:
            prev = None
            continue
        side = _panel_side(row)
        gap = prev.bbox_y - y if prev else 1
        # Merge consecutive column-aligned lines of one wrapped bubble; never
        # drop unknown-direction blocks (group them instead of per-line fallback).
        can_merge = (prev and out and out[-1].kind == "text" and .007 <= gap <= .033
                     and abs(prev.bbox_x - x) < .016
                     and not ({out[-1].direction, side} == {"incoming", "outgoing"}))
        if can_merge:
            b = out[-1]
            b.body += "\n" + row.text
            b.slots += (i,)
            if b.direction == "unknown" and side != "unknown":
                b.direction = side
            prev = row
            continue
        out.append(Bubble(text, side, "", mark, (i,), mark_raw, "text"))
        prev = row
    out.sort(key=lambda b: -max(layout.body[s].bbox_y for s in b.slots if s < len(layout.body)))
    return out


def equivalent(a, b, *, context=False):
    if getattr(a, "kind", "text") != getattr(b, "kind", "text"):
        return False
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
            if is_file_bubble_body(msg.body, getattr(msg, "kind", "text")):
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
