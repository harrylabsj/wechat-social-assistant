import _env_guard  # noqa: F401

from email import message_from_string
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from wsa import audit, cli, enrichment, group_friends, mcp_server, outreach, sources, store, web
from wsa.observations import OCRObservation


class ReviewRegressions(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.db = self.root / "data" / "social.db"
        store.init_db(self.db)

    def test_shared_and_symlinked_orphans_are_never_removed(self):
        folder = self.db.parent / "captures"
        folder.mkdir()
        target = self.root / "outside.docx"
        target.write_bytes(b"keep")
        (folder / "wechat-link.png").symlink_to(target)
        with store.connect(self.db) as conn:
            self.assertEqual(store.orphan_capture_images(conn, managed_roots=(folder,)), [])
        other = self.root / "shared"
        other.mkdir()
        image = other / "wechat-other.png"
        image.write_bytes(b"keep")
        with patch.dict(os.environ, WSA_CAPTURES_DIR=str(other)):
            self.assertEqual(cli.main(["--db", str(self.db), "captures-dir", "--purge-orphans", "--yes"]), 2)
        self.assertTrue(target.is_file() and image.is_file())

    def test_export_never_replaces_data_and_backup_has_no_image_ownership(self):
        image = self.root / "wechat-test.png"
        image.write_bytes(b"png")
        store.ingest_capture(self.db, raw_text="张三：测试消息", contact_hint="张三",
                             source="manual", image_path=str(image), image_managed=True)
        for path in (self.db, image):
            with self.assertRaises(FileExistsError):
                audit.export_local_data(self.db, out_path=path)
        with store.connect(self.db) as conn:
            conn.execute("update people set wechat_id='wx_demo_1024'")
        exported = self.root / "safe.json"
        audit.export_local_data(self.db, out_path=exported)
        self.assertNotIn("wx_demo_1024", exported.read_text())
        backup = store.backup_database(self.db, self.root / "backup.db")
        with store.connect(backup) as conn:
            self.assertEqual(conn.execute("select image_managed from captures").fetchone()[0], 0)
        with store.connect(self.db) as conn:
            self.assertEqual(conn.execute("select image_managed from captures").fetchone()[0], 1)

    def test_manual_fields_and_explicit_clear_survive_import(self):
        web.save_contact_meta(self.db, person_name="张三", updates=dict(category="朋友", notes="保留", tags="标签"))
        web.save_contact_meta(self.db, person_name="张三", updates=dict(tags=""))
        record = enrichment.record_contact_enrichment(
            self.db, person_name="张三", fields=dict(company="示例公司", tags="旧标签", notes="旧备注"))
        self.assertEqual(record.fields, dict(company="示例公司", category="朋友", notes="保留"))

    def test_passive_group_refresh_does_not_promote_replies_or_touch_time(self):
        store.ingest_capture(self.db, raw_text="项目群（2）\n张三：\n明天开会\n我们一起确认方案。",
                             contact_hint="项目群（2）", interaction_at=None)
        store.refresh_derived_people(self.db)
        with store.connect(self.db) as conn:
            people = dict(conn.execute("select name,last_interaction_at from people"))
        self.assertNotIn("明天开会", people)
        self.assertIsNone(people["张三"])

    def test_name_inside_unknown_message_is_not_sender_evidence(self):
        rows = [OCRObservation(t, .99, .34, y, .10, h) for t, y, h in (
            ("王五", .85, .018), ("张三", .81, .022), ("请确认时间", .78, .022))]
        self.assertFalse(group_friends.extract_group_friend_messages(rows, "项目群", {"张三": "张三"}))

    def test_notification_does_not_terminate_stdio_and_future_purge_is_refused(self):
        out = StringIO()
        mcp_server.serve_stdio(StringIO('{"method":123}\n{"method":"ping","id":5}\n'), out)
        self.assertEqual(json.loads(out.getvalue().splitlines()[-1])["id"], 5)
        with self.assertRaisesRegex(ValueError, "as_of"):
            mcp_server._tool_purge_expired_captures(dict(
                dry_run=False, confirmed=True, confirmation_text="purge expired captures", as_of="2099-01-01"))

    def test_drafts_are_counted_and_deleted(self):
        outreach.create_outreach_drafts(self.db, items=[dict(person_name=n, draft_text="草稿") for n in ("张三", "李四")],
                                        confirmed=True, confirmation_text=outreach.CREATE_CONFIRMATION_TEXT)
        self.assertEqual(audit.delete_contact_data(self.db, "张三", dry_run=True).removed_drafts, 1)
        self.assertEqual(audit.delete_contact_data(self.db, "张三").removed_drafts, 1)
        self.assertEqual(store.reset_memory(self.db).removed_drafts, 1)
        self.assertFalse(outreach.list_outreach_drafts(self.db))

    def test_obsidian_preview_redaction_and_manual_edit(self):
        vault = self.root / "notes"
        args = ["--db", str(self.db), "export-obsidian", "--vault", str(vault)]
        self.assertEqual(cli.main(args + ["--dry-run"]), 0)
        self.assertFalse(vault.exists())
        note = self.root / "demo.md"
        self.assertTrue(cli._write_obsidian(note, "验证码 123456，13800138000"))
        body = note.read_text()
        self.assertNotIn("123456", body)
        self.assertNotIn("13800138000", body)
        note.write_text(body + "补充")
        self.assertFalse(cli._write_obsidian(note, "新内容"))
        self.assertEqual(note.read_text(), body + "补充")

    def test_note_refresh_preserves_only_manually_edited_fields(self):
        from wsa.obsidian_memory import import_obsidian_enrichments
        vault = self.root / "notes"
        folder = vault / "社交圈" / "人脉"
        folder.mkdir(parents=True)
        note = folder / "张三.md"
        def sync(value):
            note.write_text(f"# 张三\n## 手工补充\n- 分类：{value}\n- 标签：{value}\n- 备注：{value}")
            import_obsidian_enrichments(self.db,vault=vault)
            return enrichment.list_contact_enrichments(self.db)[0].fields
        self.assertEqual(sync("朋友")["category"],"朋友")
        self.assertEqual(sync("客户"),dict(category="客户",tags="客户",notes="客户"))
        web.save_contact_meta(self.db,person_name="张三",updates=dict(tags="",notes="手改"))
        self.assertEqual(sync("合作"),dict(category="合作",notes="手改"))
        self.assertEqual(sync("伙伴"),dict(category="伙伴",notes="手改"))

    def test_legacy_import_recovers_baseline_without_claiming_manual_edits(self):
        with store.connect(self.db) as conn:
            conn.execute("""insert into contact_enrichments
                (person_name,fields_json,source,raw_text,imported_at,updated_at)
                values(?,?,'obsidian',?,'2025-01-01','2025-01-02')""",
                ("张三",json.dumps(dict(category="朋友",notes="手改")),"## 手工补充\n- 分类：朋友\n- 备注：旧值"))
        def sync(**fields):
            return enrichment.record_contact_enrichment(self.db,person_name="张三",fields=fields).fields
        self.assertEqual(sync(category="客户",notes="手改"),dict(category="客户",notes="手改"))
        sync(company="示例公司")
        self.assertEqual(sync(category="合作",notes="新值"),dict(category="合作",notes="手改",company="示例公司"))

    def test_purge_timestamp_is_preview_only(self):
        from wsa.privacy import purge_expired_captures
        store.ingest_capture(self.db,raw_text="张三：测试记录",contact_hint="张三")
        future = "2099-12-31"
        args = ["--db",str(self.db),"privacy","purge","--as-of",future]
        self.assertEqual(cli.main(args+["--dry-run"]),0)
        with self.assertRaisesRegex(SystemExit,"dry-run"):
            cli.main(args+["--yes"])
        for stamp in (future,"2020-01-01"):
            with self.assertRaisesRegex(ValueError,"dry-run"):
                purge_expired_captures(self.db,as_of=stamp,dry_run=False)
        with store.connect(self.db) as conn:
            self.assertEqual(conn.execute("select count(*) from captures").fetchone()[0],1)

    def test_legacy_note_and_encoded_sender(self):
        note = self.root / "legacy.md"
        note.write_text("我的笔记")
        with patch("sys.stdout",new_callable=StringIO) as output:
            self.assertFalse(cli._write_obsidian(note,"新内容"))
        self.assertIn("先备份",output.getvalue())
        self.assertEqual(note.read_text(),"我的笔记")
        msg = message_from_string("From: =?UTF-8?B?5byg5LiJ?= <a@example.com>\n\n")
        self.assertEqual(sources._email_people(msg),["张三"])

    def test_bom_and_legacy_multipart_message(self):
        card = self.root / "demo.vcf"
        card.write_text("BEGIN:VCARD\nVERSION:3.0\nFN:张三\nEND:VCARD\n", encoding="utf-8-sig")
        self.assertEqual(sources.import_relationship_sources(self.db, paths=[card]).imported_count, 1)
        message = message_from_string('Content-Type: multipart/mixed; boundary=X\n\n--X\nContent-Type: text/plain\n\nhello\n--X--\n')
        self.assertEqual(sources._email_body(message).strip(), "hello")

    def test_custom_retention_cannot_reuse_generic_confirmation(self):
        with self.assertRaisesRegex(ValueError, "30 days"):
            mcp_server._tool_purge_expired_captures(dict(
                dry_run=False, retention_days=30, confirmed=True, confirmation_text="purge expired captures"))

    def test_schema_failure_rolls_back_and_current_read_needs_no_writer_lock(self):
        other = self.root / "failed.db"
        with patch.object(store, "_migration_v3_perception_metadata", side_effect=RuntimeError("stop")):
            with self.assertRaises(RuntimeError):
                store.init_db(other)
        with store.connect(other) as conn:
            self.assertFalse(conn.execute("select name from sqlite_master where type='table'").fetchall())
        with store.connect(self.db) as conn:
            conn.execute("begin immediate")
            store.init_db(self.db)

    def test_crm_cache_reused_until_wal_changes(self):
        import threading
        from types import SimpleNamespace
        server = SimpleNamespace(db_path=self.db, captures_dir=self.root, _crm_lock=threading.Lock(), _crm_cache=None)
        with store.connect(self.db) as conn, patch.object(web, "build_crm_view", return_value={}) as build:
            for _ in range(2):
                web.DashboardHTTPServer.crm_page(server, 50, 0)
            self.assertEqual(build.call_count, 1)
            conn.execute("insert into people(name,created_at,updated_at) values('张三','test','test')")
            conn.commit()
            web.DashboardHTTPServer.crm_page(server, 50, 0)
            self.assertEqual(build.call_count, 2)
