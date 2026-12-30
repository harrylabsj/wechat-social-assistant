from __future__ import annotations

from contextlib import closing, nullcontext
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import re
from typing import Sequence

from . import messages, retention
from .layout import PENDING, split_window, uncertain_window
from .parser import ParsedCapture, Signal, extract_signals, parse_capture
from .observations import OCRObservation, normalize_observations
from .settings import (
    capture_storage_roots,
    ensure_output_directory,
    resolve_captures_dir,
    secure_directory,
    secure_file,
)


class EmptyCaptureError(ValueError):
    pass


class DatabaseMigrationError(RuntimeError):
    """Raised when a database is newer than the running WSA schema."""

_AUTO_INTERACTION = object()
SCHEMA_VERSION = 9


PROFILE_SCHEMA = """
create table if not exists contact_profile_events (
    id integer primary key autoincrement,
    person_name text not null references contact_enrichments(person_name) on delete cascade,
    changed_at text not null,
    before_json text not null,
    after_json text not null
);
create index if not exists profile_events_by_name on contact_profile_events(person_name,id);
"""

SCHEMA = """
create table if not exists capture_bubble_layouts (
    capture_id integer primary key references captures(id) on delete cascade,
    boxes text not null
);
create table if not exists schema_migrations (
    version integer primary key,
    applied_at text not null
);

create table if not exists people (
    id integer primary key autoincrement,
    name text not null unique,
    wechat_id text,
    aliases_json text not null default '[]',
    notes text not null default '',
    created_at text not null,
    updated_at text not null,
    last_interaction_at text
);

create table if not exists captures (
    id integer primary key autoincrement,
    person_id integer not null references people(id) on delete cascade,
    captured_at text not null,
    source text not null,
    raw_text text not null,
    clean_text text not null,
    corrected_text text,
    text_hash text not null,
    image_path text,
    image_managed integer not null default 0,
    capture_frames integer not null default 1,
    capture_stability real not null default 1.0,
    created_at text not null,
    unique(person_id, text_hash)
);

-- Optional projections. Original capture ownership survives a reversible link.
create table if not exists contact_links (
    member_id integer primary key references people(id) on delete cascade,
    primary_id integer not null references people(id) on delete cascade,
    check (member_id != primary_id)
);
-- A NULL clock explicitly records a passive capture. Missing rows predate 1.5.2.
create table if not exists capture_interactions (
    capture_id integer primary key references captures(id) on delete cascade,
    interaction_at text
);
create table if not exists message_times (
    capture_id integer primary key references captures(id) on delete cascade,
    message_at text not null
);
create index if not exists idx_captures_person_recent on captures(person_id, id);

-- A perception run records how the raw evidence was acquired.  It is kept
-- separate from the derived relationship tables so a later model/parser can
-- be rerun without pretending that the inferred facts were observed facts.
create table if not exists perception_runs (
    id integer primary key autoincrement,
    capture_id integer not null unique references captures(id) on delete cascade,
    connector text not null default 'unknown',
    backend text not null default 'unknown',
    status text not null default 'completed' check(status in ('pending', 'completed', 'fallback', 'failed')),
    frame_count integer not null default 1,
    stability real not null default 1.0,
    started_at text,
    completed_at text,
    error text,
    created_at text not null
);

create table if not exists capture_signals (
    id integer primary key autoincrement,
    capture_id integer not null references captures(id) on delete cascade,
    kind text not null,
    phrase text not null,
    unique(capture_id, kind)
);

create table if not exists ocr_observations (
    id integer primary key autoincrement,
    capture_id integer not null references captures(id) on delete cascade,
    sequence integer not null,
    text text not null,
    confidence real,
    bbox_x real,
    bbox_y real,
    bbox_width real,
    bbox_height real,
    source text not null default 'text',
    speaker_candidate text,
    speaker_confidence real,
    role text,
    subrole text,
    node_path text,
    parent_path text,
    depth integer,
    created_at text not null,
    unique(capture_id, sequence)
);

create table if not exists ocr_reviews (
    id integer primary key autoincrement,
    observation_id integer not null unique references ocr_observations(id) on delete cascade,
    status text not null check(status in ('accepted', 'rejected', 'corrected')),
    corrected_text text,
    corrected_speaker text,
    note text not null default '',
    reviewed_at text not null,
    created_at text not null,
    updated_at text not null
);

create table if not exists ocr_review_events (
    id integer primary key autoincrement,
    observation_id integer not null references ocr_observations(id) on delete cascade,
    action text not null check(action in ('accept', 'reject', 'correct')),
    corrected_text text,
    corrected_speaker text,
    note text not null default '',
    created_at text not null
);

create table if not exists message_candidates (
    id integer primary key autoincrement,
    capture_id integer not null references captures(id) on delete cascade,
    observation_id integer not null unique references ocr_observations(id) on delete cascade,
    message_text text not null,
    speaker_candidate text,
    speaker_confidence real,
    status text not null default 'candidate' check(status in ('candidate', 'confirmed', 'rejected')),
    evidence_excerpt text not null default '',
    created_at text not null,
    updated_at text not null
);

create table if not exists participant_mentions (
    id integer primary key autoincrement,
    capture_id integer not null references captures(id) on delete cascade,
    observation_id integer references ocr_observations(id) on delete cascade,
    participant_name text not null,
    confidence real not null default 0.0,
    status text not null default 'candidate' check(status in ('candidate', 'confirmed', 'rejected')),
    evidence_excerpt text not null default '',
    created_at text not null,
    updated_at text not null,
    unique(capture_id, observation_id, participant_name)
);

create table if not exists relation_events (
    id integer primary key autoincrement,
    capture_id integer not null references captures(id) on delete cascade,
    person_id integer references people(id) on delete cascade,
    event_type text not null,
    confidence real not null default 0.0,
    status text not null default 'candidate' check(status in ('candidate', 'confirmed', 'rejected')),
    evidence_excerpt text not null default '',
    occurred_at text,
    created_at text not null,
    updated_at text not null,
    unique(capture_id, event_type, evidence_excerpt)
);

create table if not exists contact_feedback (
    id integer primary key autoincrement,
    person_name text not null,
    action text not null,
    note text not null default '',
    until_at text,
    created_at text not null
);

create table if not exists relationship_candidates (
    id integer primary key autoincrement,
    name text not null,
    source_chat text not null,
    status text not null default 'pending',
    confidence integer not null,
    reasons_json text not null default '[]',
    evidence_captured_at text,
    evidence_excerpt text not null default '',
    icebreaker_draft text not null default '',
    created_at text not null,
    updated_at text not null,
    confirmed_at text,
    dismissed_at text,
    note text not null default '',
    unique(name, source_chat)
);

create table if not exists contact_enrichments (
    id integer primary key autoincrement,
    person_name text not null unique,
    source text not null default 'obsidian',
    fields_json text not null default '{}',
    raw_text text not null default '',
    file_path text,
    imported_at text not null,
    updated_at text not null
);

create table if not exists outreach_drafts (
    id integer primary key autoincrement,
    person_name text not null,
    campaign text not null default '',
    topic text not null default '',
    draft_text text not null,
    send_mode text not null default 'manual',
    status text not null default 'draft',
    note text not null default '',
    created_at text not null,
    updated_at text not null
);

create table if not exists relationship_sources (
    id integer primary key autoincrement,
    person_name text not null,
    source_type text not null,
    title text not null default '',
    occurred_at text,
    summary text not null default '',
    fields_json text not null default '{}',
    raw_text text not null default '',
    file_path text,
    text_hash text not null,
    imported_at text not null,
    created_at text not null,
    updated_at text not null
);

-- Optional daily-brief feedback. No copies of messages, names or drafts.
create table if not exists brief_feedback(
    id integer primary key autoincrement,
    owner_id integer not null references people(id) on delete cascade,
    item_key text not null, action text not null, resume_on text, created_at text not null,
    task_id integer references commitments(id) on delete cascade,
    memory_id integer references contact_memories(id) on delete cascade,
    capture_id integer references captures(id) on delete cascade,
    check((task_id is not null)+(memory_id is not null)+(capture_id is not null)=1)
);

-- Scoped to one database. Agents exchange suggestions, never execution rights.
create table if not exists relationship_jobs (
    id integer primary key autoincrement,
    owner_id integer not null references people(id) on delete cascade,
    requester text not null, assignee text not null, request_id text not null,
    context_key text not null, goal text not null, state text not null,
    task_id integer references commitments(id) on delete cascade,
    memory_id integer references contact_memories(id) on delete cascade,
    draft text, outreach_id integer references outreach_drafts(id) on delete set null,
    revision integer not null default 0, updated_at text not null,
    unique(requester,request_id), check(requester!=assignee),
    check((task_id is not null)+(memory_id is not null)=1)
);
create index if not exists relationship_assigned on relationship_jobs(assignee,state);
create unique index if not exists relationship_active on relationship_jobs(owner_id,context_key)
    where state in ('assigned','claimed','submitted');
create trigger if not exists remove_linked_unapproved_draft after delete on relationship_jobs
    when old.outreach_id is not null begin
    delete from outreach_drafts where id=old.outreach_id and status='draft' and campaign='协作草稿';
end;
create table if not exists relationship_events (
    id integer primary key autoincrement,
    job_id integer not null references relationship_jobs(id) on delete cascade,
    revision integer not null, agent text not null, action text not null, at text not null,
    unique(job_id,revision)
);

create index if not exists idx_people_last_interaction
on people(last_interaction_at);

create index if not exists idx_captures_person_time
on captures(person_id, captured_at);

create index if not exists idx_ocr_observations_capture_sequence
on ocr_observations(capture_id, sequence);

create index if not exists idx_ocr_observations_speaker
on ocr_observations(speaker_candidate, speaker_confidence);

create index if not exists idx_ocr_reviews_status
on ocr_reviews(status, reviewed_at);

create index if not exists idx_ocr_review_events_observation
on ocr_review_events(observation_id, created_at);

create index if not exists idx_contact_feedback_person_time
on contact_feedback(person_name, created_at);

create index if not exists idx_relationship_candidates_status_confidence
on relationship_candidates(status, confidence);

create index if not exists idx_contact_enrichments_person
on contact_enrichments(person_name);

create index if not exists idx_relationship_sources_person_time
on relationship_sources(person_name, occurred_at);

create index if not exists idx_outreach_drafts_status
on outreach_drafts(status, updated_at);

create index if not exists idx_outreach_drafts_person
on outreach_drafts(person_name);

create index if not exists idx_relationship_sources_type_time
on relationship_sources(source_type, occurred_at);

create index if not exists idx_perception_runs_status
on perception_runs(status, completed_at);

create index if not exists idx_message_candidates_status
on message_candidates(status, updated_at);

create index if not exists idx_participant_mentions_name_status
on participant_mentions(participant_name, status, updated_at);

create index if not exists idx_relation_events_person_time
on relation_events(person_id, occurred_at);

create index if not exists idx_relation_events_status
on relation_events(status, occurred_at);

create unique index if not exists idx_relationship_sources_unique
on relationship_sources(person_name, source_type, title, ifnull(occurred_at, ''), text_hash);
"""


