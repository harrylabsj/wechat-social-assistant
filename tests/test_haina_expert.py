import _env_guard  # noqa: F401

import importlib.util
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from wsa import watch_service, workbuddy
from wsa.store import ingest_capture

ROOT = Path(__file__).resolve().parents[1] / "agent/workbuddy/haina-wechat-social-expert"
spec = importlib.util.spec_from_file_location("haina", ROOT / "skills/wsa-runtime/scripts/bridge.py")
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


class HainaTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory())).resolve()
        app = home / "Library/Application Support/wechat-social-assistant"
        runtime = app / "versions/2.0.0"
        self.db = app / "data-v18/social.db"
        scripts = home / ".workbuddy/skills/wechat-watch/scripts"
        scripts.mkdir(parents=True)
        (scripts / "checkout").write_text(str(runtime))
        (scripts / "database").write_text(str(self.db))
        self.enterContext(patch.object(Path, "home", return_value=home))
        self.enterContext(patch.object(sys, "prefix", str(runtime / ".venv")))
        self.login = self.enterContext(patch.object(watch_service, "login_db", return_value=self.db))

    def call(self, op, **data):
        with patch("sys.stdin", io.StringIO(json.dumps(data))):
            return bridge.handle([op, "-"])

    def seed(self):
        ingest_capture(self.db, raw_text="我会提交方案", contact_hint="张三", message_at="2026-01-01T10:00")

    def test_no_fallback(self):
        self.assertEqual(set(self.call("get_reminder")), {"message"})
        with self.assertRaises(ValueError):
            self.call("probe")
        self.assertFalse(self.db.exists())
        self.seed()
        self.assertTrue(self.call("probe")["shared_database"])
        self.login.return_value = self.db.parent / "another.db"
        with self.assertRaises(ValueError):
            self.call("get_daily_brief")

    def test_limits(self):
        self.seed()
        for op, data in [
            ("send", {}), ("watch_start", {}), ("watch_status", {"db": "other"}),
            ("watch_config", {"confirmed": True, "brief_at": "09:00"}),
            ("update_handoff", {"confirmed": True, "action": "create"}),
            ("update_commitment", {"confirmed": True}),
        ]:
            with self.subTest(op=op), self.assertRaises(ValueError):
                self.call(op, **data)

    def test_other_writer_blocked(self):
        self.seed()
        other = dict(id=7, requester="workbuddy", assignee="another-writer")
        with patch.object(workbuddy, "call", return_value={"items": [other]}) as call:
            with self.assertRaisesRegex(ValueError, "撰稿任务"):
                self.call("update_handoff", job_id=7, action="accept", confirmed=True)
            call.assert_called_once_with(self.db, "list_handoffs", {})

    def test_conversation(self):
        self.seed()
        self.call("update_commitment", task_id=1, revision=0, actor="me", action="confirm",
                  confirmed=True, confirmation_text="update local commitment")
        preview = self.call("prepare_followup", name="张三")
        for action in ("return", "accept"):
            self.call("review_draft", name="张三", context_key=preview["context_key"],
                      request_id="review_001", confirmed=True, confirmation_text="prepare workbuddy review")
            job, = self.call("list_handoffs")["items"]
            self.assertFalse(self.call("list_drafts")["items"])
            self.call("update_handoff", job_id=job["id"], revision=job["revision"], action=action,
                      confirmed=True, confirmation_text="change relationship handoff")
        draft, = self.call("list_drafts")["items"]
        self.assertEqual(draft["status"], "draft")

    def test_attached_stdin_marker(self):
        self.seed()
        def attached(op, **data):
            with patch("sys.stdin", io.StringIO(json.dumps(data))):
                return bridge.handle([op + "-"])

        for op in ("search_messages", "search_transcripts"):
            self.assertEqual(attached(op, query="方案"), self.call(op, query="方案"))
        with patch("sys.stdin", io.StringIO("{}")):
            self.assertEqual(bridge.respond(["watch_config-"])["code"], "INVALID_ARGUMENT")
        self.assertFalse(watch_service._file(self.db, "policy").exists())
        if sys.platform == "darwin":
            self.assertEqual(attached("watch_config", confirmed=True, confirmation_text="watch config",
                                       interval_seconds=14)["interval_seconds"], 14)
        for op in ("send-", "search_messages--", "-"):
            self.assertEqual(bridge.respond([op])["code"], "UNKNOWN_OPERATION")

    def test_error_categories(self):
        import sqlite3
        self.assertEqual(bridge.respond(["watch_status"])["code"], "BINDING_ERROR")
        with patch("sys.stdin", io.StringIO("{bad")):
            self.assertEqual(bridge.respond(["search_messages", "-"])["code"], "INVALID_ARGUMENT")
        for error, code in [(PermissionError("private"), "PERMISSION_DENIED"),
                            (sqlite3.OperationalError("private"), "DATABASE_ERROR")]:
            with patch.object(bridge, "locate", side_effect=error):
                response = bridge.respond(["probe"])
                self.assertEqual(response["code"], code)
                self.assertNotIn("private", response["error"])

    def test_recent_window(self):
        from datetime import datetime, timedelta, timezone
        from contextlib import closing
        import sqlite3
        from wsa.observations import OCRObservation
        now = datetime(2026, 1, 2, 0, 20, tzinfo=timezone.utc)
        for n, seconds in enumerate([0, 3600, 3601, -1, 30, 40, 50, 60]):
            stamp = (now-timedelta(seconds=seconds)).astimezone(timezone(timedelta(hours=8))).isoformat()
            text = f"测试记录{n} 验证码 123456"
            rows = [OCRObservation(t, 1, x, y, .09, .02) for t,x,y in
                    [("搜索",.06,.96),("张三",.25,.96),(text,.31,.6)]]
            ingest_capture(self.db, raw_text=text, observations=rows, contact_hint="张三",
                           captured_at=stamp, source="workbuddy-watch", message_at="2025-12-01T12:00")
        ingest_capture(self.db, raw_text="手工录入", contact_hint="张三", captured_at=now.isoformat())
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute("update captures set source='pending:workbuddy-watch' where id=5")
            c.execute("insert or ignore into library_dirty values(6)")
            c.execute("update captures set source='verified:workbuddy-watch' where id=2")
            c.execute("update library_documents set zone='左栏' where capture_id=7")
        with patch("datetime.datetime", wraps=datetime) as clock:
            clock.now.return_value = now
            data = self.call("recent_captures")
            self.assertEqual([data[k] for k in ("total","available","pending","other")], [5,3,0,2])
            self.assertEqual([x["capture_id"] for x in data["items"]], [1,8,2])
            self.assertNotIn("123456", str(data))
            self.assertNotIn("items", self.call("recent_captures", summary_only=True))
            self.assertEqual(self.call("recent_captures", page=2)["items"], [])
            clock.now.return_value = now + timedelta(hours=3)
            self.assertEqual(self.call("recent_captures")["total"], 0)
        for args in ({"page": True}, {"summary_only": "true"}, {"minutes": 120}):
            with self.assertRaises(ValueError):
                self.call("recent_captures", **args)

    def test_onboarding_start_after_consent_only(self):
        scripts = Path.home() / ".workbuddy/skills/wechat-watch/scripts"
        for name in ("database", "checkout"):
            (scripts / name).unlink()
        self.login.return_value = None
        with patch.object(sys, "platform", "darwin"), patch.object(watch_service, "_start") as start:
            before = self.call("onboarding")
            self.assertEqual(before["step"], "choose_setup")
            consent = dict(confirmed=True, confirmation_text="initialize local storage")
            self.assertTrue(self.call("initialize", **consent)["created"])
            self.assertFalse(self.call("initialize", **consent)["created"])
            after = self.call("onboarding")
            self.assertEqual(after["step"], "offer_start")
            self.assertEqual(before["policy"], {k: after["status"][k] for k in before["policy"]})
            with self.assertRaises(ValueError):
                self.call("watch_start", **consent)
            start.assert_not_called()
            self.call("watch_start", confirmed=True, confirmation_text="watch start")
            start.assert_called_once()
            # A successful command without a live process must not count as startup.
            self.assertEqual(self.call("onboarding")["step"], "offer_start")

    def test_onboarding_read_only_states(self):
        self.seed()
        with patch.object(sys, "platform", "darwin"):
            with self.assertRaises(ValueError):
                self.call("onboarding", confirmed=True)
            with patch.object(watch_service, "_start") as start:
                result = self.call("onboarding")
                self.assertEqual(result["step"], "offer_start")
                self.assertIsNone(result["status"]["last_stored_at"])
                self.call("watch_pause", confirmed=True, confirmation_text="watch pause")
                self.assertEqual(self.call("onboarding")["step"], "paused")
                self.assertTrue(self.call("watch_status")["paused"])
                start.assert_not_called()

    def test_onboarding_requires_capture_evidence(self):
        self.seed()
        with patch.object(sys, "platform", "darwin"), patch.object(
            watch_service, "_live", return_value={"session": "test", "saved_frames": 1, "ocr_pending": 1}
        ):
            self.assertEqual(self.call("onboarding")["step"], "verify_first_record")
            ingest_capture(self.db, raw_text="张三：明天见", contact_hint="张三", source="workbuddy-watch")
            self.assertEqual(self.call("onboarding")["step"], "verify_first_record")
            from wsa.observations import OCRObservation
            rows = [OCRObservation(text, 1, x, y, .08, .02) for text, x, y in
                    [("搜索", .05, .96), ("张三", .25, .96), ("收到", .31, .6)]]
            ingest_capture(self.db, raw_text="张三\n收到", observations=rows, source="workbuddy-watch")
            guide = self.call("onboarding")
            self.assertEqual(guide["step"], "has_records")
            self.assertTrue(guide["status"]["last_stored_at"])
            self.assertNotIn("明天见", str(guide))
            self.assertNotIn("收到", str(guide))

    def test_onboarding_exceptions(self):
        self.seed()
        for phase, code, expected in [
            ("scheduled", "scheduled", "scheduled"), ("stopping", "stopping", "stopping"),
            ("running", "error_unconfirmed", "check_service"),
        ]:
            with patch.object(sys, "platform", "darwin"), patch.object(workbuddy, "call", return_value={
                "state": phase, "paused": False, "diagnosis": {"code": code}, "last_stored_at": "old",
            }) as call:
                self.assertEqual(self.call("onboarding")["step"], expected)
                call.assert_called_once_with(self.db, "watch_status", {})
        with patch.object(sys, "platform", "linux"):
            self.assertEqual(bridge.onboarding("needs_init", self.db)["step"], "manual_setup")
            self.assertEqual(bridge.onboarding("ready", self.db)["step"], "manual_only")

    def test_manifest(self):
        meta = json.loads((ROOT / ".codebuddy-plugin/plugin.json").read_text())
        self.assertEqual(meta["name"], ROOT.name)
        self.assertEqual(meta["version"], bridge.VERSION)
        self.assertEqual(len(meta["skills"]), 5)
        for skill in meta["skills"]:
            self.assertTrue((ROOT / skill / "SKILL.md").is_file())
        for entry in meta["agents"] + [meta["avatar"]]:
            self.assertTrue((ROOT / entry).is_file())


