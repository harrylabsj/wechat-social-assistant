"""Split visible WeChat evidence before assigning it to a conversation."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Sequence

from .observations import OCRObservation
from .parser import TIME_RE, is_noise_line


@dataclass(frozen=True)
class Layout:
    title: str
    body: tuple[OCRObservation, ...]
    sidebar: tuple[OCRObservation, ...] = ()
    history: bool = False
    pane_left: float | None = None

    @property
    def transcript(self) -> str:
        return "\n".join(row.text for row in self.body)


def clean_title(value: str | None) -> str | None:
    title = re.sub(r"^[\s『「《〈【\[]+|[\s』」》〉】\]]+$", "", (value or "").strip()).strip()
    if not title or len(title) > 60 or title in {"微信会话列表", "聊天列表", "会话列表", "WeChat", "微信"}:
        return None
    if is_noise_line(title) or TIME_RE.match(title) or not re.search(r"[\w\u3400-\u9fff]", title):
        return None
    return title


def _is_control(row: OCRObservation) -> bool:
    return row.role in {"AXButton", "AXTextField", "AXTextArea", "AXComboBox"}


def split_window(rows: Sequence[OCRObservation]) -> Layout | None:
    """Vision uses lower-left coordinates. Only separate a supported layout."""
    boxes = [(row, row.bbox) for row in rows if row.bbox]
    if not boxes:
        return None
    right = [r for r, _ in boxes if r.source == "vision-right-validated"]
    if len(right) == 1 and clean_title(right[0].text):
        tx = right[0].bbox_x
        p_left = 0.0 if tx < 0.03 else max(0.0, tx - 0.018)
        return Layout(
            clean_title(right[0].text),
            tuple(r for r, _ in boxes if r.source == "vision-right-body"),
            pane_left=p_left,
        )
    history = next((r for r, (x, y, _, _) in boxes
                    if not _is_control(r) and x < .2 and y > .87 and r.text.endswith("聊天记录")), None)
    if history:
        return Layout(history.text, tuple(r for r, (_, y, _, _) in boxes
                                          if y < history.bbox_y - .018 and not _is_control(r)), history=True)
    search_rows = [(x, x + w, y, r) for r, (x, y, w, _) in boxes
                   if y > .91 and ("搜索" in r.text or r.text.casefold().endswith("search"))]
    has_search = bool(search_rows)
    min_header_x = max((xr for _, xr, _, _ in search_rows), default=0.0)
    headers = [(y, x, r) for r, (x, y, _, _) in boxes
               if not _is_control(r) and max(0.0, min_header_x) <= x <= .82 and y >= .94
               and not ("搜索" in r.text or r.text.casefold().endswith("search"))
               and clean_title(r.text)]
    if not headers:
        return None
    # A small unread indicator sometimes sits left of the title on the same line.
    top, left, header = min(
        headers,
        key=lambda h: (h[1] < min_header_x + .06 and len(h[2].text) == 1, h[1], -h[0]),
    )
    # Require the search control as a second anchor before assigning a window.
    boundary = max(0.0, left - .012)
    sidebar = tuple(r for r, (x, y, _, _) in boxes if x < boundary and y < .94 and not _is_control(r))
    if not has_search and header.source != "vision-direct-validated":
        return None
    body = tuple(r for r, (x, y, _, _) in boxes
                 if x >= boundary and y < top - .022 and not _is_control(r))
    return Layout(clean_title(header.text) or "", body, sidebar, pane_left=boundary)


def sidebar_titles(layout: Layout) -> tuple[str, ...]:
    """Pair aligned title / preview rows. These are labels, never identities."""
    result = []
    for i, row in enumerate(layout.sidebar):
        for later in layout.sidebar[i + 1:]:
            gap = row.bbox_y - later.bbox_y
            if gap > .036:
                break
            if .009 < gap < .032 and abs(row.bbox_x - later.bbox_x) < .009:
                name = clean_title(re.sub(r"\s*\d{1,2}[:：]\d{2}\s*$", "", row.text))
                if name and not name.isnumeric() and not re.search(r"[:：]|^\[", name):
                    result.append(name)
                break
    return tuple(dict.fromkeys(result))


PENDING = "待确认会话"
UNASSIGNED = frozenset({PENDING, "微信会话列表", "会话列表", "聊天列表", "未知联系人", "微信", "WeChat"})


def uncertain_window(rows: Sequence[OCRObservation]) -> bool:
    """A two-column screen without its anchors must not become a transcript."""
    boxes = [(r.text, r.bbox_x, r.bbox_y) for r in rows if r.bbox]
    if not boxes:
        return False
    search = any(y > .91 and ("搜索" in t or t.lower().endswith("search")) for t, x, y in boxes)
    if search:
        return True
    xs = sorted(x for _, x, _ in boxes)
    # Detect a clear two-column horizontal split at any left/right ratio.
    split = None
    for a, b in zip(xs, xs[1:]):
        if a < 0.72 and b - a >= 0.08:
            left_n = sum(1 for _, x, _ in boxes if x <= a)
            right_rows = [(t, x, y) for t, x, y in boxes if x >= b]
            if left_n >= 1 and right_rows:
                split = (left_n, right_rows)
                if left_n >= 3 or any(y >= .93 for _, _, y in right_rows):
                    return True
    return False


def history_messages(layout: Layout, edits: dict[int, str] | None = None, speakers: dict[int, str] | None = None):
    """Only return complete timestamp/sender pairs. Preserve the source screen."""
    if not layout.history:
        return

    def effective(row):
        return edits.get(row.sequence, row.text) if edits else row.text

    # Even a rejected timestamp still separates speakers in the original image.
    stamps = [r for r in layout.body if r.bbox_x > .58 and (re.search(r"\d{1,2}[:：]\d{2}", r.text)
              or re.search(r"\d{1,2}[:：]\d{2}", effective(r)))]
    stamps.sort(key=lambda r: -r.bbox_y)
    for i, stamp in enumerate(stamps):
        if not re.fullmatch(r"\d{4}[年./-]\d{1,2}[月./-]\d{1,2}日?\s*\d{1,2}[:：]\d{2}(?:[:：]\d{2})?", effective(stamp).strip()):
            continue
        names = [(speakers or {}).get(r.sequence, effective(r)) for r in layout.body
                 if .08 < r.bbox_x < .40 and abs(r.bbox_y - stamp.bbox_y) < .010]
        if len(names) != 1 or not names[0]:
            continue
        floor = stamps[i+1].bbox_y + .011 if i+1 < len(stamps) else -1
        block = [r for r in layout.body if effective(r) and r.bbox_x > .095
                 and floor < r.bbox_y < stamp.bbox_y - .011]
        overrides = {speakers[r.sequence] for r in block if speakers and r.sequence in speakers}
        if block and len(overrides) <= 1:
            yield effective(stamp), next(iter(overrides), names[0]), "\n".join(map(effective, block))


def interface_kind(text: str) -> str | None:
    """Only classify compact, multi-control screens, never individual chat keywords."""
    lines = {re.sub(r"\s+", "", s).casefold() for s in text.splitlines() if s.strip()}
    if len(lines) > 24 or len(text) > 500:
        return None
    if ({"进入微信", "切换账号"} <= lines or {"登录", "切换账号"} <= lines
            or {"切换帐号", "进入微信"} <= lines or {"login", "switchaccount"} <= lines
            or {"请在手机上确认登录", "取消"} <= lines):
        return "login"
    if len(lines & {"账号设置", "通用设置", "快捷键", "消息通知", "文件管理", "关于微信"}) >= 3:
        return "settings"
    if "搜索" in lines and len(lines & {"搜索结果", "搜一搜", "聊天记录", "最近搜索", "搜索指定内容"}) >= 2:
        return "search"
    return None