@dataclass(frozen=True)
class IngestResult:
    capture_id: int
    person_id: int
    contact_name: str
    inserted: bool
    text_hash: str
    signal_kinds: tuple[str, ...]
    image_attached: bool = False
    pending: bool = False


@dataclass(frozen=True)
class ResetResult:
    db_path: Path
    captures_dir: Path
    removed_people: int
    removed_captures: int
    removed_signals: int
    removed_feedback: int
    removed_candidates: int
    removed_enrichments: int
    removed_drafts: int
    removed_sources: int
    removed_screenshots: int
    dry_run: bool = False
    screenshot_paths: tuple[Path, ...] = ()


@dataclass(frozen=True)
class RefreshSignalsResult:
    capture_count: int
    signal_count: int


@dataclass(frozen=True)
class RefreshDerivedPeopleResult:
    capture_count: int


class ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback) -> bool:
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def default_db_path(root: Path | None = None) -> Path:
    configured = os.environ.get("WSA_DB")
    if configured:
        return Path(configured).expanduser().resolve(strict=False)
    base = root or Path.cwd()
    return base / "data" / "social.db"


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def backup_database(
    db_path: Path | str,
    backup_path: Path | str,
    *,
    overwrite: bool = False,
) -> Path:
    """Create a consistent SQLite backup without copying a live WAL file."""

    source = Path(db_path).expanduser().resolve(strict=False)
    target = Path(backup_path).expanduser().resolve(strict=False)
    if not source.exists():
        raise FileNotFoundError(f"database does not exist: {source}")
    if source == target:
        raise ValueError("backup path must differ from the source database")
    if target.exists() and not overwrite:
        raise FileExistsError(f"backup already exists: {target}")
    ensure_output_directory(target.parent)
    with closing(sqlite3.connect(source, timeout=5.0)) as source_conn:
        with closing(sqlite3.connect(target, timeout=5.0)) as target_conn, target_conn:
            source_conn.backup(target_conn)
            tables = {r[0] for r in target_conn.execute("select name from sqlite_master where type='table'")}
            if any(r[1] == "image_managed" for r in target_conn.execute("pragma table_info(captures)")):
                target_conn.execute("update captures set image_managed=0 where image_managed!=0")
            for table in ("screenshot_identities", "screenshot_receipts", "screenshot_sweep"):
                if table in tables:
                    target_conn.execute(f"delete from {table}")
    return secure_file(target)


def schema_version(db_path: Path | str) -> int:
    """Return applied schema version without migrating an existing database."""

    path = Path(db_path).expanduser()
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as reader:
            has_table = reader.execute(
                "select 1 from sqlite_master where type='table' and name='schema_migrations'"
            ).fetchone()
            if has_table:
                row = reader.execute("select coalesce(max(version), 0) from schema_migrations").fetchone()
                return int(row[0] if row else 0)
    init_db(path)
    with connect(path) as conn:
        row = conn.execute("select coalesce(max(version), 0) from schema_migrations").fetchone()
    return int(row[0] if row else 0)


