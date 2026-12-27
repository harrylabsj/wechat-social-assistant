from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Callable

from .store import connect, init_db, now_iso


ENRICHMENT_FIELDS: tuple[tuple[str, str], ...] = (
    ("category", "分类"),
    ("company", "公司"),
    ("role", "职位/角色"),
    ("context", "认识场景"),
    ("tags", "标签"),
    ("notes", "备注"),
    ("next_followup", "下次跟进"),
    ("priority", "重要程度"),
)
SYNC_FIELDS = ("category", "tags", "notes")
FIELD_BY_LABEL = {label: key for key, label in ENRICHMENT_FIELDS}
LABEL_BY_FIELD = dict(ENRICHMENT_FIELDS)


@dataclass(frozen=True)
class ContactEnrichment:
    id: int
    person_name: str
    fields: dict[str, str]
    source: str
    raw_text: str
    file_path: str | None
    imported_at: str
    updated_at: str


def record_contact_enrichment(
    db_path: Path | str,
    *,
    person_name: str,
    fields: dict[str, str],
    source: str = "obsidian",
    raw_text: str = "",
    file_path: str | None = None,
    imported_at: str | None = None,
) -> ContactEnrichment:
    init_db(db_path)
    name = person_name.strip()
    if not name:
        raise ValueError("person_name is required")
    normalized_fields = normalize_enrichment_fields(fields)
    if not normalized_fields:
        raise ValueError("enrichment fields are required")
    timestamp = imported_at or now_iso()
    payload = json.dumps(normalized_fields, ensure_ascii=False, sort_keys=True)
    with connect(db_path) as conn:
        conn.execute("begin immediate")
        _ensure_person(conn, name, timestamp)
        # Imports may refresh background facts, never overwrite a WorkBuddy edit.
        current = conn.execute("select fields_json,source,raw_text from contact_enrichments where person_name=?",(name,)).fetchone()
        # Track only values actually written by the importer, never a rejected edit.
        conn.execute("""create table if not exists enrichment_import_baselines(
            person_name text primary key references contact_enrichments(person_name) on delete cascade,
            fields_json text not null)""")
        previous = conn.execute("select fields_json from enrichment_import_baselines where person_name=?", (name,)).fetchone()
        baseline = json.loads(previous[0]) if previous else {}
        if current and not previous and current["source"] == "obsidian":
            from .obsidian_memory import _manual_fields
            baseline = _manual_fields(current["raw_text"])
        incoming = normalized_fields.copy()
        if current:
            existing = json.loads(current[0])
            normalized_fields = {**existing, **normalized_fields}
            # Older dashboard edits predate the field history.
            for key in SYNC_FIELDS:
                if key in existing and existing[key] != baseline.get(key):
                    normalized_fields[key] = existing[key]
                    incoming.pop(key, None)
            for event in conn.execute("select after_json from contact_profile_events where person_name=?", (name,)):
                for field in json.loads(event[0]):
                    incoming.pop(field, None)
                    if field in existing:
                        normalized_fields[field] = existing[field]
                    else:
                        normalized_fields.pop(field, None)
            payload = json.dumps(normalized_fields, ensure_ascii=False, sort_keys=True)
        conn.execute(
            """
            insert into contact_enrichments
            (person_name, source, fields_json, raw_text, file_path, imported_at, updated_at)
            values (?, ?, ?, ?, ?, ?, ?)
            on conflict(person_name) do update set
                source = excluded.source,
                fields_json = excluded.fields_json,
                raw_text = excluded.raw_text,
                file_path = excluded.file_path,
                imported_at = excluded.imported_at,
                updated_at = excluded.updated_at
            """,
            (name, source, payload, raw_text, file_path, timestamp, timestamp),
        )
        baseline.update(incoming)
        conn.execute("""insert into enrichment_import_baselines(person_name,fields_json) values (?,?)
                        on conflict(person_name) do update set fields_json=excluded.fields_json""",
                     (name, json.dumps({k:v for k,v in baseline.items() if k in SYNC_FIELDS}, ensure_ascii=False)))
        conn.commit()
    records = list_contact_enrichments(db_path, person_name=name, limit=1)
    return records[0]


