"""Per-database receipts for scheduled frames, independent of transcript ingestion."""
from contextlib import closing
from datetime import timedelta
import hashlib
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile

from .settings import secure_directory
from . import file_identity

NAME = re.compile(r"frame-\d{8}-\d{6}-\d{6}-[a-f0-9]{8}\.png")


def receipts(db):
    key = hashlib.sha256(os.fsencode(Path(db).resolve())).hexdigest()[:24]
    return Path(db).resolve().parent / f".watch-{key}-frames.sqlite3"


def identity(path):
    if not NAME.fullmatch(path.name) or path.resolve() != path:
        return None
    meta = path.lstat()
    getuid = getattr(os, "getuid", None)
    if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or (getuid is not None and meta.st_uid != getuid()):
        return None
    return meta.st_dev, meta.st_ino, meta.st_mtime_ns, meta.st_size


def _open(db, write):
    ledger = receipts(db)
    if ledger.is_symlink():
        raise ValueError("截图登记文件不能为符号链接")
    if write:
        fd = os.open(ledger, os.O_CREAT | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
        os.close(fd)
    conn = sqlite3.connect(ledger.as_uri() + ("?mode=rw" if write else "?mode=ro"), uri=True, timeout=2)
    conn.execute("pragma trusted_schema=off")
    if write:
        conn.execute("pragma foreign_keys=on")
        conn.execute("""create table if not exists frames(
            name text primary key, saved real not null, device integer, inode integer,
            modified integer, bytes integer)""")
        conn.execute("create index if not exists expiry on frames(saved)")
        conn.execute("""create table if not exists frame_identities(
            name text primary key references frames(name) on delete cascade,
            stable_id text not null)""")
    return conn


def enroll_existing(db):
    """Pin legacy receipts on the original device, without reading image contents."""
    if not receipts(db).is_file():
        return 0
    folder = db.parent / "captures"
    if folder.is_symlink():
        return 0
    with closing(_open(db, True)) as c, c:
        c.execute("begin immediate")
        rows = c.execute("""select name,device,inode,modified,bytes from frames
            where not exists(select 1 from frame_identities i where i.name=frames.name)""")
        for name, *expected in rows:
            if not NAME.fullmatch(name):
                continue
            path = folder / name
            try:
                if identity(path) == tuple(expected):
                    key = file_identity.stable_id(path)
                    if key and identity(path) == tuple(expected):
                        c.execute("insert into frame_identities values(?,?)", (name,key))
            except (OSError, RuntimeError):
                continue
        return c.total_changes


def save(db, source, at):
    """Publish a complete owner-only file. OCR never writes to the published path."""
    folder = Path(db).resolve().parent / "captures"
    if folder.is_symlink():
        raise ValueError("截图目录不可为符号链接")
    secure_directory(folder)
    name = at.strftime("frame-%Y%m%d-%H%M%S-%f-") + os.urandom(4).hex() + ".png"
    target = folder / name
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
        pending = Path(tmp.name)
        try:
            with source.open("rb") as f:
                shutil.copyfileobj(f, tmp)
            tmp.flush()
            meta = os.fstat(tmp.fileno())
            with closing(_open(db, True)) as c, c:
                c.execute("insert into frames values(?,?,?,?,?,?)",
                          (name, at.timestamp(), meta.st_dev, meta.st_ino, meta.st_mtime_ns, meta.st_size))
                key = file_identity.stable_id(pending)
                if key:
                    c.execute("insert into frame_identities values(?,?)", (name,key))
            os.link(pending, target)
        finally:
            pending.unlink(missing_ok=True)
    return target


def sweep(db, days, now, apply, result):
    if not days or not receipts(db).is_file():
        return
    folder = Path(db).resolve().parent / "captures"
    if folder.is_symlink():
        raise ValueError("截图目录不可为符号链接")
    cutoff = now.timestamp() - timedelta(days=days).total_seconds()
    with closing(_open(db, apply)) as c, c:
        c.execute("begin immediate" if apply else "begin")
        has_keys = c.execute("select 1 from sqlite_master where type='table' and name='frame_identities'").fetchone()
        key = "(select stable_id from frame_identities i where i.name=frames.name)" if has_keys else "null"
        rows = c.execute(f"select name,device,inode,modified,bytes,{key} from frames where saved < ?", (cutoff,))
        for name, *receipt, stable in rows.fetchall():
            if not NAME.fullmatch(name):
                result["skipped"] += 1
                continue
            path = folder / name
            try:
                if not file_identity.matches(path, identity(path), tuple(receipt), stable):
                    result["skipped"] += 1
                    continue
                result["eligible"] += 1
                result["bytes"] += receipt[-1]
                if not apply:
                    continue
                if not file_identity.matches(path, identity(path), tuple(receipt), stable):
                    result["skipped"] += 1
                    continue
                path.unlink()
                result["removed"] += 1
                result["freed"] += receipt[-1]
            except FileNotFoundError:
                if not apply:
                    continue
            except (OSError, RuntimeError):
                result["failed"] += 1
                continue
            c.execute("delete from frames where name=?", (name,))
