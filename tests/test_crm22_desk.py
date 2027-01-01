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

    def test_secretary_views_require_nonce_and_are_read_only(self):
        from urllib.parse import quote
        db=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()/"social.db"
        ingest_capture(db,contact_hint="张三",source="manual",raw_text="张三：门店报表怎么收费？")
        self.start(db)
        def get(**kw):
            return self.req("/insights",**{"X-WSA-Query":quote(json.dumps(kw))})
        code,body=get(view="opportunities")
        self.assertEqual(code,200)
        self.assertEqual(json.loads(body)["total"],1)
        self.assertEqual(get(view="history")[0],200)
        self.assertEqual(get(view="apply_workspace")[0],400)
        self.assertEqual(get(view="resources",query="零售",url="bad")[0],400)
        self.assertEqual(self.req("/insights",method="POST")[0],405)
        self.assertEqual(self.req("/insights",Origin="https://example.invalid")[0],403)
        with closing(http.client.HTTPConnection("127.0.0.1",self.server.server_port,timeout=5)) as client:
            client.request("GET","/insights")
            self.assertEqual(client.getresponse().status,403)
        self.assertEqual(self.db.read_bytes(),self.before)

    def test_ui_contract_elements_and_capabilities(self):
        html = (BASE / "desk.html").read_text(encoding="utf-8")
        for token in ("清空筛选", "已确认活跃", "时间未知", "待我处理", "等待对方", "双方约定", "已忽略",
                      "定位证据", "返回列表", "最近互动", "未绑定", "版本过旧", "尚无数据", "无匹配", "修改请返回对话"):
            self.assertIn(token, html)
        self.assertNotIn("私聊识别", html)
        self.assertNotIn("kind_label", html)
        self.assertIn('<style nonce="__NONCE__">', html)
        self.assertIn('<script nonce="__NONCE__">', html)

    def test_detail_back_link_contract(self):
        html = (BASE / "desk.html").read_text(encoding="utf-8")
        self.assertIn(".back-link{", html)
        self.assertIn("function backBar(", html)
        self.assertIn('if(lastMode)return "‹ 返回"+(sections[lastMode]||"上一页");', html)
        self.assertIn('return "‹ 返回"+(view==="contacts"?"通讯录":views[view]||"通讯录");', html)
        self.assertIn("openMode(m,a);return}", html)
        self.assertIn('lastMode="";$("back-mode").hidden=true;', html)
        self.assertIn("去会话确认是否完成", html)
        self.assertIn("window.wsaPanel.ask(taskConfirmText(t))", html)
        self.assertIn("不要修改资料库", html)
        panel = (BASE / "panel.js").read_text(encoding="utf-8")
        self.assertIn("async ask(text)", panel)
        self.assertIn("async setVisibility(name, visible)", panel)
        for token in ("隐藏此人", "确认隐藏", "hideContactControl(x.name)", "window.wsaPanel.setVisibility(name,false)"):
            self.assertIn(token, html)

    def test_care_directory_omits_draft_and_detail_includes_source(self):
        db=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()/"social.db"
        ingest_capture(db,contact_hint="张三",raw_text="张三：最近在研究经营报表",
                       source="manual",message_at="2020-01-01T13:00:00+08:00")
        self.start(db)
        _,raw=self.req("/directory")
        listing=json.loads(raw)["crm"]["contacts"][0]
        self.assertEqual(listing["maintenance"]["health_state"],"cooling")
        self.assertNotIn("draft",listing["maintenance"])
        _,raw=self.req("/person/"+listing["ref"])
        detail=json.loads(raw)["contact"]
        self.assertIn("经营报表",detail["maintenance"]["draft"])
        self.assertEqual(detail["maintenance"]["evidence_id"],detail["timeline"][0]["evidence_id"])

    def test_review_evidence_only_in_detail(self):
        db=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()/"social.db"
        ingest_capture(db, contact_hint="张三", raw_text="我：我明天发合同", source="manual")
        ingest_capture(db, contact_hint="张三", raw_text="张三：合同已收到", source="manual")
        self.start(db)
        _,raw=self.req("/directory")
        listing=json.loads(raw)["crm"]
        task=listing["tasks"][0]
        self.assertEqual(task["commitment_kind"],"my_promise")
        self.assertEqual(task["lifecycle_hint"]["action"],"suggest_complete")
        self.assertNotIn("excerpt",task["lifecycle_hint"])
        self.assertNotIn("hint_ref",task["lifecycle_hint"])
        _,raw=self.req("/person/"+listing["contacts"][0]["ref"])
        detail=json.loads(raw)["contact"]
        bubble_ids={e["evidence_id"] for e in detail["timeline"]}
        self.assertIn(detail["tasks"][0]["lifecycle_hint"]["evidence_ref"],bubble_ids)
        self.assertIn(detail["tasks"][0]["primary_message"],bubble_ids)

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
