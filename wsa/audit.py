from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile
from typing import Any

from .privacy import redact_payload
from .settings import (
    capture_storage_roots,
    ensure_output_directory,
    resolve_captures_dir,
)
from .store import connect, init_db, now_iso, owned_capture_images


AUDIT_TABLES = (
    "people",
    "contact_links",
    "message_times",
    "message_records",
    "commitments",
    "commitment_sources",
    "commitment_events",
    "contact_memories",
    "capture_interactions",
    "captures",
    "perception_runs",
    "capture_signals",
    "ocr_observations",
    "message_candidates",
    "participant_mentions",
    "relation_events",
    "ocr_reviews",
    "ocr_review_events",
    "contact_feedback",
    "brief_feedback",
    "relationship_jobs",
    "relationship_events",
    "relationship_candidates",
    "outreach_drafts",
    "contact_enrichments",
    "relationship_sources",
)


@dataclass(frozen=True)
class AuditReport:
    db_path: Path
    generated_at: str
    schema_version: int
    table_counts: dict[str, int]
    data_paths: dict[str, str]


@dataclass(frozen=True)
class ExportDataResult:
    out_path: Path
    generated_at: str
    table_counts: dict[str, int]


@dataclass(frozen=True)
class DeleteContactResult:
    person_name: str
    removed_people: int
    removed_captures: int
    removed_signals: int
    removed_observations: int
    removed_reviews: int
    removed_review_events: int
    removed_feedback: int
    removed_candidates: int
    removed_drafts: int
    removed_enrichments: int
    removed_sources: int
    removed_screenshots: int
    removed_perception_runs: int = 0
    removed_message_candidates: int = 0
    removed_participant_mentions: int = 0
    removed_relation_events: int = 0
    dry_run: bool = False


def build_audit_report(db_path: Path | str) -> AuditReport:
    init_db(db_path)
    db = Path(db_path)
    with connect(db) as conn:
        counts = _table_counts(conn)
        schema_row = conn.execute("select coalesce(max(version), 0) from schema_migrations").fetchone()
        version = int(schema_row[0] if schema_row else 0)
    return AuditReport(
        db_path=db,
        generated_at=now_iso(),
        schema_version=version,
        table_counts=counts,
        data_paths={
            "database": str(db),
            "captures": str(resolve_captures_dir(db)),
            "reports": str(db.parent.parent / "reports") if db.parent.name == "data" else str(db.parent / "reports"),
        },
    )


def render_audit_report_markdown(report: AuditReport) -> str:
    lines = [
        "# 本地数据审计",
        "",
        f"- 生成时间：{report.generated_at}",
        f"- 数据库：{report.data_paths['database']}",
        f"- 截图目录：{report.data_paths['captures']}",
        f"- 报告目录：{report.data_paths['reports']}",
        f"- Schema 版本：{report.schema_version}",
        "",
        "| 表 | 行数 |",
        "|---|---:|",
    ]
    for table in AUDIT_TABLES:
        lines.append(f"| {table} | {report.table_counts.get(table, 0)} |")
    return "\n".join(lines) + "\n"


def audit_report_to_dict(report: AuditReport) -> dict[str, Any]:
    return {
        "db_path": str(report.db_path),
        "generated_at": report.generated_at,
        "schema_version": report.schema_version,
        "table_counts": dict(report.table_counts),
        "data_paths": dict(report.data_paths),
    }


def export_local_data(
    db_path: Path | str,
    *,
    out_path: Path | str,
    redact: bool = True,
) -> ExportDataResult:
    init_db(db_path)
    out = Path(out_path)
    generated_at = now_iso()
    with connect(db_path) as conn:
        tables = {table: _table_rows(conn, table) for table in AUDIT_TABLES}
    if redact:
        tables = redact_payload(tables, hide_wechat_id=True)
    counts = {table: len(rows) for table, rows in tables.items()}
    payload = {
        "schema_version": "1.4.0",
        "generated_at": generated_at,
        "db_path": Path(db_path).name if redact else str(Path(db_path)),
        "redacted": bool(redact),
        "tables": tables,
    }
    # Write through a 0600 temp file and link: a crash mid-write must not
    # leave an unredacted export readable by the group/other bits, and the
    # user-chosen parent directory must keep its own permissions.
    ensure_output_directory(out.parent)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{out.name}.", suffix=".tmp", dir=out.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2))
        temporary = Path(temporary_name)
        os.link(temporary, out)  # atomic publication without replacing an existing file
        temporary.unlink()
    except BaseException:
        Path(temporary_name).unlink(missing_ok=True)
        raise
    return ExportDataResult(out_path=out, generated_at=generated_at, table_counts=counts)