def update_contact_enrichment_fields(
    db_path: Path | str,
    *,
    person_name: str,
    update: Callable[[dict[str, str]], dict[str, str]],
) -> ContactEnrichment | None:
    """Merge into a contact's fields atomically.

    The dashboard and an Obsidian import can write the same row at the same
    time.  Reading a snapshot on one connection and upserting it on another
    makes the last writer silently discard the first writer's fields, so the
    read-modify-write runs inside one ``BEGIN IMMEDIATE`` transaction here:
    the callback always sees the currently committed fields.

    The callback receives the stored non-empty fields and returns the new
    fields. Keep the row after a clear so field history can prevent a
    later import from restoring deleted values. Preserve import provenance.
    """

    init_db(db_path)
    name = person_name.strip()
    if not name:
        raise ValueError("person_name is required")
    timestamp = now_iso()
    with connect(db_path) as conn:
        conn.execute("begin immediate")
        row = conn.execute(
            "select fields_json from contact_enrichments where person_name = ?", (name,)
        ).fetchone()
        existing: dict[str, str] = {}
        if row is not None:
            try:
                payload = json.loads(row["fields_json"] or "{}")
            except (TypeError, ValueError):
                payload = {}
            if isinstance(payload, dict):
                existing = {str(key): str(value) for key, value in payload.items() if value}
        merged = update(dict(existing))
        changed = {k for k in existing.keys() | merged.keys() if existing.get(k) != merged.get(k)}
        if not merged and not existing:
            return None
        _ensure_person(conn, name, timestamp)
        conn.execute(
            """
            insert into contact_enrichments
            (person_name, source, fields_json, raw_text, file_path, imported_at, updated_at)
            values (?, 'dashboard', ?, '', null, ?, ?)
            on conflict(person_name) do update set
                fields_json = excluded.fields_json,
                updated_at = excluded.updated_at
            """,
            (name, json.dumps(merged, ensure_ascii=False, sort_keys=True), timestamp, timestamp),
        )
        if changed:
            snapshots = [json.dumps({k: fields.get(k) for k in sorted(changed)}, ensure_ascii=False)
                         for fields in (existing, merged)]
            conn.execute("""insert into contact_profile_events(person_name, changed_at, before_json, after_json)
                            values(?,?,?,?)""", (name, timestamp, *snapshots))
        conn.commit()
    if not merged:
        return None
    records = list_contact_enrichments(db_path, person_name=name, limit=1)
    return records[0] if records else None


def list_contact_enrichments(
    db_path: Path | str,
    *,
    person_name: str | None = None,
    limit: int = 1000,
) -> list[ContactEnrichment]:
    init_db(db_path)
    params: list[Any] = []
    where = ""
    if person_name:
        where = "where person_name = ?"
        params.append(person_name.strip())
    params.append(limit)
    with connect(db_path) as conn:
        rows = conn.execute(
            f"""
            select id, person_name, source, fields_json, raw_text, file_path, imported_at, updated_at
            from contact_enrichments
            {where}
            order by updated_at desc, person_name asc
            limit ?
            """,
            params,
        ).fetchall()
    return [_enrichment_from_row(row) for row in rows]


def enrichment_by_person(db_path: Path | str) -> dict[str, ContactEnrichment]:
    return {record.person_name: record for record in list_contact_enrichments(db_path, limit=10000)}


def normalize_enrichment_fields(fields: dict[str, str]) -> dict[str, str]:
    normalized: dict[str, str] = {}
    for key, _label in ENRICHMENT_FIELDS:
        value = str(fields.get(key) or "").strip()
        if value:
            normalized[key] = value
    return normalized


def enrichment_summary(enrichment: ContactEnrichment) -> str:
    parts = [
        enrichment.fields.get("company", ""),
        enrichment.fields.get("role", ""),
        enrichment.fields.get("context", ""),
    ]
    summary = " / ".join(part for part in parts if part)
    return summary or enrichment.fields.get("notes") or enrichment.fields.get("next_followup") or "有手工补充"


def enrichment_to_dict(enrichment: ContactEnrichment) -> dict[str, Any]:
    return {
        "id": enrichment.id,
        "person_name": enrichment.person_name,
        "fields": dict(enrichment.fields),
        "source": enrichment.source,
        "raw_text": enrichment.raw_text,
        "file_path": enrichment.file_path,
        "imported_at": enrichment.imported_at,
        "updated_at": enrichment.updated_at,
    }


def _ensure_person(conn, name: str, timestamp: str) -> None:
    conn.execute(
        """
        insert into people
        (name, aliases_json, notes, created_at, updated_at, last_interaction_at)
        values (?, '[]', '', ?, ?, null)
        on conflict(name) do update set updated_at = excluded.updated_at
        """,
        (name, timestamp, timestamp),
    )


def _enrichment_from_row(row) -> ContactEnrichment:
    return ContactEnrichment(
        id=int(row["id"]),
        person_name=row["person_name"],
        fields=json.loads(row["fields_json"] or "{}"),
        source=row["source"],
        raw_text=row["raw_text"],
        file_path=row["file_path"],
        imported_at=row["imported_at"],
        updated_at=row["updated_at"],
    )
