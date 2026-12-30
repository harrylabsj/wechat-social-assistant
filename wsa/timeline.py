"""Read-only reconstruction of visible bubbles. Never promotes inferred times to facts."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import lru_cache
from itertools import groupby
from pathlib import Path
import statistics
import json
import re
import sqlite3
from . import direct
import unicodedata

from .layout import split_window, UNASSIGNED
from .observations import OCRObservation


@lru_cache(maxsize=16384)
def normalized(text):
    return "".join(unicodedata.normalize("NFKC", text).split()).casefold()


_DAY = (r"(?P<relative>今天|昨天|前天|(?:星期|礼拜|周)[一二三四五六日天])|"
        r"(?:(?P<year>\d{4})[年./-])?(?P<month>\d{1,2})[月./-](?P<day>\d{1,2})日?(?:(?:星期|礼拜|周)[一二三四五六日天])?")
_CLOCK = r"(?P<period>上午|下午|晚上|中午|凌晨)?(?P<h>\d{1,2}):(?P<m>\d{2})(?::(?P<s>\d{2}))?"
# Accept standalone relative labels and unambiguous calendar formats.
CLOCK = re.compile(r"(?:(?:" + _DAY + r")?" + _CLOCK + r")|"
                   r"(?P<day_only>(?:今天|昨天|前天|(?:星期|礼拜|周)[一二三四五六日天]|\d{4}[年./-]\d{1,2}[月./-]\d{1,2}日?|\d{1,2}月\d{1,2}日)(?:(?:星期|礼拜|周)[一二三四五六日天])?)")


def separator(text, at):
    """Return a display anchor, not an individual message timestamp."""
    m = CLOCK.fullmatch(normalized(text))
    if not m:
        return None
    if m["day_only"]:
        parsed = separator(m["day_only"]+" 00:00", at)
        return (parsed[0][:10],parsed[1]) if parsed else None
    hour, minute, second = int(m["h"]), int(m["m"]), int(m["s"] or 0)
    if m["period"]:
        if not 1 <= hour <= 12:
            return None
        if m["period"] == "中午":
            hour = hour if hour >= 11 else hour + 12
        else:
            hour = hour % 12 + (12 if m["period"] in ("下午", "晚上") else 0)
    try:
        t = at.replace(hour=hour, minute=minute, second=second, microsecond=0)
        if m["month"]:
            month, day = int(m["month"]), int(m["day"])
            # Choose the candidate year before validating February 29. Never
            # search older years merely to make a conflicting weekday fit.
            year = int(m["year"]) if m["year"] else at.year - int((month,day) > (at.month,at.day))
            t = t.replace(year=year, month=month, day=day)
            weekday = re.search(r"(?:星期|礼拜|周)([一二三四五六日天])",normalized(text))
            if weekday and t.weekday() != "一二三四五六日".index(weekday[1].replace("天","日")):
                return None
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
    ink: str | None = None
    position: tuple[float, float] | None = None


FILE_EXT = re.compile(r"\.[A-Za-z0-9]{2,4}$")
FILE_SIZE = re.compile(r"^\d+(?:\.\d+)?\s*[KMGT]B?(?:\s*(?:对方\s*)?(?:上传中|下载中|发送中|传输中|已过期|未下载))?$", re.I)
FILE_BADGE = re.compile(r"^(?:PDF|DOCX?|XLSX?|PPTX?|ZIP|RAR|7Z)$", re.I)
SYMBOL_ONLY = re.compile(r"^[■□●○▪▫◆◇]{1,4}$")
ICON_LETTER = re.compile(r"^[Ww]{1,2}$")
DOC_FILENAME_EXT = re.compile(r"[.,，。](?:pdf|docx?|x[il1]sx?|pptx?|zip|rar|7z|csv|txt|pages|key|numbers)[\"'”’)\]]*$", re.I)
FILE_CAPTION_RE = re.compile(r"微信电脑版|微信网页版")
VOICE_OCR = re.compile(r"^[^\u4e00-\u9fff]{0,6}?(\d{1,3})\s*[\"″'’]+[^\u4e00-\u9fff]{0,6}$")
CHROME_OCR = re.compile(r"^(?:[•*·\s]*转文字|[“\"‘']?微信电脑版|.*长按触控板.*|.*语音输入.*|搜索|搜一搜)$")


_LIST_PREFIX = re.compile(r"^(?:[0-9]{1,2}[.、)）]|[①②③④⑤⑥⑦⑧⑨⑩]|[-•·*]\s+|【|\[)")
_ASCII_WORD = re.compile(r"[A-Za-z0-9]$")
_ASCII_START = re.compile(r"^[A-Za-z0-9]")


def _join_bubble_rows(rows, *, pane_w: float | None = None) -> str:
    """Join OCR lines inside one chat bubble, unwrapping soft wraps while keeping real newlines."""
    items = [r for r in rows if (r.text or "").strip()]
    if not items:
        return ""
    if len(items) == 1:
        return items[0].text.strip()
    max_w = max((r.bbox_width for r in items if r.bbox), default=0.0)
    parts = [items[0].text.strip()]
    for prev, curr in zip(items, items[1:]):
        prev_text = parts[-1]
        curr_text = curr.text.strip()
        if not curr_text:
            continue
        pw = prev.bbox_width if prev.bbox else 0.0
        prev_line_len = len(prev.text.strip())
        # Only unwrap genuinely wide soft-wrapped lines; keep explicit breaks on narrow/short lines or list items.
        is_list = bool(_LIST_PREFIX.match(curr_text))
        is_narrow = (pw / pane_w < 0.28 if pane_w is not None else pw < 0.22) or prev_line_len < 18
        is_short_line = max_w > 0.0 and pw < max_w * 0.75
        ends_sentence = prev_text.endswith(("。", "！", "？", "!", "?", "：", ":"))
        is_paragraph_end = ends_sentence and max_w > 0.0 and pw < max_w * 0.90
        if is_list or is_narrow or is_short_line or is_paragraph_end:
            parts.append("\n" + curr_text)
        elif _ASCII_WORD.search(prev_text) and _ASCII_START.match(curr_text):
            parts.append(" " + curr_text)
        else:
            parts.append(curr_text)
    return "".join(parts)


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


def _pane_bounds(layout, geom=None, boxes=None) -> tuple[float | None, float | None]:
    """Return (pane_left, pane_width) in normalized window coordinates when determinable."""
    p_left = getattr(layout, "pane_left", None)
    if isinstance(p_left, (int, float)) and 0.0 <= p_left <= 0.85:
        return float(p_left), max(0.2, 1.0 - float(p_left))
    if geom is not None and len(geom) > 2 and geom[2] is not None:
        inferred = max(0.0, min(0.80, 2.0 * float(geom[2]) - 1.0))
        return inferred, max(0.2, 1.0 - inferred)
    if boxes:
        inc = [b["x0"] for b in boxes if b.get("side") == "incoming" and "x0" in b]
        if inc:
            inferred = max(0.0, min(0.80, min(inc) - 0.06))
            return inferred, max(0.2, 1.0 - inferred)
    return None, None


def _clock_row(row, geom=None, boxes=None, pane_left: float | None = None):
    if not row.bbox or not CLOCK.fullmatch(normalized(row.text)):
        return False
    x, y, w, h = row.bbox
    pane_w = max(0.2, 1.0 - pane_left) if pane_left is not None else None
    max_clock_w = min(0.35, 0.35 * pane_w) if pane_w is not None else 0.23
    if w >= max_clock_w:
        return False
    cx, cy = x + w / 2, y + h / 2
    if any(b["x0"] <= cx <= b["x1"] and b["y0"] <= cy <= b["y1"] for b in boxes or ()):
        return False
    if geom:
        left, right = geom[:2]
        if ((left is not None and abs(x - left) <= .026)
                or (right is not None and abs(x + w - right) <= .026)):
            return False
        if len(geom) > 2 and geom[2] is not None:
            return abs(cx - geom[2]) <= .065
    if pane_left is not None and pane_w is not None:
        rel_cx = (cx - pane_left) / pane_w
        rel_x = (x - pane_left) / pane_w
        rel_r = (x + w - pane_left) / pane_w
        return 0.34 <= rel_cx <= 0.66 and rel_x > 0.20 and rel_r < 0.86
    return .46 <= cx <= .77 and x > .41 and x + w < .90


def drawer_edge(layout):
    # A WeChat details drawer occludes the right edge. Its cut-off labels
    # and snippets must not turn into standalone messages with invented senders.
    pane_left, pane_w = _pane_bounds(layout)
    controls = {}
    for r in layout.body:
        if not r.bbox or r.text.strip() not in {"查找聊天内容", "消息免打扰", "置顶聊天", "清空聊天记录", "折叠该聊天"}:
            continue
        in_right_half = (
            ((r.bbox_x - pane_left) / pane_w > 0.50)
            if pane_left is not None and pane_w is not None
            else r.bbox_x > .65
        )
        if in_right_half:
            controls[r.text.strip()] = r.bbox_x
    return min(controls.values())-.02 if len(controls)>=3 else None


def _visible_bubbles(layout, batch):
    edge=drawer_edge(layout)
    if edge is not None:
        batch = [b for b in batch if all(
            layout.body[i].bbox_x+layout.body[i].bbox_width < edge for i in b.slots)]
    return _shop_cards(batch)


def bubbles(layout, at, *, geom=None, bboxes=None):
    """Group aligned direct-chat text and classify non-text blocks from layout evidence."""
    if not layout or layout.history:
        return []
    all_rows = [(i, r) for i, r in enumerate(layout.body)
                if r.bbox and .115 < r.bbox_y < (1 if r.source == "vision-right-body" else .94)
                and r.text.strip()]
    all_rows.sort(key=lambda v: -v[1].bbox_y)
    pane_left, pane_w = _pane_bounds(layout, geom=geom, boxes=bboxes)

    def side_of(x, width):
        right = x + width
        if pane_left is not None and pane_w is not None:
            rel_x = (x - pane_left) / pane_w
            rel_right = (right - pane_left) / pane_w
            left = -0.01 <= rel_x <= 0.23
            margin = 0.80 <= rel_right <= 0.99 and width / pane_w >= 0.015
            if margin and not left:
                return "outgoing"
            if left and not margin:
                return "incoming"
            if left and margin:
                left_dist = abs(rel_x)
                right_dist = abs(1.0 - rel_right)
                if right_dist + 0.03 < left_dist:
                    return "outgoing"
                if left_dist + 0.03 < right_dist:
                    return "incoming"
            return "unknown"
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
                and not _clock_row(cr, geom, bboxes, pane_left=pane_left)]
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
        if pane_left is not None and pane_w is not None:
            card_left = min(r.bbox_x for _, r in win)
            card_right = max(r.bbox_x + r.bbox_width for _, r in win)
            card_cx = (card_left + card_right) / 2.0
            direction = "outgoing" if (card_cx - pane_left) / pane_w >= 0.50 else "incoming"
        else:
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
        # A single dense caption can occupy a whole image. Keep its media
        # marker out of the text path, including pixel-based reconstruction.
        if len(run) < 3 and any(len(normalized(r.text)) >= 12 and
                                (r.bbox_height < .009 or (r.confidence is not None and r.confidence < .45))
                                for _,r in run):
            first = run[0][0]
            slots = tuple(i for i,_ in run)
            img_consumed.update(slots)
            img_first[first] = Bubble("[图片]", side_of(run[0][1].bbox_x, run[0][1].bbox_width),
                                      "", None, slots, None, "image")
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
    if bboxes:
        # Pixel-segmented bubble boxes: exact bubble region and color-based direction.
        text_rows = [(i, r) for i, r in all_rows
                     if i not in file_first and i not in img_consumed
                     and not _clock_row(r, geom, bboxes, pane_left=pane_left)
                     and not CHROME_OCR.fullmatch(r.text.strip())
                     and r.bbox_height >= .012 and r.bbox_width >= .015]
        n_body_rows = sum(1 for _, r in text_rows if r.bbox_height >= .015)
        in_box = 0
        assigned = {b_idx: [] for b_idx in range(len(bboxes))}
        for i, r in text_rows:
            x, y, w, h = r.bbox
            cx, cy = x + w / 2, y + h / 2
            hit = None
            for bi, bb in enumerate(bboxes):
                if bb["y0"] - .006 <= cy <= bb["y1"] + .006 and bb["x0"] - .006 <= cx <= bb["x1"] + .006:
                    hit = bi
                    break
            if hit is not None:
                assigned[hit].append((i, r))
                if r.bbox_height >= .015:
                    in_box += 1
        if n_body_rows and in_box / n_body_rows >= .60:
            # A small, isolated reply may have no connected fill after
            # antialiasing. Preserve high-confidence text at a known edge.
            occupied = {i for hits in assigned.values() for i, _ in hits}
            bboxes = list(bboxes)
            # A longer unboxed reply must align with an established incoming
            # column and immediately follow a real WeChat time separator.
            incoming_edges = [row.bbox_x for bi, hits in assigned.items()
                              if bboxes[bi]["side"] == "incoming" for _, row in hits]
            separators = [row.bbox_y for _, row in all_rows
                          if _clock_row(row, geom, bboxes, pane_left=pane_left) and separator(row.text.strip(), at)]
            for i, r in text_rows:
                size = len(r.text.strip())
                short = r.bbox_width <= .065 and 1 <= size <= 6
                anchored = (not short and 4 <= size <= 24 and r.bbox_width <= .24
                            and (r.confidence or 0) >= .95
                            and side_of(r.bbox_x, r.bbox_width) == "incoming"
                            and any(abs(r.bbox_x - x) <= .009 for x in incoming_edges)
                            and any(.018 <= y - r.bbox_y <= .085 for y in separators)
                            and not re.search(r"[:：]|引用|撤回|小程序|公众号|通话时长", r.text))
                if (i in occupied or i in file_consumed or i in img_consumed
                        or (r.confidence or 0) < .90 or r.bbox_height < .015
                        or not (short or anchored)
                        or not re.search(r"[一-鿿a-zA-Z]", r.text)
                        or FILE_BADGE.fullmatch(r.text.strip()) or r.text.strip() in ("发送", "表情", "语音输入")):
                    continue
                x, y, width, height = r.bbox
                side = side_of(x, width)
                x1_floor = (pane_left + 0.25 * pane_w) if (pane_left is not None and pane_w is not None) else .42
                if side == "unknown" or any(bb["y0"] <= y + height and y <= bb["y1"]
                                            for bb in bboxes if anchored or bb["x1"] > x1_floor):
                    continue
                assigned[len(bboxes)] = [(i, r)]
                bboxes.append(dict(x0=x, x1=x+width, y0=y, y1=y+height, side=side))
            from .timeline import filter_file_fragment_lines as _ffl
            from . import structuring as _st
            clocks = sorted([r for _, r in all_rows
                             if _clock_row(r, geom, bboxes, pane_left=pane_left)], key=lambda r: -r.bbox_y)
            # Assign most recent clock separator above each bubble in top-down order.
            clock_assign = {}
            ci_idx = 0
            cur_mark = cur_raw = None
            ordered_boxes = sorted(range(len(bboxes)), key=lambda bi: -bboxes[bi]["y1"])
            # Interleave clocks and box tops in descending Vision y.
            events = []
            for r in clocks:
                events.append((r.bbox_y, 0, r))
            for bi in ordered_boxes:
                top_rows = assigned[bi]
                top_y = max((r.bbox_y + r.bbox_height for _, r in top_rows), default=bboxes[bi]["y1"])
                events.append((min(bboxes[bi]["y1"], top_y + .01), 1, bi))
            events.sort(key=lambda e: (-e[0], e[1]))
            for _, kind_e, obj in events:
                if kind_e == 0:
                    mk = separator(obj.text.strip(), at)
                    if mk is not None:
                        cur_mark, cur_raw = mk, obj.text.strip()
                    else:
                        cur_mark, cur_raw = None, obj.text.strip()
                else:
                    clock_assign[obj] = (cur_mark, cur_raw)
            px_out = []
            for bi in ordered_boxes:
                rows_assigned = sorted(assigned[bi], key=lambda ir: (-round(ir[1].bbox_y, 3), ir[1].bbox_x))
                if not rows_assigned:
                    continue
                raw_joined = _join_bubble_rows([r for _, r in rows_assigned], pane_w=pane_w)
                cleaned = _ffl(raw_joined)
                if not cleaned:
                    continue
                info = _st.classify(cleaned)
                if info["kind"] in ("file", "system"):
                    continue
                bb = bboxes[bi]
                slots = tuple(sorted(i for i, _ in rows_assigned))
                mk, mraw = clock_assign.get(bi, (None, None))
                px_out.append(Bubble(cleaned, bb["side"], "", mk, slots, mraw, "text", bb.get("ink")))
            if px_out:
                px_out.sort(key=lambda b: -max(layout.body[s].bbox_y for s in b.slots if s < len(layout.body)))
                return _visible_bubbles(layout, px_out)
        # Pixel boxes failed alignment check -> fall through to text geometry.

    # Pane geometry: use window-level calibration when supplied, otherwise estimate
    # from this frame's clock center. When insufficient evidence exists, keep unknown.
    cand_rows = [(i, r) for i, r in all_rows
                 if i not in file_consumed and i not in img_consumed and r.bbox_height >= .013
                 and r.bbox_width >= .02 and not _clock_row(r, geom, bboxes, pane_left=pane_left)
                 and not CHROME_OCR.fullmatch(r.text.strip())]
    if geom is not None:
        L_in, R_out = geom[0], geom[1]
        C = geom[2] if len(geom) > 2 else None
    else:
        L_in = R_out = C = None
        _cc = [r.bbox_x + r.bbox_width / 2 for _, r in all_rows
               if _clock_row(r, geom, bboxes, pane_left=pane_left)]
        if _cc:
            C = statistics.median(_cc)
            est = _calib_pair_from_cand([r for _, r in cand_rows], C)
            if est is not None:
                L_in, R_out = est

    rows = [(i, r) for i, r in all_rows
            if i not in file_consumed or i in file_first
            if r.bbox_height >= .008]
    out = []
    mark = None
    mark_raw = None
    prev = None
    open_block_idx = None
    for i, row in rows:
        if i in file_first:
            b = file_first[i]
            out.append(Bubble(b.body, b.direction, "", mark, b.slots, mark_raw, b.kind))
            prev = None
            open_block_idx = None
            continue
        if i in img_first:
            b = img_first[i]
            out.append(Bubble(b.body, b.direction, "", mark, b.slots, mark_raw, b.kind))
            prev = None
            open_block_idx = None
            continue
        if i in file_consumed or i in img_consumed:
            continue
        x, y, width, height = row.bbox
        right = x + width
        text = row.text.strip()
        if _clock_row(row, geom, bboxes, pane_left=pane_left):
            mark = separator(text, at)
            mark_raw = row.text
            prev = None
            open_block_idx = None
            continue
        if CHROME_OCR.fullmatch(text) or text in ('发送', '表情', '按住说话'):
            prev = None
            open_block_idx = None
            continue
        dur = _voice_seconds(text, width)
        if dur is not None:
            if R_out is not None and abs(right - R_out) <= .026:
                side = "outgoing"
            elif L_in is not None and abs(x - L_in) <= .024:
                side = "incoming"
            else:
                side = side_of(x, width)
            out.append(Bubble(f"[语音 {dur}秒]", side, "", mark, (i,), mark_raw, "voice"))
            prev = None
            open_block_idx = None
            continue
        if height < .013 or width < .015:
            # Tiny OCR gutter/fragment rows advance block position without polluting text.
            if open_block_idx is not None and prev is not None and out[open_block_idx].kind == "text":
                if abs(prev.bbox_x - x) < .04 and (prev.bbox_y - y) < .05:
                    out[open_block_idx].slots += (i,)
                    prev = row
            continue

        can_merge = False
        if open_block_idx is not None and prev is not None and out[open_block_idx].kind == "text":
            dy = prev.bbox_y - y
            bxs = [layout.body[sl].bbox_x for sl in out[open_block_idx].slots if sl < len(layout.body)]
            dx = abs((statistics.median(bxs) if bxs else prev.bbox_x) - x)
            can_merge = -.01 <= dy <= .038 and dx < .038
        if can_merge:
            out[open_block_idx].slots += (i,)
            out[open_block_idx].body = _join_bubble_rows(
                [layout.body[sl] for sl in out[open_block_idx].slots if sl < len(layout.body)],
                pane_w=pane_w,
            )
            prev = row
            continue
        out.append(Bubble(text, "unknown", "", mark, (i,), mark_raw, "text"))
        prev = row
        open_block_idx = len(out) - 1

    # One unified direction per bubble block, never flipped by a short tail line.
    for b in out:
        if b.kind != "text":
            continue
        if L_in is not None and R_out is not None:
            l_cnt = r_cnt = 0
            for sl in b.slots:
                if sl >= len(layout.body):
                    continue
                r = layout.body[sl]
                bx, _, bw, _ = r.bbox
                if abs(bx - L_in) <= .024:
                    l_cnt += 1
                if abs((bx + bw) - R_out) <= .026:
                    r_cnt += 1
            if r_cnt > 0 and l_cnt == 0:
                b.direction = "outgoing"
            elif l_cnt > 0 and r_cnt == 0:
                b.direction = "incoming"
            elif r_cnt > l_cnt * 1.5:
                b.direction = "outgoing"
            elif l_cnt > r_cnt * 1.5:
                b.direction = "incoming"
            else:
                b.direction = "unknown"
        else:
            b.direction = "unknown"
            xs0 = [layout.body[sl].bbox for sl in b.slots if sl < len(layout.body)]
            if xs0:
                mx = statistics.median(v[0] for v in xs0)
                mr = statistics.median(v[0] + v[2] for v in xs0)
                b.direction = side_of(mx, max(0.0, mr - mx))
    out.sort(key=lambda b: -max(layout.body[s].bbox_y for s in b.slots if s < len(layout.body)))
    return _visible_bubbles(layout, out)


_DIANPING_HEADER = re.compile(r"^[^一-鿿]{0,3}[丫Y]?大众点评(?:美食电影运动旅游门票)?$")
_MINI_FOOTER = re.compile(r"^[^一-鿿]{0,3}小程序$")


def _shop_cards(batch):
    """Collapse a bounded Dianping mini-program share, preserving the title's evidence."""
    result = []
    end = -1
    for i, head in enumerate(batch):
        if i <= end:
            continue
        lines = head.body.splitlines()
        if head.kind != "text" or not lines or not _DIANPING_HEADER.fullmatch("".join(lines[0].split())):
            result.append(head)
            continue
        card = []
        sides = set()
        for j in range(i, min(i+12, len(batch))):
            part = batch[j]
            if part.kind != "text" or part.anchor != head.anchor or part.anchor_raw != head.anchor_raw:
                break
            if part.direction != "unknown":
                sides.add(part.direction)
            if len(sides) > 1:
                break
            rows = [line.strip() for line in part.body.splitlines() if line.strip()]
            if j > i and rows and _DIANPING_HEADER.fullmatch("".join(rows[0].split())):
                break
            card.extend((line, part) for line in rows)
            if not rows or not _MINI_FOOTER.fullmatch(rows[-1]):
                continue
            # Require a category line and a matching shop title, never a bare mention.
            if len(card) < 4:
                break
            brand = re.fullmatch(r"([^|｜]{1,40})[|｜].{1,24}", card[1][0])
            if not brand:
                break
            name = brand[1].strip()
            title = ""
            for last, (line, _) in enumerate(card[2:6], 2):
                title += line
                if re.fullmatch(re.escape(name) + r"[（(][^()（）]{1,48}[）)]", title):
                    break
            else:
                if card[2][0] != name:
                    break
                title, last = name, 2
            # A missing footer must not consume a later conversation or another share.
            if any(not re.fullmatch(r"[★☆⭐✭✩✰]{2,}[^\s]{0,3}[★☆⭐✭✩✰]*\s*[0-5](?:[.．]\d)?(?:分)?",line)
                   and not re.search(r"礼赠|收录\s*\d+年|大众点评|热门榜|销量榜|榜第\d+名|人均[¥￥]|条评价", line)
                   for line, _ in card[last+1:-1]):
                break
            original = card[2][1]
            result.append(replace(original, body=title, direction=next(iter(sides), "unknown")))
            end = j
            break
        if end < i:
            result.append(head)
    return result