def delete_contact_data(
    db_path: Path | str,
    person_name: str,
    *,
    dry_run: bool = False,
) -> DeleteContactResult:
    init_db(db_path)
    name = person_name.strip()
    if not name:
        raise ValueError("person_name is required")
    with connect(db_path) as conn:
        impact = _delete_contact_impact(conn, name, managed_roots=capture_storage_roots(db_path))
        if not dry_run:
            _delete_contact_rows(conn, name, impact["person_ids"], impact["capture_ids"])
            conn.commit()
    if not dry_run:
        for path in impact["screenshot_paths"]:
            path.unlink(missing_ok=True)
    return DeleteContactResult(
        person_name=name,
        removed_people=impact["people"],
        removed_captures=impact["captures"],
        removed_signals=impact["signals"],
        removed_observations=impact["observations"],
        removed_reviews=impact["reviews"],
        removed_review_events=impact["review_events"],
        removed_feedback=impact["feedback"],
        removed_candidates=impact["candidates"],
        removed_drafts=impact["drafts"],
        removed_enrichments=impact["enrichments"],
        removed_sources=impact["sources"],
        removed_screenshots=len(impact["screenshot_paths"]),
        removed_perception_runs=impact["perception_runs"],
        removed_message_candidates=impact["message_candidates"],
        removed_participant_mentions=impact["participant_mentions"],
        removed_relation_events=impact["relation_events"],
        dry_run=dry_run,
    )


def delete_result_to_dict(result: DeleteContactResult) -> dict[str, Any]:
    return {
        "person_name": result.person_name,
        "removed_people": result.removed_people,
        "removed_captures": result.removed_captures,
        "removed_signals": result.removed_signals,
        "removed_observations": result.removed_observations,
        "removed_reviews": result.removed_reviews,
        "removed_review_events": result.removed_review_events,
        "removed_feedback": result.removed_feedback,
        "removed_candidates": result.removed_candidates,
        "removed_drafts": result.removed_drafts,
        "removed_enrichments": result.removed_enrichments,
        "removed_sources": result.removed_sources,
        "removed_screenshots": result.removed_screenshots,
        "removed_perception_runs": result.removed_perception_runs,
        "removed_message_candidates": result.removed_message_candidates,
        "removed_participant_mentions": result.removed_participant_mentions,
        "removed_relation_events": result.removed_relation_events,
        "dry_run": result.dry_run,
    }


def _table_counts(conn) -> dict[str, int]:
    return {
        table: int(conn.execute(f"select count(*) from {table}").fetchone()[0])
        for table in AUDIT_TABLES
    }


def _table_rows(conn, table: str) -> list[dict[str, Any]]:
    if table == "contact_memories":
        return [dict(r) for r in conn.execute("select id,owner_id,category,content,expires_on,capture_id,archived,revision,created_at,updated_at from contact_memories order by id")]
    if table == "commitments":
        return [dict(r) for r in conn.execute("select id,owner_id,evidence,speaker,event_at,due,title,actor,status,revision,updated_at from commitments order by id")]
    order = "capture_id,slot" if table == "message_records" else "rowid"
    return [dict(row) for row in conn.execute(f"select * from {table} order by {order}").fetchall()]


