"""Unified message structuring for bubbles, timeline, summaries and tasks.

Media, sticker, quote and system rows never leak inner text into task or tag
extraction. Only the fresh reply of a quote bubble is eligible for analysis.
"""
from __future__ import annotations

from hashlib import sha256
import json
import re
import unicodedata

from .timeline import CLOCK, normalized, separator, FILE_SIZE, is_pure_filename_bubble

KINDS = ("text", "voice", "image", "file", "sticker", "quote", "system", "unknown")

VOICE = re.compile(r"^\[?\s*语音\s*(?:(\d+)\s*(?:秒|\"|″)?)?\s*\]?$")
STICKER = re.compile(r"^\[(?:贴图文字|贴图|表情|动画表情)(?:\s+[^\]]*)?\]$")
FILE = re.compile(r"^\[(?:文件|文档)(?:[：:\s]+([^\]]*))?\]$")
IMAGE = re.compile(r"^\[(?:图片|图像)(?:[^\]]*)\]$|^图片$")
QUOTE = re.compile(r"^\[引用[：:]\s*([^\]]*?)\s*\]\s*(.*)$", re.S)
QUOTE_LINE = re.compile(r"^(?:引用|回复)\s*[：:]\s*(.+?)(?:\n+|$)(.*)$", re.S)
SYSTEM = re.compile(
    r"(撤回了一条消息|^以上是打招呼的内容|^你已添加了|^现在可以开始聊天|^对方已开启|^你已开启"
    r"|^群聊邀请|^你邀请|^加入了群聊|^修改群名为|^领取了你的红包|^拍了拍)"
)


def classify(text: str) -> dict:
    raw = (text or "").strip()
    result = {
        "kind": "text", "summary": raw, "body": raw, "media_label": None,
        "quote_text": None, "reply_text": None, "extractable": bool(raw),
        "duration_seconds": None, "file_name": None,
    }
    if not raw:
        result.update(kind="unknown", extractable=False)
        return result

    q = QUOTE.match(raw) or QUOTE_LINE.match(raw)
    if q:
        quote_text, reply = q.group(1).strip(), q.group(2).strip()
        result.update(
            kind="quote", quote_text=quote_text or None, reply_text=reply or None,
            summary=reply or "[引用]", body=reply, extractable=bool(reply),
        )
        return result

    if SYSTEM.search(raw):
        result.update(kind="system", summary=raw, body="", extractable=False)
        return result

    if FILE_SIZE.fullmatch(raw):
        result.update(kind="file", summary="[文件]", body="", media_label="[文件]", extractable=False)
        return result

    if is_pure_filename_bubble(raw):
        result.update(kind="file", summary="[文件]", body="", media_label="[文件]", extractable=False)
        return result

    m = VOICE.match(raw)
    if m:
        dur = int(m.group(1)) if m.group(1) else None
        label = f"[语音 {dur}秒]" if dur is not None else "[语音]"
        result.update(kind="voice", summary=label, body="", media_label=label,
                      duration_seconds=dur, extractable=False)
        return result

    if STICKER.match(raw):
        result.update(kind="sticker", summary="[贴图]", body="", media_label="[贴图]",
                      extractable=False)
        return result

    m = FILE.match(raw)
    if m:
        name = (m.group(1) or "").strip() or None
        label = f"[文件 {name}]" if name else "[文件]"
        result.update(kind="file", summary=label, body="", media_label=label,
                      file_name=name, extractable=False)
        return result

    if IMAGE.match(raw):
        result.update(kind="image", summary="[图片]", body="", media_label="[图片]",
                      extractable=False)
        return result

    return result


def anchor_details(anchor_text: str | None, at, *, historical_view: bool = False) -> dict:
    """Keep segment label, display anchor and message timestamp strictly separate."""
    raw = (anchor_text or "").strip() or None
    tz = getattr(at, "tzinfo", None)
    tz_name = str(tz) if tz is not None else None
    if not raw or at is None:
        return dict(anchor_raw=raw, time_anchor=None, time_basis="unknown",
                    message_at=None, time_quality="unknown", timezone=tz_name)
    parsed = separator(raw, at)
    if not parsed:
        return dict(anchor_raw=raw, time_anchor=None, time_basis="unknown",
                    message_at=None, time_quality="unknown", timezone=tz_name)
    anchor_iso, basis = parsed
    norm = normalized(raw)
    has_date = bool(re.search(r"(?:今天|昨天|前天|周[一二三四五六日天]|星期[一二三四五六日天]|月|\d{4}年|\d{1,2}[./-]\d{1,2})", norm))
    if not has_date and (historical_view or CLOCK.fullmatch(norm)):
        return dict(anchor_raw=raw, time_anchor=anchor_iso, time_basis="clock_only",
                    message_at=None, time_quality="clock_only", timezone=tz_name)
    quality = {"dated": "dated", "inferred_year": "inferred_year",
               "relative": "relative", "inferred_day": "inferred_day"}.get(basis, "unknown")
    return dict(anchor_raw=raw, time_anchor=anchor_iso, time_basis=basis,
                message_at=None, time_quality=quality, timezone=tz_name)


def message_id(owner_id: int, kind: str, summary: str, direction: str, anchor_raw: str | None,
               occurrence: int = 0, salt: str = "") -> str:
    key = [int(owner_id), kind, direction, "".join(unicodedata.normalize("NFKC", summary).split()),
           anchor_raw or "", int(occurrence), salt or ""]
    return "m_" + sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()[:24]


def merge_sequences(previous: list[str], current: list[str]) -> list[str]:
    """Suffix-prefix overlap of adjacent frames; never global dedupe."""
    if not previous:
        return list(current)
    if not current:
        return list(previous)
    limit = min(len(previous), len(current))
    for k in range(limit, 0, -1):
        if [normalized(x) for x in previous[-k:]] == [normalized(x) for x in current[:k]]:
            return list(previous) + list(current[k:])
    return list(previous) + list(current)


def _key_name(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value).split()).casefold()