def _calib_pair_from_cand(cand, C):
    """Pick (L_in, R_out) symmetric around pane clock center C with low outside spill."""
    if C is None or len(cand) < 4:
        return None
    n_total = len(cand)
    xs = sorted(r.bbox_x for r in cand if r.bbox_x < C - .05)
    bcs = {}
    for x in xs:
        k = round(x, 2)
        bcs[k] = bcs.get(k, 0) + 1
    peaks = sorted(b for b, cnt in bcs.items() if cnt >= max(2, .015 * n_total))
    for b in peaks:
        lxs = [r.bbox_x for r in cand if abs(r.bbox_x - b) <= .012]
        if not lxs:
            continue
        L = statistics.median(lxs)
        outside_left = sum(1 for r in cand if r.bbox_x < L - .025) / n_total
        if outside_left > .03:
            continue
        Rt = 2 * C - L
        rs = [r.bbox_x + r.bbox_width for r in cand if abs((r.bbox_x + r.bbox_width) - Rt) <= .025]
        if len(rs) / n_total < .04:
            continue
        R = statistics.median(rs) if rs else Rt
        return (L, R)
    return None


def _possible_glyph_drift(x, y):
    if len(x) < 20 or len(x) != len(y):
        return False
    changes = [u+v for u, v in zip(x, y) if u != v]
    return len(changes) == 1 and not re.search(r"[0-9不无勿未非别否莫]", changes[0])


