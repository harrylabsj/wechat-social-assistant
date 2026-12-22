import _env_guard  # noqa: F401

from contextlib import closing
import http.client
import importlib.util
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import unittest

from wsa.store import ingest_capture, connect

BASE = Path(__file__).resolve().parents[1] / "agent/workbuddy/haina-wechat-social-expert/skills/wsa-runtime/scripts"
spec = importlib.util.spec_from_file_location("desk_v22", BASE / "desk.py")
desk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desk)


class DeskV22Tests(unittest.TestCase):
    def start(self, db):
        self.db = db
        self.before = db.read_bytes() if db.exists() else None
        self.server = desk.Desk(db)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def req(self, path, method="GET", **headers):
        with closing(http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=4)) as c:
            c.request(method, path, headers={"X-WSA-Desk": self.server.key, **headers})
            r = c.getresponse()
            return r.status, r.read().decode()

    def test_ui_contract_elements_and_capabilities(self):
        html = (BASE / "desk.html").read_text(encoding="utf-8")
        for token in ("清空筛选", "已确认活跃", "时间未知", "待我处理", "等待对方", "双方约定", "已忽略",
                      "定位证据", "返回列表", "最近互动", "未绑定", "版本过旧", "尚无数据", "无匹配", "修改请返回对话"):
            self.assertIn(token, html)
        self.assertNotIn("私聊识别", html)
        self.assertNotIn("kind_label", html)
        self.assertIn('<style nonce="__NONCE__">', html)
        self.assertIn('<script nonce="__NONCE__">', html)

    def test_directory_capabilities_and_error_codes(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        db = root / "social.db"
        ingest_capture(db, contact_hint="张三", raw_text="我：明天见面", source="manual", interaction_at=None)
        self.start(db)
        self.assertEqual(self.db.read_bytes(), self.before)
        status, body = self.req("/directory")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertIn("crm22.task_meta", data["capabilities"])
        self.assertEqual(data["crm"]["stats"]["interaction_unknown_count"], 1)
        card = data["crm"]["contacts"][0]
        self.assertNotIn("timeline", card)
        self.assertNotIn("evidence", data["crm"]["tasks"][0] if data["crm"]["tasks"] else {})

        for method in ("POST", "PUT", "PATCH", "DELETE"):
            self.assertEqual(self.req("/directory", method=method)[0], 405)
        st, miss = self.req("/person/not-exist-ref")
        self.assertEqual(st, 404)
        self.assertEqual(json.loads(miss)["code"], "no_match")
        self.assertEqual(self.db.read_bytes(), self.before)

    def test_version_too_old_and_missing_db_codes(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        db = root / "social.db"
        ingest_capture(db, contact_hint="张三", raw_text="我：明天见面", source="manual", interaction_at=None)
        self.start(db)
        with connect(db) as conn:
            conn.execute("insert or replace into schema_migrations(version,applied_at) values(99,'x')")
        status, body = self.req("/directory")
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body)["code"], "version_too_old")
        with connect(db) as conn:
            conn.execute("delete from schema_migrations where version=99")
            conn.execute("delete from schema_migrations where version>=9")
            for t in ("crm22_evidence", "crm22_suggestions", "crm22_task_meta", "crm22_sources", "crm22_messages", "crm22_receipts"):
                conn.execute(f"drop table {t}")
        status, body = self.req("/directory")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["capabilities"], [])



    def test_missing_database_reports_unbound_and_is_not_created(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        missing = root / "missing-social.db"
        self.start(missing)
        status, body = self.req("/directory")
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body)["code"], "unbound")
        self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
