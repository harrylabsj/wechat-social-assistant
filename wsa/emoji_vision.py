"""Offline colored WeChat emoji icon detector, template matcher, and OCR merger.

Detects compact high-saturation emoji icons inside WeChat message bubbles,
recognizes common WeChat emojis (e.g. 👍, 🙏, 😊) via lightweight 8x8 color-grid
templates (falling back to ``[表情]`` for unseen colored emojis), masks them
with the local bubble background before OCR so Vision/WinRT never misreads
icons as garbled Chinese characters, and merges recognized emojis back into the
OCR observations at their exact horizontal positions.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
import json
from pathlib import Path

from .observations import OCRObservation

_TEMPLATES_PATH = Path(__file__).resolve().parent / "emoji_templates.json"
_TEMPLATES_CACHE: dict[str, list[list[int]]] | None = None
MATCH_THRESHOLD = 0.85


@dataclass(frozen=True)
class DetectedEmoji:
    symbol: str
    confidence: float
    bbox_x: float
    bbox_y: float
    bbox_width: float
    bbox_height: float


def load_templates() -> dict[str, list[list[int]]]:
    global _TEMPLATES_CACHE
    if _TEMPLATES_CACHE is None:
        if _TEMPLATES_PATH.is_file():
            _TEMPLATES_CACHE = json.loads(_TEMPLATES_PATH.read_text(encoding="utf-8"))
        else:
            _TEMPLATES_CACHE = {}
    return _TEMPLATES_CACHE


def _is_wechat_green_bg(r: int, g: int, b: int) -> bool:
    return g > r + 35 and g > b + 35 and r > 110


def _is_white_bubble_bg(r: int, g: int, b: int) -> bool:
    return r >= 235 and g >= 235 and b >= 235


def _is_bubble_bg(r: int, g: int, b: int) -> bool:
    return _is_white_bubble_bg(r, g, b) or _is_wechat_green_bg(r, g, b)


def _is_emoji_fg(r: int, g: int, b: int) -> bool:
    mx = r if r >= g and r >= b else (g if g >= b else b)
    mn = r if r <= g and r <= b else (g if g <= b else b)
    return (mx - mn >= 32) and not _is_wechat_green_bg(r, g, b)


def _signature_8x8(width: int, rgba: bytes | bytearray, x0: int, y0: int, x1: int, y1: int) -> list[list[int]]:
    bw = x1 - x0
    bh = y1 - y0
    vec: list[list[int]] = []
    for gy in range(8):
        ry0 = y0 + gy * bh // 8
        ry1 = max(ry0 + 1, y0 + (gy + 1) * bh // 8)
        for gx in range(8):
            rx0 = x0 + gx * bw // 8
            rx1 = max(rx0 + 1, x0 + (gx + 1) * bw // 8)
            fg = tot = rs = gs = bs = 0
            for y in range(ry0, ry1):
                row_off = y * width * 4
                for x in range(rx0, rx1):
                    idx = row_off + x * 4
                    r, g, b = rgba[idx], rgba[idx + 1], rgba[idx + 2]
                    tot += 1
                    if _is_emoji_fg(r, g, b):
                        fg += 1
                        rs += r
                        gs += g
                        bs += b
            if fg:
                vec.append([int(round(fg * 100 / tot)), rs // fg, gs // fg, bs // fg])
            else:
                vec.append([0, 0, 0, 0])
    return vec


def _similarity(sig1: list[list[int]], sig2: list[list[int]]) -> float:
    total = 0.0
    for (f1, r1, g1, b1), (f2, r2, g2, b2) in zip(sig1, sig2):
        occ = 1.0 - abs(f1 - f2) / 100.0
        if f1 > 10 and f2 > 10:
            col = 1.0 - (abs(r1 - r2) + abs(g1 - g2) + abs(b1 - b2)) / 765.0
            total += 0.5 * occ + 0.5 * col
        else:
            total += occ
    return total / 64.0


def match_emoji(sig: list[list[int]], templates: dict[str, list[list[int]]] | None = None) -> tuple[str, float]:
    tpls = load_templates() if templates is None else templates
    best_symbol = "[表情]"
    best_score = 0.0
    for symbol, tpl in tpls.items():
        score = _similarity(sig, tpl)
        if score > best_score:
            best_score = score
            best_symbol = symbol
    if best_score >= MATCH_THRESHOLD:
        return best_symbol, round(best_score, 3)
    return "[表情]", round(best_score, 3)


def _sample_surrounding_bg(width: int, height: int, rgba: bytes | bytearray, x0: int, y0: int, x1: int, y1: int) -> tuple[tuple[int, int, int] | None, float]:
    """Sample ring 2..3px outside the box; return median bubble-bg RGB and ratio of bubble-bg pixels."""
    bg_pixels: list[tuple[int, int, int]] = []
    total = 0
    for y in (max(0, y0 - 3), min(height - 1, y1 + 2)):
        for x in range(max(0, x0 - 2), min(width, x1 + 2), 2):
            idx = (y * width + x) * 4
            r, g, b = rgba[idx], rgba[idx + 1], rgba[idx + 2]
            total += 1
            if _is_bubble_bg(r, g, b):
                bg_pixels.append((r, g, b))
    for x in (max(0, x0 - 3), min(width - 1, x1 + 2)):
        for y in range(max(0, y0), min(height, y1), 2):
            idx = (y * width + x) * 4
            r, g, b = rgba[idx], rgba[idx + 1], rgba[idx + 2]
            total += 1
            if _is_bubble_bg(r, g, b):
                bg_pixels.append((r, g, b))
    if not total or not bg_pixels:
        return None, 0.0
    ratio = len(bg_pixels) / total
    bg_pixels.sort()
    return bg_pixels[len(bg_pixels) // 2], ratio


def detect_and_mask_emojis(
    width: int,
    height: int,
    rgba: bytes | bytearray,
    *,
    crop_x: int = 0,
    crop_y: int = 0,
    full_width: int | None = None,
    full_height: int | None = None,
) -> tuple[list[DetectedEmoji], bytearray]:
    """Find colored emoji icons inside chat bubbles and mask them with local bubble background."""
    fw = full_width or width
    fh = full_height or height
    out = bytearray(rgba)
    if width < 200 or height < 120:
        return [], out

    # Exclude left and right avatar columns of the right chat pane.
    x_min = max(4, int(width * 0.045))
    x_max = min(width - 4, int(width * 0.945))
    min_dim = max(12, int(fh * 0.010))
    max_dim = min(64, max(28, int(fh * 0.032)))

    # Coarse 2x2 grid scan for high-saturation non-green-bg pixels.
    gw = (x_max - x_min + 1) // 2
    gh = (height + 1) // 2
    mask = bytearray(gw * gh)
    for gy in range(gh):
        py = gy * 2
        row_off = py * width * 4
        m_off = gy * gw
        for gx in range(gw):
            px = x_min + gx * 2
            idx = row_off + px * 4
            if _is_emoji_fg(rgba[idx], rgba[idx + 1], rgba[idx + 2]):
                mask[m_off + gx] = 1

    visited = bytearray(gw * gh)
    templates = load_templates()
    detected: list[DetectedEmoji] = []

    for gy in range(gh):
        m_off = gy * gw
        for gx in range(gw):
            pos = m_off + gx
            if not mask[pos] or visited[pos]:
                continue
            q = deque([(gx, gy)])
            visited[pos] = 1
            min_gx = max_gx = gx
            min_gy = max_gy = gy
            cells = 0
            while q:
                cx, cy = q.popleft()
                cells += 1
                if cx < min_gx:
                    min_gx = cx
                if cx > max_gx:
                    max_gx = cx
                if cy < min_gy:
                    min_gy = cy
                if cy > max_gy:
                    max_gy = cy
                for nx in range(max(0, cx - 1), min(gw, cx + 2)):
                    for ny in range(max(0, cy - 1), min(gh, cy + 2)):
                        npos = ny * gw + nx
                        if mask[npos] and not visited[npos]:
                            visited[npos] = 1
                            q.append((nx, ny))
            if cells < 16:
                continue
            bx0 = max(x_min, x_min + min_gx * 2 - 2)
            by0 = max(0, min_gy * 2 - 2)
            bx1 = min(x_max, x_min + max_gx * 2 + 3)
            by1 = min(height, max_gy * 2 + 3)
            bw = bx1 - bx0
            bh = by1 - by0
            if not (min_dim <= bw <= max_dim and min_dim <= bh <= max_dim):
                continue
            aspect = bw / max(1, bh)
            if not (0.72 <= aspect <= 1.38):
                continue

            # Tighten box to exact fg pixels.
            tx0, ty0, tx1, ty1 = bx1, by1, bx0, by0
            fg_px = 0
            for y in range(by0, by1):
                row_off = y * width * 4
                for x in range(bx0, bx1):
                    idx = row_off + x * 4
                    if _is_emoji_fg(rgba[idx], rgba[idx + 1], rgba[idx + 2]):
                        fg_px += 1
                        if x < tx0:
                            tx0 = x
                        if x + 1 > tx1:
                            tx1 = x + 1
                        if y < ty0:
                            ty0 = y
                        if y + 1 > ty1:
                            ty1 = y + 1
            if fg_px < 40 or tx1 <= tx0 or ty1 <= ty0:
                continue
            tw, th = tx1 - tx0, ty1 - ty0
            if not (min_dim <= tw <= max_dim and min_dim <= th <= max_dim):
                continue
            if not (0.72 <= tw / max(1, th) <= 1.38):
                continue

            bg_rgb, bg_ratio = _sample_surrounding_bg(width, height, rgba, tx0, ty0, tx1, ty1)
            if bg_rgb is None or bg_ratio < 0.55:
                continue

            sig = _signature_8x8(width, rgba, tx0, ty0, tx1, ty1)
            symbol, conf = match_emoji(sig, templates)
            # Only mask and replace verified known emoji templates so colored URL links
            # (e.g. blue http:// text) or colored UI glyphs are never overwritten with [表情].
            if symbol == "[表情]":
                continue

            # Mask emoji area with sampled bubble background so OCR never outputs garbled text.
            br, bg, bb = bg_rgb
            mx0, my0 = max(0, tx0 - 1), max(0, ty0 - 1)
            mx1, my1 = min(width, tx1 + 1), min(height, ty1 + 1)
            for y in range(my0, my1):
                row_off = y * width * 4
                for x in range(mx0, mx1):
                    idx = row_off + x * 4
                    out[idx] = br
                    out[idx + 1] = bg
                    out[idx + 2] = bb
                    out[idx + 3] = 255

            # Normalized bottom-left coordinates matching Vision / OCRObservation contract.
            norm_x = (crop_x + tx0) / fw
            norm_y = (fh - (crop_y + ty1)) / fh
            norm_w = tw / fw
            norm_h = th / fh
            detected.append(DetectedEmoji(symbol, conf, norm_x, norm_y, norm_w, norm_h))

    detected.sort(key=lambda e: (-round(e.bbox_y, 2), e.bbox_x))
    return detected, out


def merge_emojis_into_observations(
    observations: tuple[OCRObservation, ...] | list[OCRObservation],
    emojis: list[DetectedEmoji],
    *,
    source: str = "vision-right-body",
) -> tuple[OCRObservation, ...]:
    """Insert detected emojis into same-line OCR text or emit standalone emoji observations."""
    if not emojis:
        return tuple(observations)
    obs_list = list(observations)
    unmatched: list[DetectedEmoji] = []
    line_attachments: dict[int, list[DetectedEmoji]] = {}

    for em in emojis:
        em_mid_y = em.bbox_y + em.bbox_height / 2.0
        best_idx = None
        best_dist = 1e9
        for idx, ob in enumerate(obs_list):
            if not ob.bbox:
                continue
            ob_mid_y = ob.bbox_y + ob.bbox_height / 2.0
            if abs(em_mid_y - ob_mid_y) > max(ob.bbox_height, em.bbox_height) * 0.95:
                continue
            # Must be adjacent to or inside the text line horizontally (within ~12% of window width).
            if em.bbox_x + em.bbox_width < ob.bbox_x - 0.12 or em.bbox_x > ob.bbox_x + ob.bbox_width + 0.12:
                continue
            dist = abs(em_mid_y - ob_mid_y)
            if dist < best_dist:
                best_dist = dist
                best_idx = idx
        if best_idx is not None:
            line_attachments.setdefault(best_idx, []).append(em)
        else:
            unmatched.append(em)

    merged: list[OCRObservation] = []
    for idx, ob in enumerate(obs_list):
        attached = line_attachments.get(idx)
        if not attached or not ob.bbox:
            merged.append(ob)
            continue
        attached.sort(key=lambda e: e.bbox_x)
        ob_left = ob.bbox_x
        ob_right = ob.bbox_x + ob.bbox_width
        prefix = [e for e in attached if e.bbox_x + e.bbox_width / 2.0 < ob_left + 0.004]
        suffix = [e for e in attached if e.bbox_x + e.bbox_width / 2.0 > ob_right - 0.004]
        middle = [e for e in attached if e not in prefix and e not in suffix]
        text = ob.text
        if middle and len(text) > 1:
            # Insert mid-line emojis proportionally by horizontal coordinate.
            chars = list(text)
            inserts: list[tuple[int, str]] = []
            for e in middle:
                frac = max(0.0, min(1.0, (e.bbox_x + e.bbox_width / 2.0 - ob_left) / max(ob.bbox_width, 1e-6)))
                pos = int(round(frac * len(chars)))
                inserts.append((pos, e.symbol))
            for pos, sym in sorted(inserts, key=lambda item: -item[0]):
                chars.insert(pos, sym)
            text = "".join(chars)
        new_text = "".join(e.symbol for e in prefix) + text + "".join(e.symbol for e in suffix)
        all_left = min([ob_left] + [e.bbox_x for e in attached])
        all_right = max([ob_right] + [e.bbox_x + e.bbox_width for e in attached])
        all_bottom = min([ob.bbox_y] + [e.bbox_y for e in attached])
        all_top = max([ob.bbox_y + ob.bbox_height] + [e.bbox_y + e.bbox_height for e in attached])
        merged.append(
            replace(
                ob,
                text=new_text,
                bbox_x=all_left,
                bbox_y=all_bottom,
                bbox_width=all_right - all_left,
                bbox_height=all_top - all_bottom,
            )
        )

    # Group standalone emoji lines (e.g. a bubble containing only "🙏🙏🙏").
    unmatched.sort(key=lambda e: (-e.bbox_y, e.bbox_x))
    groups: list[list[DetectedEmoji]] = []
    for em in unmatched:
        placed = False
        for grp in groups:
            ref = grp[-1]
            if (abs((em.bbox_y + em.bbox_height / 2.0) - (ref.bbox_y + ref.bbox_height / 2.0))
                    <= max(em.bbox_height, ref.bbox_height) * 0.9
                    and abs(em.bbox_x - (ref.bbox_x + ref.bbox_width)) <= 0.08):
                grp.append(em)
                placed = True
                break
        if not placed:
            groups.append([em])

    for grp in groups:
        grp.sort(key=lambda e: e.bbox_x)
        x0 = min(e.bbox_x for e in grp)
        y0 = min(e.bbox_y for e in grp)
        x1 = max(e.bbox_x + e.bbox_width for e in grp)
        y1 = max(e.bbox_y + e.bbox_height for e in grp)
        merged.append(
            OCRObservation(
                text="".join(e.symbol for e in grp),
                confidence=min(e.confidence for e in grp),
                bbox_x=x0,
                bbox_y=y0,
                bbox_width=x1 - x0,
                bbox_height=y1 - y0,
                source=source,
            )
        )

    merged.sort(key=lambda r: (-(r.bbox_y + r.bbox_height / 2.0) if r.bbox else 0.0, r.bbox_x if r.bbox else 0.0))
    # Rejoin horizontal fragments on the exact same line that were split when a mid-line emoji was masked.
    rejoined: list[OCRObservation] = []
    for item in merged:
        if (rejoined and item.bbox and rejoined[-1].bbox
                and abs((item.bbox_y + item.bbox_height / 2.0) - (rejoined[-1].bbox_y + rejoined[-1].bbox_height / 2.0))
                <= min(item.bbox_height, rejoined[-1].bbox_height) * 0.55):
            prev = rejoined[-1]
            # Order left-to-right on the same visual line.
            left_ob, right_ob = (prev, item) if prev.bbox_x <= item.bbox_x else (item, prev)
            gap = right_ob.bbox_x - (left_ob.bbox_x + left_ob.bbox_width)
            if -0.01 <= gap <= 0.06:
                x0 = min(left_ob.bbox_x, right_ob.bbox_x)
                y0 = min(left_ob.bbox_y, right_ob.bbox_y)
                x1 = max(left_ob.bbox_x + left_ob.bbox_width, right_ob.bbox_x + right_ob.bbox_width)
                y1 = max(left_ob.bbox_y + left_ob.bbox_height, right_ob.bbox_y + right_ob.bbox_height)
                rejoined[-1] = replace(
                    left_ob,
                    text=left_ob.text + right_ob.text,
                    bbox_x=x0,
                    bbox_y=y0,
                    bbox_width=x1 - x0,
                    bbox_height=y1 - y0,
                )
                continue
        rejoined.append(item)
    return tuple(replace(r, sequence=i) for i, r in enumerate(rejoined))
