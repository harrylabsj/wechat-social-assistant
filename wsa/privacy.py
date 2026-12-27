"""Local privacy controls for WSA evidence and exports.

The default workflow keeps raw evidence local, makes exported JSON redacted,
and requires explicit confirmation before retention cleanup.  Encryption is
delegated to the host's OpenSSL binary; the passphrase is read from stdin or
an environment variable and is never placed in process arguments.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any

from .settings import capture_storage_roots, ensure_output_directory, secure_file
from .store import connect, init_db, now_iso, owned_capture_images
from .timefmt import parse_datetime


DEFAULT_RETENTION_DAYS = 90
DEFAULT_PASSPHRASE_ENV = "WSA_BACKUP_PASSPHRASE"
PASSPHRASE_ENV_PREFIX = "WSA_"
PBKDF2_ITERATIONS = 600_000

_REDACTION_PATTERNS = (
    (re.compile(r"(验证码|校验码|动态码|短信码|一次性密码)([^\d\n]{0,12})\d{4,8}(?!\d)"), r"\1\2[CODE]"),
    (re.compile(r"(?i)\b(?:otp|verification code|passcode)\b[\s:=.-]{0,8}\d{4,8}\b"), "[CODE]"),
    (re.compile(r"(?i)(?:微信号|身份证号?|银行卡号|密码|口令|api[_ -]?key|access[_ -]?token)\s*[:：=]\s*\S+"), "[PRIVATE]"),
    (re.compile(r"(?i)\bwxid_[a-z0-9_]{5,}"), "[WECHAT]"),
    (re.compile(r"(?<!\d)\d{6}(?:19|20)\d{9}[\dXx](?!\d)"), "[ID]"),
    (re.compile(r"(?:/Users/|/home/|[A-Za-z]:\\Users\\)[^\n\t,，；]+"), "[PATH]"),
    (re.compile(r"(?<!\d)(?:\+?86[ -]?)?1[3-9]\d[ -]?\d{4}[ -]?\d{4}(?!\d)"), "[PHONE]"),
    (re.compile(r"(?<!\d)0\d{2,3}[ -]\d{7,8}(?!\d)"), "[PHONE]"),
    (re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE), "[EMAIL]"),
    (re.compile(r"\b(?:https?://|www\.)[^\s<>()]+", re.IGNORECASE), "[URL]"),
)

_PATH_KEYS = {"db_path", "image_path", "file_path", "archive_path", "source_path", "path"}


@dataclass(frozen=True)
class PrivacyPolicy:
    retention_days: int = DEFAULT_RETENTION_DAYS
    redact_exports: bool = True
    managed_images: bool = True
    encrypted_backups: bool = True


@dataclass(frozen=True)
class PurgeResult:
    db_path: Path
    cutoff: str
    matched_captures: int
    removed_captures: int
    removed_screenshots: int
    screenshot_paths: tuple[Path, ...]
    dry_run: bool


def redact_text(value: str) -> str:
    """Redact common direct identifiers while preserving readable context."""

    redacted = str(value)
    for pattern, replacement in _REDACTION_PATTERNS:
        redacted = pattern.sub(replacement, redacted)
    return redacted


def redact_payload(value: Any, *, key: str | None = None, hide_wechat_id: bool = False) -> Any:
    """Recursively redact text fields in a JSON-compatible export payload."""

    if hide_wechat_id and key and key.lower() == "wechat_id" and value:
        return "[WECHAT]"
    if key and key.lower() in {"token", "password", "secret", "api_key", "authorization", "access_token", "refresh_token", "otp"}:
        return "[PRIVATE]"
    if isinstance(value, dict):
        return {name: redact_payload(item, key=name, hide_wechat_id=hide_wechat_id) for name, item in value.items()}
    if isinstance(value, list):
        return [redact_payload(item, key=key, hide_wechat_id=hide_wechat_id) for item in value]
    if isinstance(value, tuple):
        return [redact_payload(item, key=key, hide_wechat_id=hide_wechat_id) for item in value]
    # Generated references must round-trip verbatim, even when a digest contains a
    # phone-like run of digits. Do not exempt arbitrary text or user identifiers.
    if isinstance(value, str):
        if key == "snapshot" and re.fullmatch(r"[0-9a-f]{64}", value):
            return value
        if key == "ref" and re.fullmatch(r"(?:p_[0-9a-f]{16}|fc_[0-9a-f]{24})", value):
            return value
        if key == "person_ref" and re.fullmatch(r"p_[0-9a-f]{16}", value):
            return value
        if key in {"suggestion_id", "candidate_ref", "hint_ref", "evidence_version", "version", "batch"} and re.fullmatch(r"[0-9a-f]{24}", value):
            return value
        if key in {"primary_message", "evidence_id", "evidence_ref", "evidence_refs"} and re.fullmatch(r"m_[0-9a-f]{24}", value):
            return value
        if key in {"id","opportunity","target","opportunities"} and re.fullmatch(r"opp_[0-9a-f]{18}",value):
            return value
        if key == "preview_ref" and re.fullmatch(r"pv1\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]{43}", value):
            return value
    if isinstance(value, str) and key in {"raw_text", "fields_json", "aliases_json"} and value.lstrip().startswith(("{", "[")):
        try:
            return json.dumps(redact_payload(json.loads(value), hide_wechat_id=hide_wechat_id), ensure_ascii=False)
        except ValueError:
            return redact_text(value)
    if isinstance(value, str) and key and (key in _PATH_KEYS or key.endswith(("_path", "_dir"))):
        return redact_text(Path(value).name) or "[PATH]"
    if isinstance(value, str):
        return redact_text(value)
    return value


def purge_expired_captures(
    db_path: Path | str,
    *,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    as_of: str | None = None,
    dry_run: bool = True,
) -> PurgeResult:
    """Delete expired capture evidence and WSA-owned screenshots.

    User-imported images are never removed.  Foreign-key cascades clean the
    corresponding perception runs, OCR reviews, message candidates,
    participant mentions, and relation-event candidates with the capture.
    """

    if not dry_run and as_of is not None:
        raise ValueError("as_of is only allowed for a dry-run preview")
    try:
        days = int(retention_days)
    except (TypeError, ValueError) as exc:
        raise ValueError("retention_days must be an integer") from exc
    if days < 1:
        raise ValueError("retention_days must be >= 1")
    db = Path(db_path).expanduser().resolve(strict=False)
    init_db(db)
    cutoff = _cutoff_iso(days, as_of)
    with connect(db) as conn:
        rows = conn.execute(
            """
            select id, image_path, image_managed
            from captures
            where julianday(captured_at) < julianday(?)
            order by id
            """,
            (cutoff,),
        ).fetchall()
        capture_ids = [int(row["id"]) for row in rows]
        screenshots = owned_capture_images(conn, capture_ids, managed_roots=capture_storage_roots(db))
        if not dry_run and capture_ids:
            placeholders = ", ".join("?" for _ in capture_ids)
            conn.execute(f"delete from captures where id in ({placeholders})", capture_ids)
            conn.commit()
    if not dry_run:
        for path in screenshots:
            path.unlink(missing_ok=True)
    return PurgeResult(
        db_path=db,
        cutoff=cutoff,
        matched_captures=len(capture_ids),
        removed_captures=0 if dry_run else len(capture_ids),
        removed_screenshots=0 if dry_run else len(screenshots),
        screenshot_paths=tuple(screenshots),
        dry_run=dry_run,
    )


def encrypted_backup_database(
    db_path: Path | str,
    encrypted_path: Path | str,
    *,
    passphrase: str | None = None,
    passphrase_env: str = DEFAULT_PASSPHRASE_ENV,
    overwrite: bool = False,
) -> Path:
    """Create an SQLite backup and encrypt it with OpenSSL AES-256-CBC.

    The plaintext SQLite snapshot exists only in a temporary file and is
    removed before returning.  ``passphrase`` is intended for tests; normal
    callers should use ``passphrase_env`` so secrets do not appear in shell
    history or process listings.
    """

    source = Path(db_path).expanduser().resolve(strict=False)
    target = Path(encrypted_path).expanduser().resolve(strict=False)
    if target.exists() and not overwrite:
        raise FileExistsError(f"encrypted backup already exists: {target}")
    if not str(passphrase_env).startswith(PASSPHRASE_ENV_PREFIX):
        # An MCP client picking the variable could otherwise name one whose
        # value it already knows (LANG, USER), producing a backup that only
        # looks encrypted.
        raise ValueError(f"passphrase_env must start with {PASSPHRASE_ENV_PREFIX}")
    secret = passphrase if passphrase is not None else os.environ.get(passphrase_env)
    if not secret:
        raise ValueError(f"set {passphrase_env} or passphrase explicitly before encrypting a backup")
    openssl = shutil.which("openssl")
    if not openssl:
        raise RuntimeError("openssl is required for encrypted backups")
    ensure_output_directory(target.parent)
    fd, temporary_plaintext = tempfile.mkstemp(prefix="wsa-backup-", suffix=".db")
    os.close(fd)
    plain = Path(temporary_plaintext)
    temporary_output = target.with_name(f".{target.name}.tmp")
    try:
        from .store import backup_database

        # Pre-create the ciphertext side file owner-only: openssl writes into
        # the existing file instead of creating one under the process umask,
        # so an interrupted run never leaves a group/world-readable backup.
        os.close(os.open(temporary_output, os.O_CREAT | os.O_TRUNC, 0o600))
        backup_database(source, plain, overwrite=True)
        result = subprocess.run(
            [
                openssl,
                "enc",
                "-aes-256-cbc",
                "-pbkdf2",
                # OpenSSL's default is 10000 rounds, far below what a
                # passphrase-derived key needs today.
                "-iter",
                str(PBKDF2_ITERATIONS),
                "-salt",
                "-pass",
                "stdin",
                "-in",
                str(plain),
                "-out",
                str(temporary_output),
            ],
            input=f"{secret}\n",
            text=True,
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or "openssl encryption failed")
        if target.exists() and overwrite:
            target.unlink()
        temporary_output.replace(target)
    finally:
        plain.unlink(missing_ok=True)
        temporary_output.unlink(missing_ok=True)
    return secure_file(target)


def _cutoff_iso(retention_days: int, as_of: str | None) -> str:
    if as_of:
        try:
            # Shared parser: a naive timestamp means local time here exactly as
            # it does for feedback and suggestions, so a cutoff is never off by
            # the local UTC offset.
            reference = parse_datetime(str(as_of))
        except ValueError as exc:
            raise ValueError("as_of must be an ISO timestamp") from exc
    else:
        reference = datetime.now(timezone.utc)
    return (reference.astimezone(timezone.utc) - timedelta(days=retention_days)).isoformat(timespec="seconds")


