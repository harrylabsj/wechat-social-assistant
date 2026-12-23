import _env_guard  # noqa: F401

from contextlib import closing
from datetime import date, datetime
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from wsa import crm, crm22, crm_review, direct, proactive, store, workbuddy
from wsa.contact_directory import read_directory
from wsa.store import connect, ingest_capture

REF = "2026-12-22T10:00:00+08:00"
BASELINE_SHA = "6c49309d2964463773ce2c12a3e9e5241d6d3809"
ROOT = Path(__file__).resolve().parents[1]


def table_counts(conn):
    return {r[0]: conn.execute(f"select count(*) from {r[0]}").fetchone()[0]
            for r in conn.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%' order by name")}


def extract_baseline(dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    archive = subprocess.run(["git", "archive", BASELINE_SHA], cwd=ROOT, check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tf:
        tf.extractall(dest, filter="data")
    return dest


def run_baseline(src: Path, code: str, *args) -> str:
    runner = f"import sys; sys.path.insert(0, {str(src)!r})\n" + code
    r = subprocess.run([sys.executable, "-S", "-I", "-B", "-c", runner, *[str(a) for a in args]],
                       cwd=src, env={"PATH": "/usr/bin:/bin", "HOME": str(src)}, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise AssertionError(r.stderr)
    return r.stdout.strip()


class ExtraAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.db = self.root / "social.db"

    def call(self, op, *args, **kwargs):
        return workbuddy.call(self.db, op, args[0] if args else kwargs)

    def test_a06_same_name_owner_conflict_stops_preview_and_writes(self):
        ingest_capture(self.db, raw_text="张三：我是物业专员，负责您这边场地维护。", contact_hint="张三",
                       source="manual", message_at=REF)
        ingest_capture(self.db, raw_text="王五：也来聊过维护事宜。", contact_hint="王五",
                       source="manual", message_at=REF)
        with connect(self.db) as conn:
            ids = {r[1]: r[0] for r in conn.execute("select id,name from people")}
            conn.execute("insert into contact_links(member_id,primary_id) values(?,?)",
                         (ids["王五"], ids["张三"]))
        card = read_directory(self.db, name="张三")["contact"]
        self.assertTrue(card["identity_warning"])
        items = self.call("list_crm_suggestions")
        self.assertTrue(all(s["conflicts"] for s in items["items"] if s["name"] == "张三"))
        with self.assertRaises(crm_review.ReviewError) as ctx:
            self.call("preview_crm_changes", items=[dict(item_id="a", person_ref=profile_ref("张三"), changes={"category": "生活服务"})])
        self.assertEqual(ctx.exception.code, "INVALID")

    def test_a07_positive_undo_appends_history_and_preserves_unrelated_later_edits(self):
        ingest_capture(self.db, raw_text="张三：合作相关日常沟通", contact_hint="张三", source="manual", message_at=REF)
        self.call("update_contact_profiles", changes=[dict(name="张三", version=self.call("get_contact_profile", name="张三")["version"], category="朋友")],
                  confirmed=True, confirmation_text=crm.CONFIRM)
        self.call("update_contact_profiles", changes=[dict(name="张三", version=self.call("get_contact_profile", name="张三")["version"], category="生活服务")],
                  confirmed=True, confirmation_text=crm.CONFIRM)
        # Specify event 2 explicitly via undo_event_id after a later company-only change.
        prof_before_company = self.call("get_contact_profile", name="张三")
        with connect(self.db) as conn:
            ev2_id = conn.execute("select max(id) from contact_profile_events").fetchone()[0]
        self.call("update_contact_profiles", changes=[dict(name="张三", version=prof_before_company["version"], company="后来公司")],
                  confirmed=True, confirmation_text=crm.CONFIRM)
        pr = self.call("preview_crm_changes", items=[dict(item_id="u2", person_ref=profile_ref("张三"), undo_event_id=ev2_id)])
        self.call("apply_crm_changes", preview_ref=pr["preview_ref"], selected=["u2"], request_id="req_undo_ok",
                  confirmed=True, confirmation_text=crm_review.APPLY_CONFIRM)
        final = self.call("get_contact_profile", name="张三", history=True)
        self.assertEqual(final["fields"]["category"], "朋友")
        self.assertEqual(final["fields"]["company"], "后来公司")
        self.assertGreaterEqual(len(final["history"]), 3, "undo must append history, never delete old events")

    def test_a08_lifecycle_suggestions_never_auto_write_status(self):
        ingest_capture(self.db, raw_text="张三：请发清单", contact_hint="张三", source="manual", captured_at=REF, message_at=REF)
        t, = self.call("query_crm", view="tasks")["items"]
        self.call("update_commitment", task_id=t["task_id"], revision=t["revision"], action="confirm", actor="other",
                  confirmed=True, confirmation_text="update local commitment")
        ingest_capture(self.db, raw_text="张三：清单已收", contact_hint="张三", source="manual",
                       captured_at="2026-12-22T11:00:00+08:00", message_at="2026-12-22T11:00:00+08:00", distinct=True)
        self.call("scan_crm_tasks", confirmed=True, confirmation_text="extract private tasks")
        self.call("scan_crm_tasks", confirmed=True, confirmation_text="extract private tasks")
        items = self.call("query_crm", view="tasks")["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["status"], "open", "completion message must not auto-close task")
        self.assertEqual(items[0]["lifecycle_hint"]["action"], "suggest_complete")

    def test_a09_reclassified_source_disappears_from_directory_tasks_suggestions_and_brief(self):
        ingest_capture(self.db, raw_text="张三：我是物业专员，负责您这边场地维护。我明天提交报告。",
                       contact_hint="张三", source="manual", captured_at=REF, message_at=REF)
        self.call("scan_crm_tasks", confirmed=True, confirmation_text="extract private tasks")
        t0 = self.call("query_crm", view="tasks")["items"][0]
        self.call("update_commitment", task_id=t0["task_id"], revision=t0["revision"], action="confirm", actor="other", due=date.today().isoformat(),
                  confirmed=True, confirmation_text="update local commitment")
        token = direct.ACTIVE.set(True)
        try:
            brief_before = json.dumps(proactive.daily(self.db), ensure_ascii=False)
        finally:
            direct.ACTIVE.reset(token)
        self.assertIn("张三", brief_before)
        with connect(self.db) as conn:
            conn.execute("update people set name='新群（9）' where name='张三'")
        self.assertIsNone(read_directory(self.db, name="张三")["contact"])
        self.assertEqual(self.call("list_crm_suggestions")["total"], 0)
        with self.assertRaises(ValueError):
            self.call("list_crm_suggestions", name="张三")
        self.assertEqual(self.call("query_crm", view="tasks")["total"], 0)
        token = direct.ACTIVE.set(True)
        try:
            brief_after = json.dumps(proactive.daily(self.db), ensure_ascii=False)
        finally:
            direct.ACTIVE.reset(token)
        brief_after_obj = json.loads(brief_after)
        brief_before_obj = json.loads(brief_before)
        self.assertGreater(brief_before_obj["counts"]["due_today"], 0)
        self.assertEqual(brief_after_obj["counts"]["due_today"], 0)
        self.assertEqual(brief_after_obj["items"], [])

        self.call("scan_crm_tasks", confirmed=True, confirmation_text="extract private tasks")
        with connect(self.db) as conn:
            self.assertEqual(conn.execute("select count(*) from crm22_sources").fetchone()[0], 0)
            self.assertEqual(conn.execute("pragma foreign_key_check").fetchall(), [])

    def test_a13_reminder_is_generic_and_schedule_owned_by_workbuddy(self):
        ingest_capture(self.db, raw_text="张三：麻烦你明天提交合同", contact_hint="张三", source="manual", message_at=REF)
        r = self.call("get_reminder")
        self.assertEqual(set(r), {"message"})
        self.assertNotIn("张三", r["message"])
        self.assertNotIn("合同", r["message"])
        with self.assertRaises(ValueError):
            self.call("watch_config", brief_at="09:00", confirmed=True, confirmation_text="watch config")
        self.assertFalse(self.db.with_name("nonexistent").exists())


class MigrationInterruptionAndRollbackTests(unittest.TestCase):
    def test_a14_interruption_rollback_backup_old_reader_and_incremental_replay(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        baseline_src = extract_baseline(root / "baseline-6c49309")
        v8_db = Path(run_baseline(baseline_src, """
import json, sys
from pathlib import Path
from wsa.store import init_db, ingest_capture
from wsa import workbuddy
db = Path(sys.argv[1])
init_db(db)
ingest_capture(db, raw_text='张三：合作项目的报价有变动', contact_hint='张三', source='manual', message_at='2026-12-20T10:00:00+08:00')
p = workbuddy.call(db, 'get_contact_profile', {'name': '张三'})
workbuddy.call(db, 'update_contact_profiles', dict(changes=[dict(name='张三', version=p['version'], category='商务关系')], confirmed=True, confirmation_text='update contact profiles'))
print(str(db))
""", root / "v8.db").splitlines()[-1])
        with sqlite3.connect(v8_db) as c:
            self.assertEqual(c.execute("select max(version) from schema_migrations").fetchone()[0], 8)

        # Consistent SQLite backup (API, not file copy of running DB).
        backup = root / "pre-upgrade-backup.db"
        with closing(sqlite3.connect(v8_db.as_uri() + "?mode=ro", uri=True)) as src_c, closing(sqlite3.connect(backup)) as dst_c:
            src_c.backup(dst_c)
            self.assertEqual(dst_c.execute("pragma integrity_check").fetchone()[0], "ok")
            self.assertEqual(dst_c.execute("pragma foreign_key_check").fetchall(), [])
            counts_before = table_counts(dst_c)

        # Simulated interruption mid-migration-9 rolls back cleanly on v8 DB.
        interrupted = root / "interrupted.db"
        with closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as s, closing(sqlite3.connect(interrupted)) as d:
            s.backup(d)
        def broken_install(conn):
            conn.execute("create table crm22_partial_test(id integer)")
            raise RuntimeError("simulated crash during migration")
        with patch.object(crm22, "install", side_effect=broken_install):
            with self.assertRaises(RuntimeError):
                store.init_db(interrupted, upgrade=True)
        with sqlite3.connect(interrupted) as c:
            self.assertEqual(c.execute("select max(version) from schema_migrations").fetchone()[0], 8)
            names = {r[0] for r in c.execute("select name from sqlite_master where type='table'")}
            self.assertNotIn("crm22_partial_test", names)
            self.assertEqual(c.execute("pragma integrity_check").fetchone()[0], "ok")

        # Real migration twice: idempotent counts and intact old values.
        store.init_db(v8_db, upgrade=True)
        with sqlite3.connect(v8_db) as c:
            counts_once = table_counts(c)
        store.init_db(v8_db, upgrade=True)
        with sqlite3.connect(v8_db) as c:
            self.assertEqual(table_counts(c), counts_once)
            self.assertEqual(c.execute("select max(version) from schema_migrations").fetchone()[0], 9)

        # Old program: read-only works, write refuses newer schema without corrupting.
        read_out = run_baseline(baseline_src, """
import sys
from wsa.contact_directory import read_directory
d = read_directory(sys.argv[1], name='张三')
print('READ_OK' if d['contact']['category'] == '商务关系' else 'READ_BAD')
try:
    from wsa.store import ingest_capture
    ingest_capture(sys.argv[1], raw_text='新写入', contact_hint='张三', source='manual')
    print('WRITE_ACCEPTED')
except Exception as exc:
    print('WRITE_BLOCKED:' + type(exc).__name__)
""", v8_db)
        self.assertIn("READ_OK", read_out)
        self.assertIn("WRITE_BLOCKED:DatabaseMigrationError", read_out)

        # Rollback rehearsal: backup post-cutover writes, restore old v8 program & DB,
        # then replay delta audit events instead of overwriting blindly.
        current_migrated = root / "current-v22.db"
        with closing(sqlite3.connect(v8_db.as_uri() + "?mode=ro", uri=True)) as s, closing(sqlite3.connect(current_migrated)) as d:
            s.backup(d)
        workbuddy.call(current_migrated, "update_contact_profiles",
                       dict(changes=[dict(name="张三", version=workbuddy.call(current_migrated, "get_contact_profile", {"name": "张三"})["version"], category="合作关系")],
                            confirmed=True, confirmation_text=crm.CONFIRM))
        # Delta after pre-upgrade backup: events beyond those in the backup DB.
        with sqlite3.connect(backup) as bc:
            old_event_ids = {r[0] for r in bc.execute("select id from contact_profile_events")}
        with sqlite3.connect(current_migrated) as c:
            new_events = c.execute("select id,before_json,after_json from contact_profile_events order by id").fetchall()
            delta_events = [r for r in new_events if r[0] not in old_event_ids]

        restore_dir = root / "restore-v8"
        restored_db = run_baseline(baseline_src, """
import sys
from pathlib import Path
from wsa.store import upgrade_copy
out = upgrade_copy(Path(sys.argv[1]), Path(sys.argv[2]))
print(str(out))
""", backup, restore_dir).splitlines()[-1]
        self.assertTrue(Path(restored_db).is_file())
        for _, before_j, after_j in delta_events:
            after = json.loads(after_j)
            patch_fields = {k: (after[k] or "") for k in after}
            run_baseline(baseline_src, """
import sys, json
from pathlib import Path
from wsa import workbuddy
db = Path(sys.argv[1])
name, patch = sys.argv[2], json.loads(sys.argv[3])
p = workbuddy.call(db, 'get_contact_profile', {'name': name})
changes = [dict(name=name, version=p['version'], **patch)]
workbuddy.call(db, 'update_contact_profiles', dict(changes=changes, confirmed=True, confirmation_text='update contact profiles'))
print('REPLAY_OK')
""", restored_db, "张三", json.dumps(patch_fields, ensure_ascii=False))
        final_category = run_baseline(baseline_src, """
import sys
from wsa import workbuddy
print(workbuddy.call(sys.argv[1], 'get_contact_profile', {'name': '张三'})['fields']['category'])
""", restored_db).splitlines()[-1]
        self.assertEqual(final_category, "合作关系")
        with sqlite3.connect(restored_db) as c:
            self.assertEqual(c.execute("select max(version) from schema_migrations").fetchone()[0], 8)
            self.assertEqual(c.execute("pragma integrity_check").fetchone()[0], "ok")
            self.assertEqual(c.execute("pragma foreign_key_check").fetchall(), [])


def profile_ref(name):
    from wsa import profile_advisor
    return profile_advisor.person_ref(name)


if __name__ == "__main__":
    unittest.main()