_SEMANTIC_GUARD_RE = re.compile(
    r"[0-9A-Za-z零一二三四五六七八九十百千万两半几不无勿未非别否莫没]|明天|昨天|今天|前天|后天|周[一二三四五六日天]|星期|礼拜|上午|下午|晚上|早上|取消|延期"
)
_NON_CJK_EMOJI_NOISE_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]")
_CJK_OR_DIGIT_RE = re.compile(r"[\u4e00-\u9fff0-9]")


def _possible_emoji_edge_drift(x, y, *, same_ink: bool = False):
    """Same bubble whose leading/trailing emoji icons were misread differently across frames.

    Without matching pixel ink evidence, NEVER collapses any CJK or numeric difference
    (e.g. 王芳 vs 李明, 我 vs 她, 九 vs 十, 方案A vs 方案B). CJK leading-edge OCR jitter
    is only permitted when ``same_ink=True`` proves the bubble pixels did not change.
    """
    if not x or not y or abs(len(x) - len(y)) > 2:
        return False
    # Common suffix
    suf = 0
    while suf < min(len(x), len(y)) and x[-1 - suf] == y[-1 - suf]:
        suf += 1
    if suf >= 4:
        dx, dy = x[: len(x) - suf], y[: len(y) - suf]
        if 1 <= max(len(dx), len(dy)) <= 4 and not _SEMANTIC_GUARD_RE.search(dx + dy):
            if not _CJK_OR_DIGIT_RE.search(dx + dy) and _NON_CJK_EMOJI_NOISE_RE.search(dx + dy):
                return True
            if same_ink and len(dx) >= 2 and len(dy) >= 2 and dx[0] != dy[0]:
                diffs = sum(1 for a, b in zip(dx, dy) if a != b) + abs(len(dx) - len(dy))
                if diffs >= 2:
                    return True
    # Common prefix: strictly reject ANY CJK character or digit in the differing tail.
    pre = 0
    while pre < min(len(x), len(y)) and x[pre] == y[pre]:
        pre += 1
    if pre >= 4:
        dx, dy = x[pre:], y[pre:]
        if (
            1 <= max(len(dx), len(dy)) <= 4
            and not _CJK_OR_DIGIT_RE.search(dx + dy)
            and _NON_CJK_EMOJI_NOISE_RE.search(dx + dy)
        ):
            return True
    return False


