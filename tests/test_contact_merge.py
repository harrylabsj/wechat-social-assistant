import _env_guard  # noqa: F401

from pathlib import Path
import sqlite3
import tempfile
import unittest

from wsa import direct, identity, store, workbuddy
from wsa.contact_directory import read_directory


class ContactLinkAndNoiseTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "social.db"
        store.ingest_capture(self.db, raw_text="张三：项目报价已发\n我：收到", contact_hint="张三",
                             source="manual", message_at="2026-12-21T10:00:00+08:00")
        store.ingest_capture(self.db, raw_text="张三：请今天确认一下\n我：好的", contact_hint="张三",
                             source="manual", message_at="2026-12-21T11:00:00+08:00")
        store.ingest_capture(self.db, raw_text="李四：发票抬头发您了\n我：谢谢", contact_hint="李四",
                             source="manual", message_at="2026-12-21T10:30:00+08:00")
        store.ingest_capture(self.db, raw_text="李四：电子发票请查收\n我：收到", contact_hint="李四",
                             source="manual", message_at="2026-12-21T12:00:00+08:00")
        with sqlite3.connect(self.db) as c:
            self.p1 = c.execute("select id from people where name='张三'").fetchone()[0]
            self.p2 = c.execute("select id from people where name='李四'").fetchone()[0]
            self.cap2 = c.execute("select min(id) from captures where person_id=?", (self.p2,)).fetchone()[0]

    def test_identity_link_and_unlink_on_schema8_merges_display(self):
        with sqlite3.connect(self.db) as c:
            for t in ("crm22_evidence", "crm22_suggestions", "crm22_task_meta", "crm22_sources", "crm22_messages", "crm22_receipts"):
                c.execute(f"drop table {t}")
            c.execute("delete from schema_migrations where version >= 9")

        r = identity.change(self.db, {
            "action": "link", "confirmed": True, "source": 0, "id": self.cap2, "owner_id": self.p2,
            "name": "张三", "label": "",
        })
        self.assertIn("已合并显示", r["message"])

        contacts = read_directory(self.db)["crm"]["contacts"]
        names = [c["name"] for c in contacts]
        self.assertIn("张三", names)
        self.assertNotIn("李四", names)
        merged = next(c for c in contacts if c["name"] == "张三")
        self.assertEqual(merged["interaction_count"], 4)
        self.assertEqual(merged["identity_warning"], "", "explicitly linked ids must not trigger ambiguity warning")
        for m in merged["timeline"]:
            self.assertNotEqual(m["speaker"], "李四")

        # Merged name remains accessible through official guarded WorkBuddy API.
        prof = workbuddy.call(self.db, "get_contact_profile", {"name": "张三"})
        self.assertIsNotNone(prof)

        with sqlite3.connect(self.db) as c:
            self.assertEqual(c.execute("select max(version) from schema_migrations").fetchone()[0], 8)
            self.assertEqual(c.execute("select count(*) from contact_links").fetchone()[0], 1)
            self.assertEqual(c.execute("select count(*) from captures").fetchone()[0], 4, "original captures preserved")

        u = identity.change(self.db, {
            "action": "unlink", "confirmed": True, "source": 0, "id": self.cap2, "owner_id": self.p2,
            "target_id": self.p1,
        })
        self.assertIn("已撤销合并", u["message"])
        after_names = [c["name"] for c in read_directory(self.db)["crm"]["contacts"]]
        self.assertIn("张三", after_names)
        self.assertIn("李四", after_names)

    def test_settings_page_account_title_filtered_without_deleting_captures(self):
        self.assertFalse(direct.acceptable("账号"))
        store.ingest_capture(self.db, raw_text="账号\n退出登录\n登录方式\n自动下载小于\n20 MB文件",
                             contact_hint="账号", source="manual", message_at="2026-12-21T13:00:00+08:00")
        d = read_directory(self.db)
        names = [c["name"] for c in d["crm"]["contacts"]]
        self.assertIn("张三", names)
        self.assertNotIn("账号", names)
        with sqlite3.connect(self.db) as c:
            pid = c.execute("select id from people where name='账号'").fetchone()[0]
            self.assertEqual(c.execute("select count(*) from captures where person_id=?", (pid,)).fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