def connect(db_path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(Path(db_path).expanduser(), timeout=5.0, factory=ClosingConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("pragma foreign_keys = on")
    conn.execute("pragma busy_timeout = 5000")
    try:
        conn.execute("pragma journal_mode = wal")
        conn.execute("pragma synchronous = normal")
    except sqlite3.DatabaseError:
        # Read-only snapshots and some virtual filesystems do not permit
        # changing journal mode. The connection remains usable in that case.
        pass
    return conn


def ensure_people_wechat_id_column(conn: sqlite3.Connection) -> None:
    """Idempotently add people.wechat_id column and index without bumping schema_migrations."""
    cols = {r[1] for r in conn.execute("pragma table_info(people)")}
    if "wechat_id" not in cols:
        conn.execute("alter table people add column wechat_id text")
    conn.execute("create index if not exists idx_people_wechat_id on people(wechat_id)")


_BASE_OBJECTS = frozenset(re.findall(
    r"create (?:unique )?(?:table|index|trigger) if not exists (\w+)", SCHEMA + PROFILE_SCHEMA, re.I
)) | {"idx_people_wechat_id"}


def _execute_ddl(conn, script):
    """Execute schema statements without executescript's implicit commit."""
    statement = ""
    for line in script.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            conn.execute(statement)
            statement = ""
    if statement.strip():
        conn.execute(statement)


def init_db(db_path: Path | str, *, upgrade=False) -> None:
    path = Path(db_path).expanduser()
    if not upgrade and path.is_file():
        # Never implicitly migrate an older store on default init or first write.
        # Callers must explicitly pass upgrade=True after a verified backup, or
        # use upgrade-copy --into 新目录 to migrate a separate copy.
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as reader:
            if reader.execute(
                "select 1 from sqlite_master where type='table' and name='schema_migrations'"
            ).fetchone():
                ver_row = reader.execute("select max(version) from schema_migrations").fetchone()
                ver = int(ver_row[0]) if ver_row and ver_row[0] is not None else 0
                if ver == SCHEMA_VERSION:
                    # Some older builds shipped additive objects at the same version.
                    present = {row[0] for row in reader.execute("select name from sqlite_master")}
                    if _BASE_OBJECTS <= present:
                        return
                if 5 <= ver < SCHEMA_VERSION:
                    raise DatabaseMigrationError(
                        f"资料库结构版本 {ver} 需要显式升级至 {SCHEMA_VERSION}。保留原资料库：请先备份后用 upgrade=True 显式升级，"
                        "或用 upgrade-copy --into 新目录 创建升级副本。")
    secure_directory(path.parent)
    with connect(path) as conn:
        conn.execute("begin immediate")
        _execute_ddl(conn, SCHEMA + PROFILE_SCHEMA)
        _apply_schema_migrations(conn)
        ensure_people_wechat_id_column(conn)
        if upgrade:
            from . import bubble_pixels
            bubble_pixels.backfill(conn, path)
        conn.commit()
    # SQLite derives -wal/-shm permissions from the database file, so tighten
    # the main file as soon as it exists.
    for companion in (path, path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
        secure_file(companion)


def ingest_capture(
    db_path: Path | str,
    *,
    raw_text: str,
    contact_hint: str | None = None,
    source: str = "ocr",
    captured_at: str | None = None,
    image_path: str | None = None,
    image_managed: bool | None = None,
    capture_frames: int = 1,
    capture_stability: float = 1.0,
    interaction_at: str | None | object = _AUTO_INTERACTION,
    observations: list[OCRObservation] | tuple[OCRObservation, ...] | None = None,
    perception_connector: str | None = None,
    capture_backend: str | None = None,
    perception_status: str = "completed",
    message_at: str | None = None,
    distinct: bool = False,
    group_message=None,
    _transaction=None,
    layout_frame: Path | None = None,
    layout_crop: tuple[float, float] | None = None,
) -> IngestResult:
    if _transaction is None:
        init_db(db_path)
    elif not _transaction.in_transaction:
        raise ValueError("导入事务尚未开启。")
    captured_at = captured_at or now_iso()
    if interaction_at is _AUTO_INTERACTION:
        interaction_at = captured_at
    if source in ("watch", "workbuddy-watch"):
        from .direct import header
        from .layout import interface_kind
        if observations and any(o.bbox for o in observations):
            if not header(observations):
                raise EmptyCaptureError("跳过非私聊或无法确认的界面")
        elif interface_kind(raw_text):
            raise EmptyCaptureError("跳过非聊天界面")
    layout = split_window(observations or ())
    parsed = parse_capture(
        layout.transcript if layout else raw_text,
        contact_hint=contact_hint or (layout.title if layout else None),
    )
    pending = layout is None and uncertain_window(observations or ())
    if pending:
        # Never assign ambiguous multi-panel OCR, even if a title was supplied.
        parsed = ParsedCapture(PENDING, "", [], [])
        interaction_at = None
        perception_status = "pending"
        source = "pending:" + source
    if not pending and not parsed.clean_text.strip():
        raise EmptyCaptureError("empty capture text after OCR cleanup")
    from . import bubble_pixels
    boxes = None
    if layout and not layout.history and source in ("watch", "workbuddy-watch"):
        frame = layout_frame or (Path(image_path) if image_path else None)
        if frame is not None and frame.is_file() and not frame.is_symlink():
            boxes = bubble_pixels.detect_bubble_boxes(
                frame, transient=True, crop=layout_crop, pane_left=layout.pane_left
            )
    created_by_app = image_managed is True
    if image_managed is None:
        image_managed = _is_managed_capture_path(db_path, image_path)
    try:
        capture_frames = max(1, int(capture_frames))
    except (TypeError, ValueError):
        capture_frames = 1
    try:
        capture_stability = max(0.0, min(1.0, float(capture_stability)))
    except (TypeError, ValueError):
        capture_stability = 1.0
    normalized_observations = _prepare_observations(
        observations, parsed_lines=parsed.lines, source=source, chat_name=parsed.contact_name,
        body=layout.body if layout else (() if pending else None),
    )
    current_time = now_iso()
    if message_at:
        from .speech_time import precision
        if not isinstance(message_at,str):
            raise ValueError("请提供 ISO 格式的消息日期或时间。")
        parsed_at = datetime.fromisoformat(message_at)
        accuracy = precision(message_at)
        message_at = (parsed_at.date().isoformat() if accuracy == "day" else
                      parsed_at.astimezone().isoformat(timespec=accuracy+"s"))
        if interaction_at is not None:
            interaction_at = message_at
    content = raw_text if pending else parsed.clean_text
    digest = _hash_text(content)
    with (connect(db_path) if _transaction is None else nullcontext(_transaction)) as conn:
        if _transaction is None:
            conn.execute("begin immediate")
        person_id = _ensure_person(conn, parsed.contact_name, current_time)
        # Re-reading the same screen is common. A later occurrence is a new
        # event even when its text is identical. No existing hash is rewritten.
        from . import group_friends
        if group_message is not None:
            if message_at or not group_message.group_name.strip() or group_message.person_name != parsed.contact_name:
                raise ValueError("群聊来源或联系人不匹配。")
            group_friends.ensure_group_sources_table(conn)
        has_groups = conn.execute(
            "select 1 from sqlite_master where type='table' and name='capture_group_sources'"
        ).fetchone()
        private_only = (" and not exists (select 1 from capture_group_sources g where g.capture_id=c.id)"
                        if has_groups else "")
        latest = None
        existing = None
        if group_message is not None:
            existing = group_friends.recent_group_duplicate(conn, person_id, group_message, raw_text, captured_at)
        else:
            latest = conn.execute(
                """select c.*, m.message_at from captures c
                   left join message_times m on m.capture_id=c.id where c.person_id=?"""
                + private_only + " order by c.id desc limit 1", (person_id,)
            ).fetchone()
        if message_at:
            digest = _hash_text(digest + "|" + message_at)
            existing = conn.execute(
                """select c.* from captures c join message_times m on m.capture_id=c.id
                   where c.person_id=? and m.message_at=? and c.clean_text=?""" + private_only + " order by c.id desc limit 1",
                (person_id, message_at, parsed.clean_text),
            ).fetchone()
        elif latest and not latest["message_at"]:
            previous = latest["raw_text" if pending else "clean_text"]
            if _hash_text(previous) == digest:
                same_day = latest["captured_at"][:10] == captured_at[:10]
                try:
                    gap = abs((datetime.fromisoformat(captured_at) -
                               datetime.fromisoformat(latest["captured_at"])).total_seconds())
                except (ValueError, TypeError):
                    gap = float("inf")
                if same_day and gap <= 120:
                    existing = latest
                    if boxes:
                        prior = conn.execute("select boxes from capture_bubble_layouts where capture_id=?",
                                             (latest["id"],)).fetchone()
                        if prior and json.loads(prior[0]) != boxes:
                            # The same text can be a new reply from the other side.
                            existing = None
        if distinct:
            existing = None
        text_hash = existing["text_hash"] if existing else digest
        if not existing and conn.execute(
            "select 1 from captures where person_id=? and text_hash=?", (person_id, text_hash)
        ).fetchone():
            last_id = conn.execute("select max(id) from captures").fetchone()[0]
            text_hash = _hash_text(f"{digest}|{captured_at}|{last_id}")
        if existing:
            image_attached = False
            if image_path and _should_attach_duplicate_image(existing["image_path"]):
                conn.execute(
                    """
                    update captures
                    set image_path = ?,
                        captured_at = ?,
                        source = ?,
                        raw_text = ?,
                        image_managed = ?,
                        capture_frames = ?,
                        capture_stability = ?,
                        created_at = ?
                    where id = ?
                    """,
                    (
                        image_path,
                        captured_at,
                        source,
                        raw_text,
                        int(bool(image_managed)),
                        capture_frames,
                        capture_stability,
                        current_time,
                        int(existing["id"]),
                    ),
                )
                retention.register(conn, existing["id"], image_path, created_by_app)
                image_attached = True
            elif capture_frames != 1 or capture_stability != 1.0:
                conn.execute(
                    "update captures set capture_frames = ?, capture_stability = ? where id = ?",
                    (capture_frames, capture_stability, int(existing["id"])),
                )
            if image_attached or source == "manual":
                if interaction_at is not None:
                    conn.execute(
                        """insert into capture_interactions values(?,?)
                           on conflict(capture_id) do update set interaction_at=excluded.interaction_at
                           where interaction_at is null or julianday(interaction_at)<julianday(excluded.interaction_at)""",
                        (existing["id"], interaction_at),
                    )
                _touch_person_interaction(conn, person_id, interaction_at, current_time)
            # A duplicate is not a new analysis. Replaying raw signals here
            # resurrects events a reviewer has already excluded.
            reviewed = conn.execute(
                "select 1 from ocr_reviews r join ocr_observations o on o.id=r.observation_id where o.capture_id = ? limit 1", (existing["id"],)
            ).fetchone()
            if reviewed or pending or group_message is not None:
                if image_attached:
                    messages.refresh(conn, existing["id"])
                return IngestResult(
                    pending=pending,
                    capture_id=int(existing["id"]), person_id=person_id,
                    contact_name=parsed.contact_name, inserted=False,
                    text_hash=text_hash, image_attached=image_attached,
                    signal_kinds=tuple(r[0] for r in conn.execute(
                        "select kind from capture_signals where capture_id=?", (existing["id"],)
                    )),
                )
            _insert_capture_signals(conn, int(existing["id"]), parsed.signals)
            # A changed sidebar can shift the line numbers even when the
            # transcript is identical. Never append it to the original frame.
            if layout is None:
                _insert_ocr_observations(conn, int(existing["id"]), normalized_observations, current_time)
            _insert_perception_artifacts(
                conn,
                int(existing["id"]),
                person_id=person_id,
                captured_at=captured_at,
                connector=perception_connector or source,
                backend=capture_backend or ("manual" if source == "manual" else "unknown"),
                status=perception_status,
                frame_count=capture_frames,
                stability=capture_stability,
                current_time=current_time,
                error=None,
            )
            _ensure_group_speakers(conn, parsed.contact_name, parsed.lines, interaction_at, current_time)
            bubble_pixels.save_layout(conn, existing["id"], boxes)
            messages.refresh(conn, existing["id"])
            if _transaction is None:
                conn.commit()
            return IngestResult(
                capture_id=int(existing["id"]),
                person_id=person_id,
                contact_name=parsed.contact_name,
                inserted=False,
                text_hash=text_hash,
                signal_kinds=tuple(signal.kind for signal in parsed.signals),
                image_attached=image_attached,
            )

        cursor = conn.execute(
            """
            insert into captures
            (person_id, captured_at, source, raw_text, clean_text, text_hash, image_path,
             image_managed, capture_frames, capture_stability, created_at)
            values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                person_id,
                captured_at,
                source,
                raw_text,
                parsed.clean_text,
                text_hash,
                image_path,
                int(bool(image_managed)),
                capture_frames,
                capture_stability,
                current_time,
            ),
        )
        capture_id = int(cursor.lastrowid)
        if group_message is not None:
            conn.execute("insert into capture_group_sources(capture_id, group_name) values(?, ?)",
                         (capture_id, group_message.group_name))
        retention.register(conn, capture_id, image_path, created_by_app)
        conn.execute("insert into capture_interactions values(?,?)", (capture_id, interaction_at))
        if message_at and not pending:
            conn.execute("insert into message_times values(?,?)", (capture_id, message_at))
        _insert_capture_signals(conn, capture_id, parsed.signals)
        _insert_ocr_observations(conn, capture_id, normalized_observations, current_time)
        _insert_perception_artifacts(
            conn,
            capture_id,
            person_id=person_id,
            captured_at=captured_at,
            connector=perception_connector or source,
            backend=capture_backend or ("manual" if source == "manual" else "unknown"),
            status=perception_status,
            frame_count=capture_frames,
            stability=capture_stability,
            current_time=current_time,
            error=None,
        )
        _touch_person_interaction(conn, person_id, interaction_at, current_time)
        _ensure_group_speakers(conn, parsed.contact_name, parsed.lines, interaction_at, current_time)
        bubble_pixels.save_layout(conn, capture_id, boxes)
        messages.refresh(conn, capture_id, new=True)
        if _transaction is None:
            conn.commit()

    return IngestResult(
        capture_id=capture_id,
        person_id=person_id,
        contact_name=parsed.contact_name,
        inserted=True,
        pending=pending,
        text_hash=text_hash,
        signal_kinds=tuple(signal.kind for signal in parsed.signals),
    )


def reset_memory(
    db_path: Path | str,
    *,
    captures_dir: Path | str | None = None,
    dry_run: bool = False,
) -> ResetResult:
    db = Path(db_path)
    screenshots = resolve_captures_dir(db, captures_dir)
    init_db(db)

    with connect(db) as conn:
        removed_people = int(conn.execute("select count(*) from people").fetchone()[0])
        removed_captures = int(conn.execute("select count(*) from captures").fetchone()[0])
        removed_signals = int(conn.execute("select count(*) from capture_signals").fetchone()[0])
        removed_feedback = int(conn.execute("select count(*) from contact_feedback").fetchone()[0])
        removed_candidates = int(conn.execute("select count(*) from relationship_candidates").fetchone()[0])
        removed_enrichments = int(conn.execute("select count(*) from contact_enrichments").fetchone()[0])
        removed_drafts = conn.execute("select count(*) from outreach_drafts").fetchone()[0]
        removed_sources = int(conn.execute("select count(*) from relationship_sources").fetchone()[0])
        # Resolve the file list from this database's own rows *before* the
        # rows go away.  Screenshots that no capture in this database owns --
        # another database's captures, user-imported images, orphans left by
        # a failed capture -- are never touched by reset.
        capture_ids = [int(row["id"]) for row in conn.execute("select id from captures").fetchall()]
        screenshot_files = owned_capture_images(
            conn,
            capture_ids,
            managed_roots=capture_storage_roots(db, captures_dir),
        )
        if not dry_run:
            conn.execute("delete from capture_signals")
            conn.execute("delete from captures")
            conn.execute("delete from outreach_drafts")
            conn.execute("delete from people")
            conn.execute("delete from contact_feedback")
            conn.execute("delete from relationship_candidates")
            conn.execute("delete from contact_enrichments")
            conn.execute("delete from relationship_sources")
            conn.commit()

    if not dry_run:
        for path in screenshot_files:
            path.unlink(missing_ok=True)

    return ResetResult(
        db_path=db,
        captures_dir=screenshots,
        removed_people=removed_people,
        removed_captures=removed_captures,
        removed_signals=removed_signals,
        removed_feedback=removed_feedback,
        removed_candidates=removed_candidates,
        removed_enrichments=removed_enrichments,
        removed_drafts=removed_drafts,
        removed_sources=removed_sources,
        removed_screenshots=len(screenshot_files),
        dry_run=dry_run,
        screenshot_paths=tuple(screenshot_files),
    )


def refresh_capture_signals(db_path: Path | str) -> RefreshSignalsResult:
    init_db(db_path)
    with connect(db_path) as conn:
        captures = conn.execute(
            "select id, coalesce(corrected_text, clean_text) as effective_text from captures order by id"
        ).fetchall()
        conn.execute("delete from capture_signals")
        signal_count = 0
        for capture in captures:
            signals = extract_signals(capture["effective_text"])
            _insert_capture_signals(conn, int(capture["id"]), signals)
            signal_count += len(signals)
        conn.commit()

    return RefreshSignalsResult(capture_count=len(captures), signal_count=signal_count)


def list_ocr_observations(
    db_path: Path | str,
    *,
    capture_id: int | None = None,
    limit: int | None = None,
) -> list[OCRObservation]:
    """Read structured OCR observations for a capture or the whole database."""

    init_db(db_path)
    clauses: list[str] = []
    params: list[object] = []
    if capture_id is not None:
        clauses.append("capture_id = ?")
        params.append(int(capture_id))
    query = "select * from ocr_observations"
    if clauses:
        query += " where " + " and ".join(clauses)
    query += " order by capture_id, sequence"
    if limit is not None:
        query += " limit ?"
        params.append(max(1, int(limit)))
    with connect(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
    return [
        OCRObservation(
            text=row["text"],
            confidence=row["confidence"],
            bbox_x=row["bbox_x"],
            bbox_y=row["bbox_y"],
            bbox_width=row["bbox_width"],
            bbox_height=row["bbox_height"],
            source=row["source"],
            speaker_candidate=row["speaker_candidate"],
            speaker_confidence=row["speaker_confidence"],
            sequence=row["sequence"],
            role=row["role"] if "role" in row.keys() else None,
            subrole=row["subrole"] if "subrole" in row.keys() else None,
            node_path=row["node_path"] if "node_path" in row.keys() else None,
            parent_path=row["parent_path"] if "parent_path" in row.keys() else None,
            depth=row["depth"] if "depth" in row.keys() else None,
        )
        for row in rows
    ]


def refresh_derived_people(db_path: Path | str) -> RefreshDerivedPeopleResult:
    init_db(db_path)
    current_time = now_iso()
    with connect(db_path) as conn:
        captures = conn.execute(
            """
            select p.name as chat_name,
                   coalesce(c.corrected_text, c.clean_text) as effective_text,
                   case when i.capture_id is null then c.captured_at else i.interaction_at end as interaction_at
            from captures c
            join people p on p.id = c.person_id
            left join capture_interactions i on i.capture_id=c.id
            order by c.captured_at asc, c.id asc
            """
        ).fetchall()
        for capture in captures:
            lines = [line.strip() for line in capture["effective_text"].splitlines() if line.strip()]
            _ensure_group_speakers(
                conn,
                capture["chat_name"],
                lines,
                # Passive observations have no interaction time.
                capture["interaction_at"],
                current_time,
            )
        conn.commit()

    return RefreshDerivedPeopleResult(capture_count=len(captures))


def _ensure_person(
    conn: sqlite3.Connection,
    name: str,
    current_time: str,
) -> int:
    existing = conn.execute("select id from people where name = ?", (name,)).fetchone()
    if existing:
        return int(existing["id"])

    cursor = conn.execute(
        """
        insert into people
        (name, aliases_json, notes, created_at, updated_at, last_interaction_at)
        values (?, ?, '', ?, ?, ?)
        """,
        (name, json.dumps([], ensure_ascii=False), current_time, current_time, None),
    )
    return int(cursor.lastrowid)


def _touch_person_interaction(
    conn: sqlite3.Connection,
    person_id: int,
    interaction_at: str | None | object,
    current_time: str,
) -> None:
    if interaction_at is None:
        conn.execute("update people set updated_at = ? where id = ?", (current_time, person_id))
        return
    conn.execute(
        """
        update people
        set updated_at = ?,
            last_interaction_at = case
                when last_interaction_at is null or julianday(last_interaction_at) < julianday(?) then ?
                else last_interaction_at
            end
        where id = ?
        """,
        (current_time, interaction_at, interaction_at, person_id),
    )


def _should_attach_duplicate_image(existing_image_path: str | None) -> bool:
    if not existing_image_path:
        return True
    return not Path(existing_image_path).exists()


def _apply_schema_migrations(conn: sqlite3.Connection) -> None:
    """Apply idempotent, ordered migrations to both old and new databases."""

    conn.execute(
        """
        create table if not exists schema_migrations (
            version integer primary key,
            applied_at text not null
        )
        """
    )
    current_row = conn.execute("select coalesce(max(version), 0) from schema_migrations").fetchone()
    current = int(current_row[0] if current_row else 0)
    if current > SCHEMA_VERSION:
        raise DatabaseMigrationError(
            f"database schema version {current} is newer than supported {SCHEMA_VERSION}"
        )
    from . import commitments, crm22
    migrations = {
        1: _migration_v1_structured_ocr,
        2: _migration_v2_ocr_reviews,
        3: _migration_v3_perception_metadata,
        4: _migration_v4_evidence_and_derived_facts,
        5: _migration_v5_outreach_drafts,
        6: messages.install,
        7: commitments.install,
        8: _migration_v8_memory_cards,
        9: crm22.install,
    }
    for version in range(current + 1, SCHEMA_VERSION + 1):
        migrations[version](conn)
        conn.execute(
            "insert into schema_migrations(version, applied_at) values (?, ?)",
            (version, now_iso()),
        )


def _migration_v8_memory_cards(conn):
    from .memory_cards import install
    install(conn)
    retention.install(conn)


def _migration_v1_structured_ocr(conn: sqlite3.Connection) -> None:
    _ensure_column(conn, "captures", "image_path", "text")
    _ensure_column(conn, "captures", "image_managed", "integer not null default 0")
    # Both columns arrive empty together, and no import feature existed at
    # this point in the schema's history, so any path a pre-migration build
    # had recorded could only have been written by WSA itself.  Without this
    # backfill the ownership rule in owned_capture_images would refuse to
    # retire those screenshots forever (the bit stays 0 for their lifetime).
    # Later migrations must NOT repeat this blanket update: from v1 on, a 0
    # bit can mean a genuine user import and has to keep winning.
    conn.execute(
        "update captures set image_managed = 1 where image_path is not null and image_path != ''"
    )
    _execute_ddl(conn,
        """
        create table if not exists ocr_observations (
            id integer primary key autoincrement,
            capture_id integer not null references captures(id) on delete cascade,
            sequence integer not null,
            text text not null,
            confidence real,
            bbox_x real,
            bbox_y real,
            bbox_width real,
            bbox_height real,
            source text not null default 'text',
            speaker_candidate text,
            speaker_confidence real,
            role text,
            subrole text,
            node_path text,
            parent_path text,
            depth integer,
            created_at text not null,
            unique(capture_id, sequence)
        );
        create index if not exists idx_ocr_observations_capture_sequence
        on ocr_observations(capture_id, sequence);
        create index if not exists idx_ocr_observations_speaker
        on ocr_observations(speaker_candidate, speaker_confidence);
        """
    )
    _backfill_ocr_observations(conn)


def _migration_v2_ocr_reviews(conn: sqlite3.Connection) -> None:
    _ensure_column(conn, "captures", "corrected_text", "text")
    _execute_ddl(conn,
        """
        create table if not exists ocr_reviews (
            id integer primary key autoincrement,
            observation_id integer not null unique references ocr_observations(id) on delete cascade,
            status text not null check(status in ('accepted', 'rejected', 'corrected')),
            corrected_text text,
            corrected_speaker text,
            note text not null default '',
            reviewed_at text not null,
            created_at text not null,
            updated_at text not null
        );
        create table if not exists ocr_review_events (
            id integer primary key autoincrement,
            observation_id integer not null references ocr_observations(id) on delete cascade,
            action text not null check(action in ('accept', 'reject', 'correct')),
            corrected_text text,
            corrected_speaker text,
            note text not null default '',
            created_at text not null
        );
        create index if not exists idx_ocr_reviews_status
        on ocr_reviews(status, reviewed_at);
        create index if not exists idx_ocr_review_events_observation
        on ocr_review_events(observation_id, created_at);
        """
    )


def _migration_v3_perception_metadata(conn: sqlite3.Connection) -> None:
    """Persist AX hierarchy and multi-frame quality without changing text semantics."""

    _ensure_column(conn, "captures", "capture_frames", "integer not null default 1")
    _ensure_column(conn, "captures", "capture_stability", "real not null default 1.0")
    for column, definition in (
        ("role", "text"),
        ("subrole", "text"),
        ("node_path", "text"),
        ("parent_path", "text"),
        ("depth", "integer"),
    ):
        _ensure_column(conn, "ocr_observations", column, definition)
    _execute_ddl(conn,
        """
        create index if not exists idx_ocr_observations_node_path
        on ocr_observations(parent_path, node_path, sequence);
        """
    )


def _create_evidence_tables(conn: sqlite3.Connection) -> None:
    _execute_ddl(conn,
        """
        create table if not exists perception_runs (
            id integer primary key autoincrement,
            capture_id integer not null unique references captures(id) on delete cascade,
            connector text not null default 'unknown',
            backend text not null default 'unknown',
            status text not null default 'completed' check(status in ('pending', 'completed', 'fallback', 'failed')),
            frame_count integer not null default 1,
            stability real not null default 1.0,
            started_at text,
            completed_at text,
            error text,
            created_at text not null
        );
        create table if not exists message_candidates (
            id integer primary key autoincrement,
            capture_id integer not null references captures(id) on delete cascade,
            observation_id integer not null unique references ocr_observations(id) on delete cascade,
            message_text text not null,
            speaker_candidate text,
            speaker_confidence real,
            status text not null default 'candidate' check(status in ('candidate', 'confirmed', 'rejected')),
            evidence_excerpt text not null default '',
            created_at text not null,
            updated_at text not null
        );
        create table if not exists participant_mentions (
            id integer primary key autoincrement,
            capture_id integer not null references captures(id) on delete cascade,
            observation_id integer references ocr_observations(id) on delete cascade,
            participant_name text not null,
            confidence real not null default 0.0,
            status text not null default 'candidate' check(status in ('candidate', 'confirmed', 'rejected')),
            evidence_excerpt text not null default '',
            created_at text not null,
            updated_at text not null,
            unique(capture_id, observation_id, participant_name)
        );
        create table if not exists relation_events (
            id integer primary key autoincrement,
            capture_id integer not null references captures(id) on delete cascade,
            person_id integer references people(id) on delete cascade,
            event_type text not null,
            confidence real not null default 0.0,
            status text not null default 'candidate' check(status in ('candidate', 'confirmed', 'rejected')),
            evidence_excerpt text not null default '',
            occurred_at text,
            created_at text not null,
            updated_at text not null,
            unique(capture_id, event_type, evidence_excerpt)
        );
        create index if not exists idx_perception_runs_status
        on perception_runs(status, completed_at);
        create index if not exists idx_message_candidates_status
        on message_candidates(status, updated_at);
        create index if not exists idx_participant_mentions_name_status
        on participant_mentions(participant_name, status, updated_at);
        create index if not exists idx_relation_events_person_time
        on relation_events(person_id, occurred_at);
        create index if not exists idx_relation_events_status
        on relation_events(status, occurred_at);
        """
    )


def _migration_v4_evidence_and_derived_facts(conn: sqlite3.Connection) -> None:
    """Split acquisition evidence from reviewable derived relationship facts."""
    _create_evidence_tables(conn)

    # Existing captures were already ingested before the split.  Backfill
    # candidates conservatively from the persisted OCR observations/signals;
    # all backfilled rows remain ``candidate`` and require review before they
    # can be treated as confirmed relationship facts.
    rows = conn.execute(
        "select id, person_id, captured_at, source, capture_frames, capture_stability from captures order by id"
    ).fetchall()
    for row in rows:
        _insert_perception_artifacts(
            conn,
            int(row["id"]),
            person_id=int(row["person_id"]),
            captured_at=str(row["captured_at"]),
            connector=str(row["source"] or "unknown"),
            backend="legacy",
            status="completed",
            frame_count=int(row["capture_frames"] or 1),
            stability=float(row["capture_stability"] if row["capture_stability"] is not None else 1.0),
            current_time=now_iso(),
            error=None,
        )


def _migration_v5_outreach_drafts(conn: sqlite3.Connection) -> None:
    """Add host-authored outreach drafts with an auditable status lifecycle."""

    conn.execute(
        """
        create table if not exists outreach_drafts (
            id integer primary key autoincrement,
            person_name text not null,
            campaign text not null default '',
            topic text not null default '',
            draft_text text not null,
            send_mode text not null default 'manual',
            status text not null default 'draft',
            note text not null default '',
            created_at text not null,
            updated_at text not null
        )
        """
    )
    conn.execute(
        "create index if not exists idx_outreach_drafts_status on outreach_drafts(status, updated_at)"
    )
    conn.execute(
        "create index if not exists idx_outreach_drafts_person on outreach_drafts(person_name)"
    )


def _backfill_ocr_observations(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        """
        select c.id, c.clean_text, c.source, p.name as chat_name
        from captures c
        join people p on p.id = c.person_id
        where not exists (
            select 1 from ocr_observations o where o.capture_id = c.id
        )
        order by c.id
        """
    ).fetchall()
    for row in rows:
        observations = _prepare_observations(
            None,
            parsed_lines=[line for line in str(row["clean_text"]).splitlines() if line.strip()],
            source=str(row["source"] or "text"),
            chat_name=str(row["chat_name"] or ""),
        )
        _insert_ocr_observations(conn, int(row["id"]), observations, now_iso())


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    columns = {row["name"] for row in conn.execute(f"pragma table_info({table})").fetchall()}
    if column not in columns:
        conn.execute(f"alter table {table} add column {column} {definition}")


def _ensure_group_speakers(
    conn: sqlite3.Connection,
    chat_name: str,
    lines: list[str],
    interaction_at: str | None | object,
    current_time: str,
) -> None:
    from .profiles import extract_speakers

    for speaker in extract_speakers(lines, chat_name=chat_name):
        speaker_id = _ensure_person(conn, speaker, current_time)
        # A matching group nickname does not establish that this is the
        # person in a direct chat. Never refresh that contact's clock.
        if not conn.execute("select 1 from captures where person_id=? limit 1", (speaker_id,)).fetchone():
            _touch_person_interaction(conn, speaker_id, interaction_at, current_time)


def _insert_capture_signals(conn: sqlite3.Connection, capture_id: int, signals: list[Signal]) -> None:
    conn.executemany(
        "insert or ignore into capture_signals (capture_id, kind, phrase) values (?, ?, ?)",
        ((capture_id, signal.kind, signal.phrase) for signal in signals),
    )


def _prepare_observations(
    observations: list[OCRObservation] | tuple[OCRObservation, ...] | None,
    *,
    parsed_lines: list[str],
    source: str,
    chat_name: str,
    body: tuple[OCRObservation, ...] | None = None,
) -> tuple[OCRObservation, ...]:
    normalized = normalize_observations(observations, fallback_text=parsed_lines, source=source)
    if not normalized:
        return normalized
    # Keep the spatial observation as the source of truth, then add only a
    # low-confidence heuristic speaker candidate. This is deliberately not a
    # confirmed identity; profiles/candidates still apply their own guards.
    from .profiles import annotate_speaker_candidates

    if body is None:
        return annotate_speaker_candidates(normalized, chat_name=chat_name)
    # Keep all rows available for auditing, but never infer a speaker from
    # a different conversation in the sidebar.
    inside = {id(r) for r in body}
    indices = {i for i, row in enumerate(observations or ()) if id(row) in inside}
    subset = tuple(r for r in normalized if r.sequence in indices)
    marked = {r.sequence: r for r in annotate_speaker_candidates(subset, chat_name=chat_name)}
    return tuple(
        marked[r.sequence] if r.sequence in marked else
        replace(r, subrole="WSAWindowChrome", speaker_candidate=None, speaker_confidence=None)
        for r in normalized
    )


def _insert_ocr_observations(
    conn: sqlite3.Connection,
    capture_id: int,
    observations: tuple[OCRObservation, ...],
    current_time: str,
) -> None:
    conn.executemany(
        """
        insert or ignore into ocr_observations
        (capture_id, sequence, text, confidence, bbox_x, bbox_y, bbox_width,
         bbox_height, source, speaker_candidate, speaker_confidence, role,
         subrole, node_path, parent_path, depth, created_at)
        values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            (
                capture_id,
                int(observation.sequence if observation.sequence is not None else index),
                observation.text,
                observation.confidence,
                observation.bbox_x,
                observation.bbox_y,
                observation.bbox_width,
                observation.bbox_height,
                observation.source,
                observation.speaker_candidate,
                observation.speaker_confidence,
                observation.role,
                observation.subrole,
                observation.node_path,
                observation.parent_path,
                observation.depth,
                current_time,
            )
            for index, observation in enumerate(observations)
        ),
    )


def _insert_perception_artifacts(
    conn: sqlite3.Connection,
    capture_id: int,
    *,
    person_id: int,
    captured_at: str,
    connector: str,
    backend: str,
    status: str,
    frame_count: int,
    stability: float,
    current_time: str,
    error: str | None,
) -> None:
    """Persist provenance plus reviewable candidates for one capture.

    ``ocr_observations`` and ``capture_signals`` remain the immutable-ish raw
    extraction layer.  The tables written here are explicitly candidate
    state: downstream agents may confirm or reject them without rewriting the
    original OCR evidence.
    """

    allowed_statuses = {"pending", "completed", "fallback", "failed"}
    run_status = status if status in allowed_statuses else "completed"
    conn.execute(
        """
        insert into perception_runs
        (capture_id, connector, backend, status, frame_count, stability,
         started_at, completed_at, error, created_at)
        values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        on conflict(capture_id) do update set
            connector = excluded.connector,
            backend = excluded.backend,
            status = excluded.status,
            frame_count = excluded.frame_count,
            stability = excluded.stability,
            completed_at = excluded.completed_at,
            error = excluded.error
        """,
        (
            capture_id,
            connector or "unknown",
            backend or "unknown",
            run_status,
            max(1, int(frame_count)),
            max(0.0, min(1.0, float(stability))),
            captured_at,
            current_time if run_status != "pending" else None,
            error,
            current_time,
        ),
    )

    conn.execute(
        """
        insert or ignore into message_candidates
        (capture_id, observation_id, message_text, speaker_candidate,
         speaker_confidence, status, evidence_excerpt, created_at, updated_at)
        select capture_id, id, text, speaker_candidate, speaker_confidence,
               'candidate', text, ?, ?
        from ocr_observations
        where capture_id = ? and coalesce(subrole, '') != 'WSAWindowChrome'
        """,
        (current_time, current_time, capture_id),
    )
    conn.execute(
        """
        insert or ignore into participant_mentions
        (capture_id, observation_id, participant_name, confidence, status,
         evidence_excerpt, created_at, updated_at)
        select capture_id, id, speaker_candidate,
               coalesce(speaker_confidence, 0.0), 'candidate', text, ?, ?
        from ocr_observations
        where capture_id = ?
          and speaker_candidate is not null
          and trim(speaker_candidate) != ''
        """,
        (current_time, current_time, capture_id),
    )
    # Signals are derived from cleaned text but still useful as relation-event
    # candidates.  Keep them tied to the capture/person so deleting a contact
    # removes the corresponding derived facts via foreign-key cascades.
    conn.execute(
        """
        insert or ignore into relation_events
        (capture_id, person_id, event_type, confidence, status,
         evidence_excerpt, occurred_at, created_at, updated_at)
        select s.capture_id, ?, s.kind, 0.5, 'candidate', s.phrase, coalesce(m.message_at, ?), ?, ?
        from capture_signals s left join message_times m on m.capture_id=s.capture_id
        where s.capture_id = ?
        """,
        (person_id, captured_at, current_time, current_time, capture_id),
    )


def _hash_text(text: str) -> str:
    stable = "\n".join(line.strip() for line in text.splitlines() if line.strip())
    return hashlib.sha256(stable.encode("utf-8")).hexdigest()


def _is_managed_capture_path(db_path: Path | str, image_path: str | None) -> bool:
    if not image_path:
        return False
    try:
        candidate = Path(image_path).expanduser().resolve(strict=False)
        root = resolve_captures_dir(db_path).resolve(strict=False)
        candidate.relative_to(root)
    except (OSError, ValueError):
        return False
    return True


def owned_capture_images(
    conn: sqlite3.Connection,
    capture_ids: Sequence[int],
    *,
    managed_roots: tuple[Path, ...],
) -> list[Path]:
    """Return the screenshots that deleting ``capture_ids`` may remove.

    This is the single ownership rule for every delete path in WSA (reset,
    delete-contact, retention purge).  A file qualifies only when all four
    conditions hold:

    1. a capture in the affected set references it;
    2. that row carries the explicit ``image_managed`` ownership bit, so a
       user-imported image is never deleted even if it happens to sit inside
       a managed directory;
    3. the file resolves inside one of ``managed_roots``;
    4. no capture outside the affected set still references it.

    Everything else on disk stays: another database's screenshots, imported
    references, and orphans left behind by a failed capture.  Deleting by
    *directory* instead of by *reference* is how a reset against a throwaway
    database once wiped a real screenshot library.
    """

    ids = [int(value) for value in capture_ids]
    if not ids:
        return []
    rows: list[sqlite3.Row] = []
    # Chunk the id list: SQLite bounds the number of host parameters (999 on
    # old builds, 32766 since 3.32) and a multi-year reset exceeds both.
    for start in range(0, len(ids), 500):
        chunk = ids[start : start + 500]
        placeholders = ", ".join("?" for _ in chunk)
        rows.extend(
            conn.execute(
                f"""
                select distinct image_path, image_managed
                from captures
                where id in ({placeholders})
                  and image_path is not null
                  and image_path != ''
                """,
                chunk,
            ).fetchall()
        )
    candidates: list[Path] = []
    for row in rows:
        if not bool(row["image_managed"]):
            continue
        path = Path(str(row["image_path"])).expanduser().resolve(strict=False)
        if not any(is_relative_to(path, root) for root in managed_roots):
            continue
        candidates.append(path)
    if not candidates:
        return []
    # One pass over every other reference, compared as resolved paths: the
    # same file written as ``~/...`` and as an absolute path must count as a
    # second reference, or a raw-string count under-counts and the file is
    # deleted under a surviving capture.
    excluded = set(ids)
    surviving: set[Path] = set()
    for row in conn.execute(
        "select id, image_path from captures where image_path is not null and image_path != ''"
    ).fetchall():
        if int(row["id"]) in excluded:
            continue
        surviving.add(Path(str(row["image_path"])).expanduser().resolve(strict=False))
    return sorted(path for path in set(candidates) if path not in surviving and path.is_file())


def is_relative_to(path: Path, root: Path) -> bool:
    """Return whether ``path`` sits inside ``root`` after resolution."""

    try:
        path.relative_to(root.expanduser().resolve(strict=False))
    except (OSError, ValueError):
        return False
    return True


_CAPTURE_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".heic", ".tif", ".tiff"})