def equivalent(a, b):
    if getattr(a, "kind", "text") != getattr(b, "kind", "text"):
        return False
    if a.direction != b.direction or (a.anchor and b.anchor and a.anchor[0] != b.anchor[0]):
        return False
    if a.speaker and b.speaker and normalized(a.speaker) != normalized(b.speaker):
        return False
    # Even one changed character can reverse a request. A similarity score
    # alone must never delete an otherwise distinct message.
    x, y = normalized(a.body), normalized(b.body)
    if x == y:
        return True
    if a.ink and a.ink == b.ink and (_possible_glyph_drift(x, y) or _possible_emoji_edge_drift(x, y, same_ink=True)):
        return True
    if a.anchor and b.anchor and a.anchor[0] == b.anchor[0] and _possible_emoji_edge_drift(x, y, same_ink=False):
        return True
    return False


def overlap(old, new):
    """Match a continuous scroll offset. Single short acknowledgments are ambiguous."""
    best = {}
    for shift in range(1-len(new), len(old)):
        candidates = {}
        for j in range(max(0, -shift), min(len(new), len(old)-shift)):
            k = j + shift
            if equivalent(old[k], new[j]):
                candidates[j] = k
        exact = [j for j, k in candidates.items()
                 if normalized(new[j].body) == normalized(old[k].body)]
        if not exact or len({normalized(new[j].body) for j in candidates}) < 2:
            continue
        aligned = {}
        for j, k in candidates.items():
            neighbors = sum(t in candidates for t in (j-1, j+1))
            if neighbors or (j in exact and len(exact) >= 3 and len(normalized(new[j].body)) >= 10):
                aligned[j] = k
        if len(aligned) >= 2 and len(aligned) > len(best):
            best = aligned
    return best


