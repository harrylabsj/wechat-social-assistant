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

    def test_fresh_zip(self):
        import zipfile
        self.assertEqual(self.request("probe")["install_state"], "needs_init")
        self.request("get_reminder")
        self.request("initialize", ok=False)
        self.request("watch_status", ok=False)
        self.assertFalse(self.app.exists())
        self.assertTrue(self.initialize()["created"])
        status = self.request("watch_status")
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