def orphan_capture_images(
    conn: sqlite3.Connection,
    *,
    managed_roots: tuple[Path, ...],
) -> list[Path]:
    """List name-matched files unreferenced by this database.

    This is only a preview. Shared roots may include another database's
    captures, so the caller must check ownership before deleting anything.
    """

    referenced: set[Path] = set()
    for row in conn.execute(
        "select image_path from captures where image_path is not null and image_path != ''"
    ).fetchall():
        referenced.add(Path(str(row["image_path"])).expanduser().resolve(strict=False))
    orphans: set[Path] = set()
    for root in managed_roots:
        if root.expanduser().is_symlink():
            continue
        root = root.expanduser().resolve(strict=False)
        if not root.is_dir():
            continue
        for item in root.iterdir():
            if item.is_symlink() or not item.is_file():
                continue
            if item.suffix.lower() not in _CAPTURE_IMAGE_SUFFIXES:
                continue
            if not item.name.startswith("wechat-"):
                continue
            resolved = item.resolve(strict=False)
            if resolved == item and item not in referenced:
                orphans.add(item)
    return sorted(orphans)


def upgrade_copy(source: Path, directory: Path) -> Path:
    """Upgrade a private SQLite snapshot. Never let the copy own the original images."""
    source = source.expanduser().resolve()
    directory = directory.expanduser().absolute()
    if not source.is_file():
        raise ValueError("找不到来源资料库。")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as old:
        old.execute("pragma trusted_schema=off")
        tables = {row[0] for row in old.execute("select name from sqlite_master where type='table'")}
        if not {"people", "captures", "ocr_observations", "schema_migrations"} <= tables:
            raise ValueError("需要微信助手资料库。")
        directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        dest = directory / "social.db"
        with closing(sqlite3.connect(dest)) as new:
            secure_file(dest)
            old.backup(new)
            with new:
                new.execute("update captures set image_managed=0 where image_managed!=0")
                if "screenshot_identities" in tables:
                    new.execute("delete from screenshot_identities")
                if "screenshot_receipts" in tables:
                    new.execute("delete from screenshot_receipts")
                    new.execute("delete from screenshot_sweep")
    init_db(dest, upgrade=True)
    with connect(dest) as conn:
        from . import bubble_pixels
        bubble_pixels.backfill(conn, source)
        if conn.execute("pragma quick_check").fetchone()[0] != "ok" or conn.execute("pragma foreign_key_check").fetchone():
            raise ValueError("副本完整性检查失败，请勿使用。")
    return dest