def _stationary_subset(old, new):
    """A one-to-one subsequence at the same OCR coordinates, not a text set."""
    if not new or len(new) > len(old):
        return {}
    matches = {}
    start = 0
    for j, b in enumerate(new):
        for k in range(start, len(old)):
            a = old[k]
            if a.anchor != b.anchor or not equivalent(a, b):
                continue
            same_ink = (a.ink and a.ink == b.ink and (not a.position or not b.position
                        or abs(a.position[1] - b.position[1]) <= .014))
            if not same_ink and not (a.position and b.position
                    and abs(a.position[0] - b.position[0]) <= .02
                    and abs(a.position[1] - b.position[1]) <= .014):
                continue
            matches[j] = k
            start = k + 1
            break
        else:
            return {}
    return matches


def _anchored_overlap(old, new):
    """Use shared clock and consistent scroll motion to bridge OCR holes."""
    best = {}
    for shift in range(1-len(new), len(old)):
        aligned = {}
        offsets = []
        anchored = False
        support = set()
        for j in range(max(0, -shift), min(len(new), len(old)-shift)):
            k = j + shift
            a, b = old[k], new[j]
            if not (a.position and b.position and a.direction == b.direction and a.kind == b.kind):
                continue
            if abs(a.position[0] - b.position[0]) > .025:
                continue
            if a.anchor and b.anchor and a.anchor[0] != b.anchor[0]:
                continue
            if equivalent(a, b):
                aligned[j] = k
                if a.anchor and a.anchor == b.anchor:
                    anchored = True
            else:
                # One drifting glyph may corroborate the offset, but never
                # discard that changed message (including negations/amounts).
                x, y = normalized(a.body), normalized(b.body)
                if len(x) < 20 or len(x) != len(y) or sum(u != v for u, v in zip(x, y)) != 1:
                    continue
            support.add(normalized(b.body))
            offsets.append(b.position[1] - a.position[1])
        if not anchored or len(aligned) <= len(best):
            continue
        # An unchanged anchored slot can stand alone when other slots
        # have changed. A scroll needs a second, distinct corroborating row.
        if len(support) >= 2 and max(offsets) - min(offsets) <= .025:
            best = aligned
        elif shift == 0 and all(abs(dy) <= .014 for dy in offsets):
            fixed = {j: k for j, k in aligned.items()
                     if new[j].anchor and new[j].anchor == old[k].anchor}
            if len(fixed) > len(best):
                best = fixed
    return best