def _delete_contact_impact(conn, name: str, *, managed_roots: tuple[Path, ...]) -> dict[str, Any]:
    person_ids = [int(row["id"]) for row in conn.execute("select id from people where name = ?", (name,)).fetchall()]
    capture_ids = _capture_ids(conn, person_ids)
    screenshot_paths = _unshared_capture_image_paths(conn, capture_ids, managed_roots=managed_roots)
    return {
        "person_ids": person_ids,
        "capture_ids": capture_ids,
        "screenshot_paths": screenshot_paths,
        "people": len(person_ids),
        "captures": len(capture_ids),
        "signals": _count_by_ids(conn, "capture_signals", "capture_id", capture_ids),
        "observations": _count_by_ids(conn, "ocr_observations", "capture_id", capture_ids),
        "reviews": _count_by_observation_capture_ids(conn, "ocr_reviews", capture_ids),
        "review_events": _count_by_observation_capture_ids(conn, "ocr_review_events", capture_ids),
        "feedback": _count_where(conn, "contact_feedback", "person_name = ?", (name,)),
        "candidates": _count_where(conn, "relationship_candidates", "name = ? or source_chat = ?", (name, name)),
        "drafts": _count_where(conn, "outreach_drafts", "person_name = ?", (name,)),
        "enrichments": _count_where(conn, "contact_enrichments", "person_name = ?", (name,)),
        "sources": _count_where(conn, "relationship_sources", "person_name = ?", (name,)),
        "perception_runs": _count_by_ids(conn, "perception_runs", "capture_id", capture_ids),
        "message_candidates": _count_by_ids(conn, "message_candidates", "capture_id", capture_ids),
        "participant_mentions": _count_by_ids(conn, "participant_mentions", "capture_id", capture_ids),
        "relation_events": _count_by_ids(conn, "relation_events", "capture_id", capture_ids),
    }


def _delete_contact_rows(conn, name: str, person_ids: list[int], capture_ids: list[int]) -> None:
    _delete_by_observation_capture_ids(conn, "ocr_review_events", capture_ids)
    _delete_by_observation_capture_ids(conn, "ocr_reviews", capture_ids)
    _delete_by_ids(conn, "capture_signals", "capture_id", capture_ids)
    _delete_by_ids(conn, "captures", "id", capture_ids)
    _delete_by_ids(conn, "people", "id", person_ids)
    conn.execute("delete from contact_feedback where person_name = ?", (name,))
    conn.execute("delete from relationship_candidates where name = ? or source_chat = ?", (name, name))
    conn.execute("delete from outreach_drafts where person_name = ?", (name,))
    conn.execute("delete from contact_enrichments where person_name = ?", (name,))
    conn.execute("delete from relationship_sources where person_name = ?", (name,))


def _capture_ids(conn, person_ids: list[int]) -> list[int]:
    if not person_ids:
        return []
    placeholders = ", ".join("?" for _ in person_ids)
    return [
        int(row["id"])
        for row in conn.execute(
            f"select id from captures where person_id in ({placeholders})",
            person_ids,
        ).fetchall()
    ]


def _unshared_capture_image_paths(conn, capture_ids: list[int], *, managed_roots: tuple[Path, ...]) -> list[Path]:
    return owned_capture_images(conn, capture_ids, managed_roots=managed_roots)


def _count_by_ids(conn, table: str, column: str, ids: list[int]) -> int:
    if not ids:
        return 0
    placeholders = ", ".join("?" for _ in ids)
    return int(conn.execute(f"select count(*) from {table} where {column} in ({placeholders})", ids).fetchone()[0])


def _delete_by_ids(conn, table: str, column: str, ids: list[int]) -> None:
    if not ids:
        return
    placeholders = ", ".join("?" for _ in ids)
    conn.execute(f"delete from {table} where {column} in ({placeholders})", ids)


def _count_by_observation_capture_ids(conn, table: str, capture_ids: list[int]) -> int:
    if not capture_ids:
        return 0
    placeholders = ", ".join("?" for _ in capture_ids)
    return int(
        conn.execute(
            f"""
            select count(*)
            from {table} r
            join ocr_observations o on o.id = r.observation_id
            where o.capture_id in ({placeholders})
            """,
            capture_ids,
        ).fetchone()[0]
    )


def _delete_by_observation_capture_ids(conn, table: str, capture_ids: list[int]) -> None:
    if not capture_ids:
        return
    placeholders = ", ".join("?" for _ in capture_ids)
    conn.execute(
        f"""
        delete from {table}
        where observation_id in (
            select id from ocr_observations where capture_id in ({placeholders})
        )
        """,
        capture_ids,
    )


def _count_where(conn, table: str, where: str, params: tuple[Any, ...]) -> int:
    return int(conn.execute(f"select count(*) from {table} where {where}", params).fetchone()[0])
