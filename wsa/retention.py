"""Retention of newly captured PNGs only. Never purge conversation data here."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone, timedelta
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
import sys

from . import file_identity

from .settings import capture_storage_roots

DEFAULT_DAYS = 7
MAX_DAYS = 3650
NAME = re.compile(r"wechat-\d{8}-\d{6}-\d{6}\.png")


def install(conn):
    conn.execute("""create table if not exists screenshot_receipts(
        capture_id integer primary key references captures(id) on delete cascade,
        db_device integer not null, db_inode integer not null,
        path text not null, device integer not null, inode integer not null,
        modified_ns integer not null, bytes integer not null)""")
    conn.execute("""create table if not exists screenshot_sweep(
        id integer primary key check(id=1), checked_at text not null,
        days integer not null, removed integer not null, freed integer not null, failed integer not null)""")


def _same_owner(metadata) -> bool:
    getuid = getattr(os, "getuid", None)
    return getuid is None or metadata.st_uid == getuid()


def _identity(path):
    if not path.is_absolute() or not NAME.fullmatch(path.name) or path.resolve() != path:
        return None
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1 or not _same_owner(metadata):
        return None
    return metadata.st_dev, metadata.st_ino, metadata.st_mtime_ns, metadata.st_size


def _keys_table(conn):
    conn.execute("""create table if not exists screenshot_identities(
        capture_id integer primary key references screenshot_receipts(capture_id) on delete cascade,
        db_key text not null, image_key text not null)""")


def _keys(conn, capture_id, database, image):
    db_key = file_identity.stable_id(database)
    image_key = file_identity.stable_id(image)
    if db_key and image_key:
        _keys_table(conn)
        conn.execute("insert or replace into screenshot_identities values(?,?,?)",
                     (capture_id,db_key,image_key))


def enroll_existing(db):
    """Backfill verified legacy receipts before the next change of mount ID."""
    from . import frame_archive
    db = Path(db).resolve()
    count = frame_archive.enroll_existing(db)
    if not db.is_file():
        return count
    with closing(sqlite3.connect(db.as_uri()+"?mode=rw",uri=True,timeout=3)) as c, c:
        c.execute("pragma trusted_schema=off")
        c.execute("pragma foreign_keys=on")
        c.execute("begin immediate")
        if not c.execute("select 1 from sqlite_master where name='screenshot_receipts'").fetchone():
            return count
        if not c.execute("select 1 from screenshot_receipts limit 1").fetchone():
            return count
        _keys_table(c)
        meta = db.stat()
        rows = c.execute("""select r.capture_id,r.path,r.device,r.inode,r.modified_ns,r.bytes
            from screenshot_receipts r join captures x on x.id=r.capture_id and x.image_path=r.path
            where x.image_managed=1 and r.db_device=? and r.db_inode=?
            and not exists (select 1 from screenshot_identities i where i.capture_id=r.capture_id)""",
            (meta.st_dev,meta.st_ino))
        for cid, filename, *expected in rows:
            try:
                if _identity(Path(filename)) == tuple(expected):
                    _keys(c,cid,db,Path(filename))
            except (OSError, RuntimeError):
                continue
        return count+c.total_changes


def register(conn, capture_id, image, managed):
    if not image or not managed:
        return
    try:
        info = _identity(Path(image))
        db_path = Path(conn.execute("pragma database_list").fetchone()[2])
        database = db_path.stat()
    except (OSError, RuntimeError):
        return
    if info:
        conn.execute("insert or replace into screenshot_receipts values(?,?,?,?,?,?,?,?)",
                     (capture_id, database.st_dev, database.st_ino, str(image), *info))
        _keys(conn,capture_id,db_path,Path(image))


def sweep(db, days=DEFAULT_DAYS, *, apply=False, scheduled=False, now=None, captures_dir=None):
    """Check ownership again under the writer lock. A failed unlink keeps its reference."""
    from .store import owned_capture_images
    if type(days) is not int or not 0 <= days <= MAX_DAYS:
        raise ValueError("原图保留天数应为 0 到 3650，0 表示关闭自动清理。")
    db = Path(db).resolve()
    current = now or datetime.now(timezone.utc)
    result = dict(days=days, eligible=0, bytes=0, removed=0, freed=0, failed=0, skipped=0, last=None)
    from . import frame_archive
    frame_archive.sweep(db, days, current, apply, result)
    if not db.is_file():
        return result
    writable = apply and bool(days)
    uri = db.as_uri() + ("?mode=rw" if writable else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=3)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("pragma trusted_schema=off")
        conn.execute("pragma foreign_keys=on")
        conn.execute("begin immediate" if writable else "begin")
        if not conn.execute("select 1 from sqlite_master where type='table' and name='screenshot_sweep'").fetchone():
            return result
        previous = conn.execute("select * from screenshot_sweep where id=1").fetchone()
        if previous:
            result["last"] = dict(previous)
        if not days:
            return result
        if scheduled and previous and previous["days"] == days:
            elapsed = current - datetime.fromisoformat(previous["checked_at"])
            if timedelta(0) <= elapsed < timedelta(days=1):
                return result
        cutoff = (current - timedelta(days=days)).isoformat()
        database = db.stat()
        has_keys = conn.execute("select 1 from sqlite_master where type='table' and name='screenshot_identities'").fetchone()
        keys = "i.db_key,i.image_key" if has_keys else "null,null"
        join = "left join screenshot_identities i on i.capture_id=r.capture_id" if has_keys else ""
        rows = conn.execute(f"""select c.id, c.image_path, r.device, r.inode, r.modified_ns, r.bytes,
                    r.db_device,r.db_inode,{keys}
            from captures c left join screenshot_receipts r on c.id=r.capture_id and c.image_path=r.path
            {join}
            where c.image_managed=1 and c.image_path is not null
              and julianday(c.captured_at)<julianday(?)""", (cutoff,)).fetchall()
        groups = {}
        for row in rows:
            path = Path(row[1])
            try:
                valid = (row[2] is not None and
                         file_identity.matches(db, (database.st_dev,database.st_ino), tuple(row[6:8]), row[8]) and
                         file_identity.matches(path, _identity(path), tuple(row[2:6]), row[9]))
            except (OSError, RuntimeError):
                valid = False
            if valid:
                groups.setdefault(path, []).append(row)
            else:
                result["skipped"] += 1
        ids = [r[0] for group in groups.values() for r in group]
        owned = set(owned_capture_images(conn, ids, managed_roots=capture_storage_roots(db, captures_dir)))
        for path, refs in groups.items():
            if path not in owned:
                result["skipped"] += len(refs)
                continue
            result["eligible"] += 1
            result["bytes"] += refs[0]["bytes"]
            if not writable:
                continue
            try:
                current_db = db.stat()
                if (not file_identity.matches(db,(current_db.st_dev,current_db.st_ino),tuple(refs[0][6:8]),refs[0][8])
                        or not file_identity.matches(path,_identity(path),tuple(refs[0][2:6]),refs[0][9])):
                    result["skipped"] += len(refs)
                    continue
                path.unlink()
            except (OSError, RuntimeError):
                result["failed"] += 1
                continue
            for row in refs:
                conn.execute("update captures set image_path=null,image_managed=0 where id=?", (row[0],))
                conn.execute("delete from screenshot_receipts where capture_id=?", (row[0],))
            result["removed"] += 1
            result["freed"] += refs[0]["bytes"]
        if writable:
            conn.execute("insert or replace into screenshot_sweep values(1,?,?,?,?,?)",
                         (current.isoformat(), days, result["removed"], result["freed"], result["failed"]))
    return result


class DailyCleanup:
    def __init__(self, db, log, captures_dir=None):
        self.db = db
        self.log = log
        self.captures_dir = captures_dir
        self.next_check = 0
        self.enrolled = False

    def tick(self):
        if time.monotonic() < self.next_check:
            return
        from .watch_service import _policy, _control_lock
        self.next_check = time.monotonic() + 3600
        try:
            with _control_lock(Path(self.db).resolve()):
                days = _policy(self.db)["retention_days"]
                if not days:
                    return
                if sys.platform == "darwin" and not self.enrolled:
                    enroll_existing(self.db)
                    self.enrolled = True
                result = sweep(self.db, days, scheduled=True, apply=True, captures_dir=self.captures_dir)
            if result["removed"] or result["failed"]:
                self.log("retention", f"removed={result['removed']} failed={result['failed']}")
        except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
            self.log("retention", type(exc).__name__)