def _continuation(left, right):
    """Trim only a unique, long, exact suffix when OCR erased soft line breaks."""
    if (not left.position or not right.position or left.position[1] >= .48
            or right.position[1] <= .55 or left.direction == "unknown"
            or abs(left.position[0] - right.position[0]) > .035):
        return None
    a,b = left.body, right.body
    for size in range(min(len(a)-1, len(b)-1, 1024), 15, -1):
        prefix = b[:size]
        if (a.endswith(prefix) and a.count(prefix) == b.count(prefix) == 1
                and len(set(prefix)) >= 8 and not prefix.endswith(("。","！","？","!","?"))):
            return b[size:].lstrip()
    return None


def _ink_overlap(old, new):
    """Match unique pixel runs only with corroborating text and clock evidence."""
    from collections import Counter
    before = Counter(m.ink for m in old if m.ink)
    after = Counter(m.ink for m in new if m.ink)
    locations = {m.ink: i for i, m in enumerate(old) if m.ink and before[m.ink] == 1}
    matches = {}
    for j, m in enumerate(new):
        if m.ink not in locations or after[m.ink] != 1:
            continue
        i = locations[m.ink]
        prior = old[i]
        if (prior.direction != m.direction or prior.kind != m.kind or prior.speaker != m.speaker
                or (prior.anchor and m.anchor and prior.anchor != m.anchor)):
            continue
        matches[j] = i
    result = set()
    for j, i in matches.items():
        if matches.get(j+1) != i+1:
            continue
        pair = [(old[i], new[j]), (old[i+1], new[j+1])]
        clock = any(a.anchor and a.anchor == b.anchor for a,b in pair)
        # A separator may have scrolled offscreen. In its absence demand
        # a third consecutive unique mask and at least one exact reading.
        if not clock and matches.get(j-1) != i-1 and matches.get(j+2) != i+2:
            continue
        if not any(normalized(a.body) == normalized(b.body) and len(normalized(a.body)) >= 4
                   for a,b in pair):
            continue
        for offset, (a,b) in enumerate(pair):
            if _SEMANTIC_GUARD_RE.findall(a.body) == _SEMANTIC_GUARD_RE.findall(b.body):
                result.add(j+offset)
    return result


