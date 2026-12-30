"""Targeted group-chat capture for known local contacts only.

Privacy & scope rules:
- Never create a contact or directory entry for a group chat itself.
- Never store messages from unknown group members.
- Only messages authored by contacts that already exist in the local database
  (visible people / linked aliases / imported friend cards) are extracted,
  stored under that friend's person_id, and tagged with the originating
  ``group_name`` in ``capture_group_sources``.
- Storage is additive (``capture_group_sources`` table) and never bumps
  ``schema_migrations``. Read paths check table existence and never run DDL.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
import re
import sqlite3
import unicodedata

from . import crm, direct, identity
from .layout import UNASSIGNED
from .observations import OCRObservation
from .store import ingest_capture, now_iso
from .timeline import CLOCK, _join_bubble_rows, normalized

GROUP_SOURCES_DDL = """
create table if not exists capture_group_sources (
    capture_id integer primary key references captures(id) on delete cascade,
    group_name text not null
);
create index if not exists idx_capture_group_sources_name on capture_group_sources(group_name);
"""

_GROUP_COUNT_SUFFIX = re.compile(r"\s*[(\[（【]\s*\d+\s*[)\]）】]\s*$")
_GROUP_MARKER_RE = re.compile(r"\(\d+\)|（\d+）|群聊|群公告|群成员")
_SYSTEM_NOTICE_RE = re.compile(
    r"^(?:.*邀请.*加入了群聊|.*撤回了一条消息|.*拍了拍.*|.*修改群名为.*|以上是打招呼的内容|以下为新消息)$"
)


@dataclass(frozen=True)
class GroupFriendMessage:
    person_name: str
    sender_label: str
    body: str
    group_name: str
    time_anchor_raw: str | None = None
    observations: tuple[OCRObservation, ...] = ()
    occurrence: int = 1


def ensure_group_sources_table(conn: sqlite3.Connection) -> None:
    # executescript would commit the in-flight capture before its source.
    for statement in GROUP_SOURCES_DDL.split(";"):
        if statement.strip():
            conn.execute(statement)


def group_source_map(conn: sqlite3.Connection) -> dict[int, str]:
    """Read-only map of capture_id -> group_name. Never executes DDL."""
    if not conn.execute(
        "select 1 from sqlite_master where type='table' and name='capture_group_sources'"
    ).fetchone():
        return {}
    return {
        int(cid): gname
        for cid, gname in conn.execute("select capture_id, group_name from capture_group_sources")
        if gname
    }


def clean_group_name(raw: str) -> str:
    text = " ".join(unicodedata.normalize("NFKC", (raw or "")).split())
    text = _GROUP_COUNT_SUFFIX.sub("", text).strip()
    text = re.sub(r"\s*[\(\[（【]\d+$", "", text).strip()
    return text[:80]


def extract_group_name(top_rows: list[OCRObservation] | tuple[OCRObservation, ...]) -> str | None:
    """Extract clean group name from right-pane header observations if the window is a group chat."""
    if not top_rows:
        return None
    scans: dict[str, list[OCRObservation]] = {}
    for row in top_rows:
        if not row.bbox or not (row.text or "").strip():
            continue
        if row.source.startswith("right-"):
            label = row.source.partition("@")[0]
            scans.setdefault(label, []).append(row)
        elif row.bbox_y >= 0.94 and 0.16 <= row.bbox_x < 0.94:
            scans.setdefault(row.source, []).append(row)

    candidates: list[str] = []
    for label, lines in scans.items():
        # A pinned announcement below the title can start farther left.
        # Only combine fragments on the top line, never across header rows.
        center = max(r.bbox_y + r.bbox_height / 2 for r in lines)
        lines = [r for r in lines if r.bbox_y + r.bbox_height >= center]
        lines.sort(key=lambda r: r.bbox_x)
        joined = "".join(unicodedata.normalize("NFKC", r.text) for r in lines)
        if not _GROUP_MARKER_RE.search("".join(joined.split())):
            continue
        first = lines[0]
        if first.source.startswith("right-") and "@" in first.source:
            left = float(first.source.partition("@")[2])
            near = [r for r in lines if r.bbox_x < left + 0.12]
            raw_title = "".join(r.text.strip() for r in near[:2]) if near else first.text
        else:
            raw_title = first.text
        name = clean_group_name(raw_title)
        if name and len(name) >= 2:
            candidates.append(name)
    if not candidates:
        return None
    # Prefer the most common (or longest) cleaned group title across header passes.
    counts: dict[str, int] = {}
    for c in candidates:
        counts[c] = counts.get(c, 0) + 1
    return max(counts, key=lambda k: (counts[k], len(k)))


def _norm_key(name: str) -> str:
    return "".join(unicodedata.normalize("NFKC", (name or "")).casefold().split())


def load_known_friends(db: Path | str) -> dict[str, str]:
    """Return mapping of normalized friend name/alias -> canonical person name in local DB.

    Excludes group names, system pages, unassigned buckets and hidden contacts.
    """
    path = Path(db).resolve()
    if not path.is_file():
        return {}
    candidates: dict[str, set[str]] = {}
    blocked_keys: set[str] = set()
    card_aliases: set[str] = set()

    def register(key, target):
        if key:
            candidates.setdefault(key, set()).add(target)

    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)) as conn:
        conn.execute("pragma query_only=on")
        hidden = crm.hidden_names(conn)
        link_map = identity.links(conn)
        rows = conn.execute("select id, name from people").fetchall()
        id_to_canonical: dict[int, str] = {}
        for pid, name in rows:
            if not name or name in UNASSIGNED or not direct.acceptable(name):
                continue
            canonical = link_map.get(name, name)
            if name in hidden or canonical in hidden or not direct.acceptable(canonical):
                blocked_keys.update((_norm_key(name), _norm_key(canonical)))
                continue
            id_to_canonical[int(pid)] = canonical
            k_name = _norm_key(name)
            k_canon = _norm_key(canonical)
            if k_name:
                register(k_name, canonical)
            if k_canon:
                register(k_canon, canonical)
        # Also include imported friend-card nicknames/remarks that link to a local person
        # (or stand as imported friends).
        if conn.execute(
            "select 1 from sqlite_master where type='table' and name='contact_friend_cards'"
        ).fetchone():
            columns = {r[1] for r in conn.execute("pragma table_info(contact_friend_cards)")}
            account_column = "wechat_id" if "wechat_id" in columns else "null"
            kind_column = "source_kind" if "source_kind" in columns else "null"
            wx_owners = {}
            if any(r[1]=="wechat_id" for r in conn.execute("pragma table_info(people)")):
                for pid,wx in conn.execute("select id,wechat_id from people where wechat_id is not null"):
                    if wx.strip():
                        wx_owners.setdefault(wx.strip().casefold(),set()).add(id_to_canonical.get(pid))
            for pid, nick, remark, wx, kind in conn.execute(
                f"select person_id, nickname, remark, {account_column}, {kind_column} from contact_friend_cards"
            ):
                aliases = {_norm_key(value) for value in (nick, remark) if value}
                # Separate cards can share a display name even when neither has a people row.
                blocked_keys.update(aliases & card_aliases)
                card_aliases.update(aliases)
                target = id_to_canonical.get(int(pid)) if pid is not None else None
                if pid is not None and not target:
                    blocked_keys.update(aliases)
                    continue  # Never resurrect a hidden person through a card alias.
                owners = wx_owners.get((wx or "").strip().casefold(),set())
                if owners and (len(owners)!=1 or None in owners or (target and target not in owners)):
                    blocked_keys.update(aliases)
                    continue
                if not target and owners:
                    target = next(iter(owners))
                if not target and kind == "wechat_friend_profile_auto":
                    blocked_keys.update(aliases)
                    continue
                if not target:
                    cand = (remark or nick or "").strip()
                    if cand and direct.acceptable(cand) and cand not in hidden:
                        target = cand
                if not target:
                    blocked_keys.update(aliases)
                    continue
                for alias in (nick, remark):
                    k = _norm_key(alias or "")
                    if k:
                        register(k, target)
    return {k: next(iter(v)) for k, v in candidates.items() if len(v) == 1 and k not in blocked_keys}


def _looks_like_sender_label(row: OCRObservation, known_friends: dict[str, str], pane_left: float) -> str | None:
    """Return canonical friend name if this OCR line is a left-side group sender label."""
    if not row.bbox:
        return None
    text = (row.text or "").strip()
    if not text or len(text) > 40 or CLOCK.fullmatch(normalized(text)):
        return None
    # Group sender labels sit on the left side of the right chat pane, near the bubble left edge.
    pane_w = max(0.2, 1.0 - pane_left)
    rel_x = (row.bbox_x - pane_left) / pane_w
    if rel_x > 0.35 or row.bbox_width / pane_w > 0.55:
        return None
    key = _norm_key(text)
    return known_friends.get(key)


def body_rejection(row):
    """An OCR line can be inside a picture, even when it follows a real sender."""
    if not row.bbox or not row.text.strip():
        return "missing_geometry"
    text = normalized(row.text)
    if row.role in ("AXImage", "image") or row.source in ("image", "vision-image"):
        return "image"
    if row.bbox_height < .009 or (len(text) >= 12 and row.bbox_width / len(text) < .0045):
        return "image_detail"
    if row.confidence is not None and row.confidence < .45:
        return "low_confidence"
    return None


def extract_group_friend_messages(
    observations: list[OCRObservation] | tuple[OCRObservation, ...],
    group_name: str,
    known_friends: dict[str, str],
    *,
    pane_left: float = 0.25,
) -> list[GroupFriendMessage]:
    """Extract only incoming messages from known local friends inside a group chat body."""
    if not observations or not group_name or not known_friends:
        return []

    pane_w = max(0.2, 1.0 - pane_left)
    # Sort top-to-bottom (descending bbox_y), then left-to-right.
    rows = [r for r in observations if r.bbox and (r.text or "").strip()]
    rows.sort(key=lambda r: (-(r.bbox_y + r.bbox_height / 2.0), r.bbox_x))

    # Vision often scores even correctly read small names at 0.3. For a
    # low-score exact name require corroboration from a second distinct
    # label/body pair in the same column, never a fuzzy alias or text alone.
    def label_geometry(label, body):
        return (label.bbox_height <= body.bbox_height * .80
                and abs(label.bbox_x - body.bbox_x) <= .018
                and .002 <= label.bbox_y - body.bbox_y - body.bbox_height <= .032
                and (body.confidence or 0) >= .8
                and 1 < len(label.text.strip()) <= 24
                and not CLOCK.fullmatch(normalized(label.text)))

    small_labels = [label for label, body in zip(rows, rows[1:]) if label_geometry(label, body)]

    def reliable_label(label, body, canonical):
        if label.confidence is None or label.confidence >= .65:
            return True
        if label.confidence < .30 or label.text.strip() != canonical or not label_geometry(label, body):
            return False
        return any(other.text.strip() != label.text.strip()
                   and abs(other.bbox_x - label.bbox_x) <= .018
                   and abs(other.bbox_height - label.bbox_height) <= .003
                   and abs(other.bbox_y - label.bbox_y) > .06 for other in small_labels)

    # Segment rows into blocks separated by time anchors, right-side outgoing bubbles,
    # system notices, or new sender labels.
    messages: list[GroupFriendMessage] = []
    current_anchor: str | None = None
    active_friend: str | None = None
    active_sender_label: str = ""
    active_sender_x: float = 0.0
    active_rows: list[OCRObservation] = []
    last_y: float | None = None

    def flush() -> None:
        nonlocal active_friend, active_sender_label, active_rows, last_y
        if active_friend and active_rows:
            body = _join_bubble_rows(active_rows).strip()
            if body and not _SYSTEM_NOTICE_RE.match(body):
                messages.append(
                    GroupFriendMessage(
                        person_name=active_friend,
                        sender_label=active_sender_label,
                        body=body,
                        group_name=group_name,
                        time_anchor_raw=current_anchor,
                        observations=tuple(active_rows),
                    )
                )
        active_friend = None
        active_sender_label = ""
        active_rows = []
        last_y = None

    for idx_r, r in enumerate(rows):
        text = r.text.strip()
        rel_x = (r.bbox_x - pane_left) / pane_w
        rel_right = (r.bbox_x + r.bbox_width - pane_left) / pane_w
        rel_center = (r.bbox_x + r.bbox_width / 2.0 - pane_left) / pane_w

        # Centered clock / date separator
        if CLOCK.fullmatch(normalized(text)) and 0.39 <= rel_center <= 0.61 and r.bbox_width < .24:
            flush()
            current_anchor = text
            continue

        # System notice centered in chat
        if _SYSTEM_NOTICE_RE.match(text):
            flush()
            continue

        # Right-aligned outgoing bubble (user's own message in group) -> ends previous friend block.
        if rel_x > 0.42 and rel_right > 0.65:
            flush()
            continue

        # Check if this row is a known friend's sender label above their bubble.
        matched_friend = _looks_like_sender_label(r, known_friends, pane_left)
        if matched_friend:
            # A name inside a body is not a sender. Require a smaller label
            # immediately above the first body row.
            following = rows[idx_r + 1] if idx_r + 1 < len(rows) else None
            if (not following or body_rejection(following) or r.bbox_height >= following.bbox_height * .95
                    or abs(r.bbox_x-following.bbox_x) > .08
                    or not reliable_label(r, following, matched_friend)
                    or not -.005 <= r.bbox_y - following.bbox_y - following.bbox_height <= .032):
                matched_friend = None
        if matched_friend:
            # A verified label closes the previous block even in compact layouts.
            flush()
            active_friend = matched_friend
            active_sender_label = text
            active_sender_x = r.bbox_x
            last_y = r.bbox_y
            continue

        # Check if this row looks like an UNKNOWN member's sender label or a new block:
        # 1) Inside a single WeChat chat bubble, wrapped lines are tightly spaced (gap <= 0.016).
        #    Any larger vertical gap (> 0.016) starts a new message block.
        # 2) Even with tight spacing, a short, punctuation-free, smaller/label-like left line
        #    followed immediately by another left body line is treated as an unknown member label.
        if active_friend is not None:
            if body_rejection(r):
                flush()
                continue
            gap = (last_y - (r.bbox_y + r.bbox_height)) if last_y is not None else 0.0
            prev_row = active_rows[-1] if active_rows else None
            if prev_row is None:
                # First body line directly under the known friend's sender label.
                if gap > 0.032 or not (abs(r.bbox_x - active_sender_x) <= 0.08 or rel_x <= 0.35):
                    flush()
                    continue
                active_rows.append(r)
                last_y = r.bbox_y
            else:
                # Fail-closed continuation rule: only append to the active bubble when there is
                # positive geometric evidence that r is a wrapped continuation of prev_row:
                # 1) Same left column alignment;
                # 2) Same font/box height (|dh| <= 0.0012);
                # 3) Intra-bubble vertical gap (<= max(0.020, ref_h * 0.95));
                # 4) Previous line was wide enough to soft-wrap (>= 36% of pane width) OR
                #    tightly coupled (gap <= 0.010) and did not look like a finished short reply.
                ref_h = min(prev_row.bbox_height, r.bbox_height)
                same_col = abs(r.bbox_x - active_rows[0].bbox_x) <= 0.025
                same_height = abs(r.bbox_height - prev_row.bbox_height) <= 0.0012
                within_gap = 0.0 <= gap <= max(0.020, ref_h * 0.95)
                prev_wide = (prev_row.bbox_width / pane_w) >= 0.36
                if same_col and same_height and within_gap and prev_wide:
                    active_rows.append(r)
                    last_y = r.bbox_y
                else:
                    # Unknown member or new separate block -> flush and ignore until next known friend.
                    flush()
                    continue

    flush()
    return messages


def recent_group_duplicate(conn, person_id, msg, raw_text, stamp):
    """Deduplicate repeated screenshots of the same group message without dropping new short replies.

    - With an explicit time anchor (e.g. '10:30'), same person + group + anchored text within 24h is a duplicate.
    - Without a time anchor:
      * Short acknowledgments (len < 8, e.g. '收到') only dedupe within 120s so genuine new replies survive.
      * Longer messages (len >= 8) dedupe within 30 minutes to avoid repeated frame ingestion while idle.
    """
    body, time_anchor_raw = msg.body, msg.time_anchor_raw
    from datetime import datetime
    target_norm = normalized(raw_text)
    if not target_norm:
        return None
    if time_anchor_raw:
        window_seconds = 24 * 3600
    elif len((body or "").strip()) < 8:
        window_seconds = 120
    else:
        window_seconds = 30 * 60
    try:
        now_dt = datetime.fromisoformat(stamp)
    except ValueError:
        now_dt = None
    # Window resizing can change OCR spaces in the title or hide the last time separator.
    key = normalized(msg.group_name)
    rows = conn.execute(
        """select c.*,g.group_name from capture_group_sources g join captures c on c.id=g.capture_id
           where c.person_id=? and julianday(c.captured_at) between julianday(?)-1 and julianday(?)+1
           order by c.id desc""",
        (person_id, stamp, stamp),
    )
    seen = 0
    for row in rows:
        prev_raw, prev_at = row["raw_text"], row["captured_at"]
        prior = normalized(row["group_name"])
        if prior != key:
            # Legacy OCR joined a truncated pinned notice before or after
            # the title. Require a truncation marker and an exact title.
            if not (prior.endswith("...>" + key)
                    or re.fullmatch(re.escape(key) + r"\(\d+\).+\.\.\.>", prior)):
                continue
        limit = window_seconds
        if normalized(prev_raw or "") != target_norm:
            first, sep, rest = (prev_raw or "").partition("\n")
            had_anchor = bool(sep and CLOCK.fullmatch(normalized(first)))
            if had_anchor == bool(time_anchor_raw):
                continue
            if normalized(rest if had_anchor else prev_raw) != normalized(f"{msg.person_name}：{body}"):
                continue
            limit = 120 if len(body.strip()) < 8 else 1800
        if now_dt is not None and prev_at:
            try:
                prev_dt = datetime.fromisoformat(prev_at)
                if time_anchor_raw and now_dt.date() != prev_dt.date():
                    continue
                if abs((now_dt - prev_dt).total_seconds()) > limit:
                    continue
            except (ValueError, TypeError):
                continue
        seen += 1
        if seen == msg.occurrence:
            return row
    return None


def ingest_group_friend_messages(
    db: Path | str,
    messages: list[GroupFriendMessage],
    *,
    captured_at: str | None = None,
    connector: str = "group-watch",
) -> dict:
    """Persist known friends' group-chat messages under each friend with group_name metadata."""
    if not messages:
        return {"inserted": 0, "duplicates": 0, "contacts": []}

    db_path = Path(db).resolve()
    stamp = captured_at or now_iso()
    inserted = 0
    duplicates = 0
    touched: list[str] = []

    occurrences = {}
    for msg in messages:
        # Recheck callers that pass OCR observations directly into the importer.
        if any(body_rejection(row) for row in msg.observations):
            continue
        key = (msg.group_name, msg.person_name, msg.time_anchor_raw, normalized(msg.body))
        occurrences[key] = occurrences.get(key, 0) + 1
        msg = replace(msg, occurrence=occurrences[key])
        # Store as attributed transcript under the friend's person_id,
        # tagged in capture_group_sources with msg.group_name so every view knows its origin.
        raw_line = f"{msg.person_name}：{msg.body}"
        if msg.time_anchor_raw:
            raw_text = f"{msg.time_anchor_raw}\n{raw_line}"
        else:
            raw_text = raw_line
        res = ingest_capture(
            db_path,
            raw_text=raw_text,
            contact_hint=msg.person_name,
            source="manual",
            captured_at=stamp,
            interaction_at=None,
            perception_connector=connector,
            capture_backend="group-friend-ocr",
            group_message=msg,
        )
        if res.inserted:
            inserted += 1
            if msg.person_name not in touched:
                touched.append(msg.person_name)
        else:
            duplicates += 1

    return {"inserted": inserted, "duplicates": duplicates, "contacts": touched}