@unittest.skipUnless(sys.platform == "darwin", "Mac foreground capture integration")
class CleanInstallTests(unittest.TestCase):
    def setUp(self):
        import zipfile
        from tools.build_haina_expert import build
        base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.home = base / "空白用户 Home"
        self.home.mkdir()
        self.app = self.home / "Library/Application Support/wechat-social-assistant"
        self.db = self.app / "workbuddy/social.db"
        self.package = base / "expert.zip"
        build(self.package)
        self.plugin = base / "WorkBuddy Expert"
        with zipfile.ZipFile(self.package) as z:
            self.assertIsNone(z.testzip())
            z.extractall(self.plugin)
        self.runner = self.plugin / "skills/wsa-runtime/scripts/run.sh"

    def request(self, op, ok=True, **args):
        import subprocess
        command = ["/bin/bash", str(self.runner), op, "-"]
        result = subprocess.run(command, cwd=self.home, input=json.dumps(args), text=True,
                                env={"PATH": "/usr/bin:/bin", "HOME": str(self.home),
                                     "WSA_DB": str(self.home / "wrong.db")},
                                capture_output=True, timeout=15)
        self.assertTrue(result.stdout, result.stderr)
        obj = json.loads(result.stdout)
        self.assertEqual(obj["ok"], ok, (op, obj))
        self.assertEqual(result.returncode == 0, ok)
        self.assertFalse((self.home / "wrong.db").exists())
        return obj.get("data")

    def initialize(self):
        return self.request("initialize", confirmed=True, confirmation_text="initialize local storage")

    def test_missing_source_does_not_block_other_checks_or_invent_counts(self):
        self.assertIn("不能自动使用示例", self.request("probe")["read_guidance"])
        for op, args in [
            ("query_crm", {"view": "tasks"}), ("list_commitments", {}),
            ("maintenance_due", {}), ("daily_followup_digest", {}),
            ("get_daily_brief", {}), ("secretary", {"view": "profiles"}),
            ("secretary", {"view": "archive_summary"}),
            ("secretary", {"view": "people_search", "query": "需要酒店", "intent": "unknown"}),
        ]:
            with self.subTest(op=op, args=args):
                result = self.request(op, **args)
                self.assertFalse(result["available"])
                self.assertIsNone(result["total"])
                self.assertEqual(result["items"], [])
                self.assertIn("无法核实", result["reason"])
                if args.get("intent"):
                    self.assertEqual(result["filters"]["intent"], "unknown")
        self.request("initialize", ok=False)
        self.request("watch_start", ok=False)
        self.assertFalse(self.app.exists())
        self.assertTrue(self.initialize()["created"])
        self.assertEqual(self.request("secretary", view="people_search", query="酒店",
                                      intent="unknown")["total"], 0)

    def test_fresh_zip(self):
        import zipfile
        self.assertEqual(self.request("probe")["install_state"], "needs_init")
        guide = self.request("onboarding")
        self.assertEqual(guide["step"], "choose_setup")
        self.assertFalse(guide["policy"]["keep_images"])
        self.request("get_reminder")
        self.request("initialize", ok=False)
        self.request("watch_status", ok=False)
        self.assertFalse(self.app.exists())
        self.assertTrue(self.initialize()["created"])
        status = self.request("watch_status")
        self.assertEqual(self.request("onboarding")["step"], "offer_start")
        self.assertEqual(guide["policy"], {k: status[k] for k in guide["policy"]})
        self.assertEqual(status["interval_seconds"], 10)
        self.assertEqual((status["state"], status["login_enabled"], status["retention_days"]),
                         ("stopped", False, 7))
        self.request("watch_start", ok=False)
        self.request("watch_config", confirmed=True, confirmation_text="watch config", retention_days=12)
        self.assertEqual(self.request("watch_status")["retention_days"], 12)
        self.request("add_transcript", name="张三", content="我会提交方案", confirmed=True,
                     confirmation_text="save provided transcript")
        self.request("get_memory_card", name="张三")
        self.request("get_daily_brief")
        self.request("list_commitments")
        self.request("retention_preview")
        with zipfile.ZipFile(self.package) as z:
            z.extractall(self.plugin)
        self.assertFalse(self.initialize()["created"])
        self.assertEqual(self.request("search_transcripts", query="提交方案")["total"], 1)
        self.assertFalse((self.home / ".workbuddy").exists())
        self.assertFalse((self.home / "Library/LaunchAgents").exists())
        self.assertFalse(list(self.home.rglob("*.png")))

    def test_legacy_copy(self):
        import sqlite3
        from contextlib import closing
        legacy = self.app / "profiles/workbuddy-default/data/social.db"
        ingest_capture(legacy, raw_text="我会提交方案", contact_hint="张三")
        with closing(sqlite3.connect(legacy)) as c, c:
            for action in ("insert", "update", "delete"):
                c.execute(f"drop trigger library_observation_{action}")
            c.executescript("""drop view message_records; drop table library_documents;
                drop table if exists library_fts; drop table library_dirty;
                drop index library_month; delete from schema_migrations where version>=6;""")
        original = legacy.read_bytes()
        self.assertEqual(self.request("probe")["install_state"], "legacy")
        self.assertEqual(self.request("onboarding")["step"], "review_upgrade")
        self.request("initialize", ok=False, confirmed=True, confirmation_text="initialize local storage")
        self.request("upgrade-copy", ok=False)
        self.assertFalse(self.db.exists())
        self.request("upgrade-copy", confirmed=True, confirmation_text="upgrade private copy")
        self.assertEqual(self.request("search_transcripts", query="提交方案")["total"], 1)
        self.assertEqual(original, legacy.read_bytes())

    def test_main_without_global_skill(self):
        main = self.app / "data-v18/social.db"
        ingest_capture(main, raw_text="我会提交方案", contact_hint="张三")
        self.assertTrue(self.request("probe")["shared_database"])
        self.assertEqual(self.request("search_transcripts", query="提交方案")["total"], 1)
        self.assertFalse(self.db.exists())
        ingest_capture(self.app / "data/social.db", raw_text="另一份", contact_hint="李四")
        self.request("probe", ok=False)

    def test_paused_service(self):
        self.initialize()
        self.request("watch_pause", confirmed=True, confirmation_text="watch pause")
        self.assertTrue(self.request("watch_status")["paused"])
        try:
            state = self.request("watch_start", confirmed=True, confirmation_text="watch start")
            self.assertEqual(state["state"], "paused")
            self.assertEqual(state["inserted"], 0)
        finally:
            self.request("watch_stop", confirmed=True, confirmation_text="watch stop")
        self.assertEqual(self.request("watch_status")["state"], "stopped")
        self.assertFalse(list(self.home.rglob("*.png")))