class Stream:
    """Bounded per-conversation comparison. Retain raw evidence even for reused bubbles."""
    def __init__(self):
        self.previous = {}
        self.complete = {}
        self.penultimate = {}
        self.recent_pairs = {}
        self.ink_views = {}

    def delta(self, owner, at, batch):
        """Emit new bubbles; trim only a proven multi-line scroll boundary."""
        previous_at, prior = self.previous.get(owner, (at, []))
        older_at, older = self.penultimate.get(owner, (at, []))
        self.penultimate[owner] = previous_at, prior
        reused = self.add(owner, at, batch)
        # Scrolling back can reveal the same clocked pair after several
        # intervening viewports. Require two distinct adjacent messages with
        # identical direction, speaker and clock, and preserve extra occurrences.
        from collections import Counter
        pairs = self.recent_pairs.setdefault(owner, {})
        for key, (seen, _) in list(pairs.items()):
            if seen.date() != at.date() or not 0 <= (at-seen).total_seconds() <= 900:
                del pairs[key]
        counts = Counter()
        # Scroll-back evidence is valid only after the view changed. Never
        # mask a correction between two visible, unchanged neighbours.
        previous_text = {normalized(m.body) for m in prior}
        redisplayed = set()
        views = self.ink_views.get(owner, [])
        if any(m.ink for m in batch):
            for then, view in views:
                if then.date() == at.date() and 0 <= (at-then).total_seconds() <= 1800:
                    redisplayed.update(_ink_overlap(view, batch))
            self.ink_views[owner] = (views + [(at, batch)])[-8:]
        for j in range(1, len(batch)):
            a, b = batch[j-1:j+1]
            if not (a.anchor and b.anchor and a.kind == b.kind == "text"
                    and a.direction != "unknown" and b.direction != "unknown"):
                continue
            pair = tuple((normalized(m.body), m.direction, m.speaker, m.anchor) for m in (a, b))
            if pair[0][0] == pair[1][0] or len(pair[0][0]) + len(pair[1][0]) < 10:
                continue
            counts[pair] += 1
            if (pair in pairs and counts[pair] <= pairs[pair][1]
                    and (pair[0][0] not in previous_text or pair[1][0] not in previous_text)
                    and not (len(prior) == len(batch) and len(batch) >= 3
                             and equivalent(prior[0], batch[0]) and equivalent(prior[-1], batch[-1]))):
                redisplayed.update((j-1, j))
        for key, n in counts.items():
            pairs[key] = at, max(n, pairs.get(key, (None, 0))[1])
        while len(pairs) > 128:
            del pairs[next(iter(pairs))]
        # One intervening frame may have a selection overlay or OCR drift.
        # Only reuse a full visual match, or an anchored turn between two
        # unchanged neighbours. Never treat the changed text as equivalent.
        if (older and batch and older_at.date() == at.date()
                and older_at <= previous_at <= at):
            if len(older) == len(batch) and all(
                x.ink and x.ink == y.ink and x.anchor == y.anchor and equivalent(x, y)
                for x, y in zip(older, batch)
            ):
                return
            if len(prior) == len(batch):
                for j in range(1, len(batch)-1):
                    if j in reused or reused.get(j-1) != j-1 or reused.get(j+1) != j+1:
                        continue
                    a, b = prior[j], batch[j]
                    if not (a.position and b.position and a.anchor and a.anchor == b.anchor
                            and a.direction == b.direction and a.kind == b.kind == "text"
                            and abs(a.position[1] - b.position[1]) <= .014
                            and abs(a.position[0] - b.position[0]) <= .02):
                        continue
                    if not _possible_glyph_drift(normalized(a.body), normalized(b.body)):
                        continue
                    if (sum(equivalent(b, other) for other in batch) == 1
                            and any(b.anchor == other.anchor and equivalent(b, other) for other in older)):
                        reused[j] = j
        # The first visible bubble can be clipped at the top after scrolling.
        # Require a long exact multi-line suffix and two matching successors.
        boundary = reused if 1 in reused and 2 in reused else (overlap(prior, batch[:3]) if len(batch) >= 3 else {})
        if (len(batch) >= 3 and 1 in boundary and 2 in boundary and boundary[2] == boundary[1] + 1
                and boundary[1] > 0 and not batch[0].anchor and previous_at.date() == at.date()
                and 0 <= (at - previous_at).total_seconds() <= 7200):
            former = prior[boundary[1]-1]
            fragment = normalized(batch[0].body)
            if (len(fragment) >= 40 and former.direction == batch[0].direction
                    and normalized(former.body).endswith(fragment)):
                redisplayed.add(0)
        for j, msg in enumerate(batch):
            if j in reused or j in redisplayed:
                continue
            if (j == 0 and prior and msg.kind == prior[-1].kind == "text"
                    and msg.direction == prior[-1].direction
                    and msg.anchor == prior[-1].anchor and previous_at.date() == at.date()
                    and 0 <= (at - previous_at).total_seconds() <= 120):
                left = prior[-1].body.splitlines()
                right = msg.body.splitlines()
                for k in range(min(len(left), len(right)), 1, -1):
                    tail = [normalized(x) for x in left[-k:]]
                    if len(set(tail)) > 1 and tail == [normalized(x) for x in right[:k]]:
                        msg = replace(msg, body="\n".join(right[k:]))
                        break
                else:
                    suffix = _continuation(prior[-1], msg)
                    if suffix:
                        msg = replace(msg, body=suffix)
            if msg.body:
                yield msg

    def add(self, owner, at, batch):
        old_at, old = self.previous.get(owner, (at, []))
        self.previous[owner] = at, batch
        complete = self.complete.pop(owner, None)
        seconds = (at-old_at).total_seconds()
        if not 0 <= seconds <= 48*3600:
            return {}
        same_day = old_at.date() == at.date()
        if same_day and old and batch:
            # A partial OCR read may omit one or more bubbles. Recover only
            # at their original positions. All scroll and prefix comparisons
            # below still use the actual immediately preceding frame.
            reference = complete if complete is not None else old
            stationary = _stationary_subset(reference, batch[:len(reference)])
            if stationary:
                if len(batch) < len(reference):
                    self.complete[owner] = reference
                return stationary
        # An empty OCR pass is not evidence that a chat became empty.
        if not batch and same_day and old and seconds <= 30:
            self.previous[owner] = old_at, old
            return {}
        # Compare the entire preceding viewport, including previously suppressed
        # bubbles. Match each occurrence at most once and keep a newly appended
        # identical reply. A different time anchor always starts a new turn.
        if seconds <= 900 and same_day and old and batch:
            common = min(len(old), len(batch))
            if all(equivalent(old[i], batch[i]) and old[i].anchor == batch[i].anchor
                   for i in range(common)):
                return {i: i for i in range(common)}
        matches = overlap(old, batch)
        if (same_day and any(b.anchor for b in batch)
                and (seconds > 900 or len(matches) < min(len(old), len(batch)))):
            anchored = _anchored_overlap(old, batch)
            if anchored and (seconds > 900 or len(anchored) > len(matches)):
                return anchored
        if seconds > 900:
            # Redisplaying yesterday's viewport needs stronger evidence than a scroll.
            exact = {normalized(batch[j].body) for j,k in matches.items()
                     if normalized(batch[j].body) == normalized(old[k].body)}
            if len(exact) < 4 or sum(map(len, exact)) < 30:
                return {}
        return matches


