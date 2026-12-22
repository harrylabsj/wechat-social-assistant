"""v2.2 additive schema (version 9) and capability checks.

Domain data and policy live only in WSA. DDL runs exclusively through store
migrations on an explicit writer path; read-only views never create tables.
"""
from __future__ import annotations

import sqlite3

SCHEMA_VERSION = 9
CAPABILITIES = (
    "crm22.messages",
    "crm22.time_quality",
    "crm22.task_meta",
    "crm22.suggestions",
    "crm22.preview",
    "crm22.receipts",
)

TABLES = (
    ("crm22_messages", """
        create table if not exists crm22_messages(
            message_id text primary key not null,
            owner_id integer not null references people(id) on delete cascade,
            kind text not null check(kind in ('text','voice','image','file','sticker','quote','system','unknown')),
            direction text not null check(direction in ('incoming','outgoing','unknown')),
            confidence real check(confidence between 0 and 1),
            anchor_raw text,
            time_anchor text,
            time_basis text not null,
            message_at text,
            created_at text not null
        )
    """),
    ("crm22_sources", """
        create table if not exists crm22_sources(
            capture_id integer not null references captures(id) on delete cascade,
            ordinal integer not null check(ordinal >= 0),
            extractor text not null,
            message_id text not null references crm22_messages(message_id) on delete cascade,
            primary key(capture_id, ordinal, extractor)
        )
    """),
    ("crm22_suggestions", """
        create table if not exists crm22_suggestions(
            suggestion_id text primary key not null,
            owner_id integer not null references people(id) on delete cascade,
            field text not null check(field in ('category','tag','topic')),
            proposed_value text not null,
            evidence_version text not null,
            state text not null check(state in ('pending','accepted','rejected','invalid')),
            revision integer not null default 0,
            updated_at text not null,
            unique(owner_id, field, proposed_value, evidence_version)
        )
    """),
    ("crm22_evidence", """
        create table if not exists crm22_evidence(
            suggestion_id text not null references crm22_suggestions(suggestion_id) on delete cascade,
            message_id text not null references crm22_messages(message_id) on delete cascade,
            primary key(suggestion_id, message_id)
        )
    """),
    ("crm22_task_meta", """
        create table if not exists crm22_task_meta(
            task_id integer primary key references commitments(id) on delete cascade,
            primary_message text references crm22_messages(message_id) on delete set null,
            joint integer not null default 0 check(joint in (0, 1)),
            historical_review integer not null default 0 check(historical_review in (0, 1)),
            followup_actor text not null default 'unknown' check(followup_actor in ('me','other','unknown')),
            due_basis text not null default 'unknown'
        )
    """),
    ("crm22_receipts", """
        create table if not exists crm22_receipts(
            session_scope text not null,
            request_id text not null,
            payload_digest text not null,
            result_ref text not null,
            recorded_at text not null,
            primary key(session_scope, request_id)
        )
    """),
)

INDEXES = (
    "create index if not exists crm22_msg_source on crm22_sources(message_id)",
    "create index if not exists crm22_msg_owner on crm22_messages(owner_id)",
    "create index if not exists crm22_sugg_owner on crm22_suggestions(owner_id, state)",
    "create index if not exists crm22_ev_msg on crm22_evidence(message_id)",
)


def install(conn: sqlite3.Connection) -> None:
    for _, ddl in TABLES:
        conn.execute(ddl)
    for ddl in INDEXES:
        conn.execute(ddl)


def schema_supported(conn: sqlite3.Connection, minimum: int = 9) -> bool:
    try:
        row = conn.execute("select coalesce(max(version), 0) from schema_migrations").fetchone()
    except sqlite3.Error:
        return False
    value = int(row[0] if not isinstance(row, sqlite3.Row) else row[0])
    return value >= minimum


def capabilities(conn: sqlite3.Connection) -> list[str]:
    if not schema_supported(conn, SCHEMA_VERSION):
        return []
    names = {r[0] for r in conn.execute("select name from sqlite_master where type='table' and name like 'crm22_%'")}
    if all(name in names for name, _ in TABLES):
        return list(CAPABILITIES)
    return []


def has_tables(conn: sqlite3.Connection) -> bool:
    row = conn.execute("select 1 from sqlite_master where type='table' and name='crm22_messages'").fetchone()
    return bool(row)


def index_messages(conn: sqlite3.Connection, capture_id: int, items: list[dict], extractor: str = "v2.2.0") -> list[str]:
    """Upsert structured metadata (never plaintext bodies) for one capture."""
    if not has_tables(conn) or not items:
        return []
    from .store import now_iso
    stamp = now_iso()
    ids = []
    for ordinal, item in enumerate(items):
        mid = item["message_id"]
        ids.append(mid)
        conn.execute(
            """insert or ignore into crm22_messages
               (message_id,owner_id,kind,direction,confidence,anchor_raw,time_anchor,time_basis,message_at,created_at)
               values(?,?,?,?,?,?,?,?,?,?)""",
            (mid, int(item["owner_id"]), item["kind"], item["direction"], item.get("confidence"),
             item.get("anchor_raw"), item.get("time_anchor"), item.get("time_basis", "unknown"),
             item.get("message_at"), stamp),
        )
        conn.execute("insert or ignore into crm22_sources values(?,?,?,?)",
                     (int(capture_id), int(ordinal), extractor, mid))
    return ids


def prune_orphans(conn: sqlite3.Connection) -> None:
    """Drop unreferenced metadata and invalidate suggestions lacking live evidence."""
    if not has_tables(conn):
        return
    conn.execute("""delete from crm22_messages where not exists(
        select 1 from crm22_sources s where s.message_id=crm22_messages.message_id)""")
    conn.execute("""update crm22_suggestions set state='invalid',revision=revision+1,updated_at=?
        where state='pending' and (
            not exists(select 1 from crm22_evidence e where e.suggestion_id=crm22_suggestions.suggestion_id)
            or exists(
                select 1 from crm22_evidence e
                where e.suggestion_id=crm22_suggestions.suggestion_id
                and not exists(
                    select 1 from crm22_sources s join captures c on c.id=s.capture_id
                    where s.message_id=e.message_id
                )
            )
        )""", (_now(),))
    conn.execute("""delete from crm22_evidence where suggestion_id in (
        select suggestion_id from crm22_suggestions where state='invalid')""")


def _now() -> str:
    from .store import now_iso
    return now_iso()