def frames(conn, since=None, until=None, watch_only=False, *, build=None, include_ids=None):
    from . import frame_index
    if build is None and not (since or until or watch_only):
        indexed = frame_index.cached(conn)
        if indexed is not None:
            for frame in indexed:
                if include_ids is None or frame[0] in include_ids:
                    yield frame
            return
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
    from . import bubble_pixels as _bp
    db_path = None
    for row in conn.execute("pragma database_list").fetchall():
        if (row[1] if not isinstance(row, dict) else row["name"]) == "main":
            fname = row[2] if not isinstance(row, dict) else row["file"]
            if fname:
                db_path = Path(fname)
            break
    saved = {}
    if _bp.has_layouts(conn):
        saved = {r[0]: r[1] for r in conn.execute("select capture_id,boxes from capture_bubble_layouts")}

    # Only explicit, still-active user links share a viewport. A display
    # name or an unconfirmed legacy link is not sufficient evidence.
    aliases = {}
    if conn.execute("select 1 from sqlite_master where type='table' and name='contact_link_confirmations'").fetchone():
        aliases = {r[0]: (r[1], r[2]) for r in conn.execute("""
            select l.member_id,l.primary_id,p.name from contact_links l
            join contact_link_confirmations v using(member_id,primary_id)
            join people p on p.id=l.primary_id""")}
    prepared = []
    for cid, records in groupby(conn.execute(query, args), key=lambda r:r[0]):
        rows = list(records)
        _, owner, name, stamp = rows[0][:4]
        obs_list = [OCRObservation(*r[4:11], sequence=r[11], role=r[12], subrole=r[13]) for r in rows]
        layout = split_window(obs_list)
        if not layout or layout.history or layout.title in UNASSIGNED:
            continue
        try:
            at = datetime.fromisoformat(stamp)
        except ValueError:
            continue
        if at.tzinfo is None:
            at = at.astimezone()
        tx_row = next((o for o in obs_list if o.source == "vision-right-validated"
                       and o.bbox and o.bbox_y > .92 and o.text.strip() == layout.title), None)
        tx = round(tx_row.bbox_x, 2) if tx_row is not None else None
        cc = [o.bbox_x + o.bbox_width / 2 for o in layout.body
              if _clock_row(o, pane_left=layout.pane_left)]
        prepared.append((cid, owner, name, at, layout, tx, statistics.median(cc) if cc else None, obs_list, stamp))

    by_tx = {}
    for item in prepared:
        if item[5] is not None and item[6] is not None:
            by_tx.setdefault(item[5], []).append(item)
    calib = {}
    for tx, items in by_tx.items():
        C = statistics.median(it[6] for it in items)
        cand = []
        for it in items:
            for o in it[4].body:
                if not o.bbox or o.bbox_height < .013 or o.bbox_width < .02:
                    continue
                t = o.text.strip()
                if CLOCK.fullmatch(normalized(t)) or CHROME_OCR.fullmatch(t) or FILE_SIZE.fullmatch(t) or FILE_BADGE.fullmatch(t):
                    continue
                cand.append(o)
        pair = _calib_pair_from_cand(cand, C) if len(cand) >= 20 else None
        pane_w = max(0.2, 1.0 - max(0.0, tx - 0.018))
        if pair is not None and pair[1] - pair[0] >= max(0.12, 0.35 * pane_w):
            calib[tx] = (pair[0], pair[1], C)

    for cid, owner, name, at, layout, tx, _, _, stamp_iso in prepared:
        if include_ids is not None and cid not in include_ids:
            continue
        geom = calib.get(tx)
        key = aliases.get(owner, (owner, layout.title))
        if build is not None and cid in saved:
            old,fresh = build
            sig = frame_index._digest([frame_index.VERSION,key,name,stamp_iso,geom,saved[cid],
                                       [vars(o) for o in layout.body]])
            if cid in old and old[cid][0]==sig:
                try:
                    frame = frame_index._unpack(cid,old[cid][1])
                except (KeyError,TypeError,ValueError):
                    pass
                else:
                    fresh[cid] = old[cid]
                    yield frame
                    continue
        if cid in saved:
            bboxes = json.loads(saved[cid])
        else:
            try:
                img_p = conn.execute("select image_path from captures where id=?", (cid,)).fetchone()[0]
            except sqlite3.OperationalError:
                img_p = None
            img_path = Path(img_p) if img_p and Path(img_p).is_file() else _bp.find_image_for_timestamp(db_path, stamp_iso)
            bboxes = (
                _bp.detect_bubble_boxes(img_path, pane_left=layout.pane_left)
                if img_path is not None
                else None
            )
        batch = bubbles(layout, at, geom=geom, bboxes=bboxes)
        for bubble in batch:
            if bubble.slots:
                top = max((layout.body[i] for i in bubble.slots), key=lambda r: r.bbox_y)
                bubble.position = (top.bbox_x, top.bbox_y)
        frame = (cid, key, layout.title if name in UNASSIGNED else name, at, batch)
        if build is not None and cid in saved:
            fresh[cid] = (sig,frame_index._pack(frame))
        yield frame


def reconstruct(conn, since=None, until=None, watch_only=False, *, prepared=None):
    from . import speech_time
    from .privacy import redact_text
    live = {r[0] for r in conn.execute("select id from captures where source in ('watch','workbuddy-watch')")}
    stream = Stream()
    screens, batches = [], {}
    for cid, owner, name, at, batch in (prepared if prepared is not None else frames(conn, since, until, watch_only)):
        emitted = {}
        for msg in stream.delta(owner, at, batch):
            if is_file_bubble_body(msg.body, getattr(msg, "kind", "text")):
                continue
            item = speech_time.annotate(dict(capture_id=cid, captured_at=at.isoformat(), name=name, direction=msg.direction,
                       speaker=msg.speaker, message_at=None, time_anchor=msg.anchor[0] if msg.anchor else None,
                       time_basis=msg.anchor[1] if msg.anchor else "unknown", anchor_raw=msg.anchor_raw, body=msg.body, inferred=True,
                       summary=redact_text(msg.body), evidence_id=str(msg.slots)))
            emitted[msg.slots] = item
        screens.append(((owner,name),at,speech_time.viewport(batch,emitted)))
        batches[cid] = (list(emitted.values()),speech_time.old_viewport(batch,at))
    speech_time.enrich_overlaps(screens)
    for cid,(items,old) in batches.items():
        if items and cid in live:
            speech_time.estimate_frame(items,items[0]["captured_at"],old_frame=old)
        for item in items:
            speech_time.finalize(item)
            item.pop("summary")
            item.pop("evidence_id")
            yield item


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
        from . import crm, group_friends
        conn.execute("pragma query_only=on")
        conn.execute("pragma trusted_schema=off")
        conn.execute("begin")
        group_map = group_friends.group_source_map(conn)
        hidden = crm.hidden_names(conn)
        rows = [r for r in reconstruct(conn, start - timedelta(hours=48), end, True)
                if datetime.fromisoformat(r["captured_at"]) >= start]
        seen_cids = {r.get("capture_id") for r in rows}
        for r in rows:
            gname = group_map.get(r.get("capture_id"))
            if gname:
                r["group_name"] = gname
        if group_map:
            for cid, stamp, title, body, speaker, msg_at in conn.execute("""
                    select c.id, c.captured_at, a.title, d.body, d.speaker, d.message_at
                    from library_documents d join captures c on c.id=d.capture_id
                    join allowed a on a.cid=c.id
                    join capture_group_sources g on g.capture_id=c.id
                    where d.zone='正文'
                      and not exists(select 1 from library_dirty where capture_id=c.id)"""):
                if cid in seen_cids or title in hidden:
                    continue
                try:
                    if datetime.fromisoformat(stamp) < start:
                        continue
                except ValueError:
                    continue
                rows.append(dict(
                    capture_id=cid, captured_at=stamp, name=title,
                    speaker=speaker or title, direction="incoming",
                    body=body, time_anchor=msg_at, message_at=msg_at,
                    group_name=group_map[cid], inferred=False,
                ))
    from .speech_time import annotate, group_mark, estimate_frame
    for r in rows:
        if r.get("group_name") and not r.get("message_at"):
            anchor, marker = group_mark(r.get("body"), r["captured_at"])
            if marker:
                r.update(time_anchor=anchor[0] if anchor else None,time_basis=anchor[1] if anchor else "unknown",anchor_raw=marker)
        if "date_source" not in r:
            annotate(r)
        if r.get("group_name"):
            estimate_frame([r],r["captured_at"])
    result = dict(start=start.isoformat(), end=end.isoformat(), total=len(rows),
                  unknown_time=sum(not (r.get("message_date") or r.get("estimated_date")) for r in rows))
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
