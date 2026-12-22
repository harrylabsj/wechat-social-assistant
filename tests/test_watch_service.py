import _env_guard  # noqa: F401

import os
from datetime import datetime
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

from wsa import cli, mcp_server, watch_service as service
from wsa.settings import save_watch_interval
from wsa.store import connect


def approval(name, **values):
    return dict(confirmed=True, confirmation_text=name.replace("_", " "), **values)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.db = self.root / "测试 data" / "social.db"
        self.enterContext(patch.dict(os.environ, {"WSA_DB": str(self.db)}))
        self.enterContext(patch.object(service, "login_db", return_value=self.db))

    def call(self, name, **opts):
        return service.control(self.db, name, approval(name, **opts))

    def test_default_interval_and_explicit_overrides(self):
        self.assertEqual(service.status(self.db)["interval_seconds"], 10)
        save_watch_interval(self.db, 60)
        self.assertEqual(service.status(self.db)["interval_seconds"], 60)
        self.call("watch_config", interval_seconds=15)
        self.assertEqual(service.status(self.db)["interval_seconds"], 15)

    def test_rpc_status_and_confirmation(self):
        def rpc(name, args):
            return mcp_server.handle_jsonrpc(dict(jsonrpc="2.0", id=1, method="tools/call",
                                                  params=dict(name=name, arguments=args)))
        data = rpc("watch_status", {})["result"]["structuredContent"]
        self.assertEqual(data["state"], "stopped")
        self.assertTrue(data["login_enabled"])
        self.assertFalse(data["keep_images"])
        self.assertFalse(self.db.parent.exists())
        for name in service.TOOLS.keys() - {"watch_status"}:
            for args in [{}, {"confirmed": True}, approval("wrong"), approval(name, db_path="/tmp/other.db"),
                         approval(name, mode="screen"), approval(name, pid=1)]:
                self.assertIn("error", rpc(name, args))
        self.assertFalse(self.db.parent.exists())
        config = rpc("watch_config", approval("watch_config", hours="09:00-21:00", interval_seconds=10))
        self.assertEqual(config["result"]["structuredContent"]["interval_seconds"], 10)
        self.assertEqual(service._file(self.db, "policy").stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.db.exists())

    def test_three_second_capture_with_retention(self):
        save_watch_interval(self.db, 3)
        self.assertEqual(service.status(self.db)["interval_seconds"], 3)
        self.call("watch_config", interval_seconds=3, keep_images=True, retention_days=7)
        self.simulate_frame()
        policy = service._policy(self.db)
        self.assertEqual((policy["interval_seconds"],policy["retention_days"]), (3,7))
        saved = service._save_window(self.db, "test", policy)
        with patch.object(service, "recognize_crop", return_value="张三\n见面"):
            self.assertEqual(service._recognize_saved(self.db, "test", policy, saved), "inserted")
        self.assertEqual(len(list((self.db.parent/"captures").glob("*.png"))),1)

    def test_invalid_settings_never_start(self):
        for opts in [{}, {"interval_seconds": True}, {"interval_seconds": 2}, {"keep_images": 1},
                     {"hours": "24:00-23:00"}, {"hours": "09:00-09:00"}, {"hours": 42}]:
            with self.assertRaises(ValueError):
                self.call("watch_config", **opts)
        with self.assertRaises(ValueError):
            self.call("watch_pause", minutes=-1)
        self.assertFalse(self.db.parent.exists())

    def test_schedule_and_pause(self):
        def phase(time):
            return service._phase(service._policy(self.db), datetime.fromisoformat("2026-12-22T" + time))
        self.call("watch_config", hours="21:00-09:00")
        self.assertEqual([phase(t) for t in ("20:59", "21:00", "00:30", "09:00")],
                         ["scheduled", "running", "running", "scheduled"])
        with patch.object(service.time, "time", return_value=datetime(2026,12,22,1).timestamp()):
            self.call("watch_pause", minutes=120)
        self.assertEqual(phase("02:59"), "paused")
        self.assertEqual(phase("03:00"), "running")
        self.call("watch_pause")
        self.assertEqual(phase("21:00"), "paused")
        self.call("watch_resume")
        self.assertEqual(phase("09:00"), "scheduled")
        self.assertEqual(service.status(self.root / "other.db")["hours"], "all")

    def test_service_uses_existing_login_arguments(self):
        argv = service._job(self.db)["ProgramArguments"][4:]
        with patch.object(sys, "argv", ["wsa.cli", *argv]), patch.object(service, "run", return_value=0) as run:
            self.assertEqual(cli.main(argv), 0)
            self.assertEqual(run.call_args.args[0], self.db)
        with patch.object(cli, "_run_watch", return_value=0) as manual:
            cli.main(["--db", str(self.db), "watch"])
            manual.assert_called_once()

    def simulate_frame(self):
        def fake(path, **kwargs):
            self.assertEqual(kwargs, dict(mode="window", backend="auto", window_id=42))
            path.write_bytes(b"synthetic")
        self.enterContext(patch.object(service, "frontmost_window_id", return_value=42))
        self.enterContext(patch.object(service, "capture_screenshot", side_effect=fake))
        return self.enterContext(patch.object(service, "ocr_image", return_value="张三\n明天见面"))

    def test_text_only_and_unchanged_frames(self):
        ocr = self.simulate_frame()
        policy = service._policy(self.db)
        result, key = service._frame(self.db, "test", policy, None)
        self.assertEqual(result, "inserted")
        self.assertFalse(ocr.call_args.args[0].exists())
        self.assertEqual(service._frame(self.db, "test", policy, key), ("unchanged", key))
        ocr.assert_called_once()
        with connect(self.db) as conn:
            self.assertIsNone(conn.execute("select image_path from captures").fetchone()[0])
            self.assertIsNone(conn.execute("select last_interaction_at from people").fetchone()[0])
        self.assertFalse((self.db.parent / "captures").exists())
        self.assertEqual(service.status(self.db)["today"], {"fragments": 1, "conversations": 1})

    def test_transient_filter_retries_but_group_caches(self):
        ocr = self.simulate_frame()
        policy = service._policy(self.db)
        for why in ("empty_header","weak_title","empty_body","group"):
            def skip(frame, *, on_skip, retain):
                on_skip(why)
            ocr.side_effect = skip
            result, key = service._frame(self.db,"test",policy,None)
            self.assertEqual(result, "filtered:"+why)
            self.assertEqual(key is not None, why=="group")
        self.assertEqual(service._frame(self.db,"test",policy,key), ("unchanged",key))
        self.assertFalse(self.db.exists())

    def test_pause_during_ocr_discards_frame(self):
        ocr = self.simulate_frame()
        self.call("watch_config", keep_images=True)
        def pause(_, **kwargs):
            self.call("watch_pause")
            return "合成数据"
        ocr.side_effect = pause
        self.assertIsNone(service._save_window(self.db, "test", service._policy(self.db)))
        self.assertFalse(self.db.exists())
        self.assertFalse(ocr.call_args.args[0].exists())
        self.assertFalse((self.db.parent / "captures").exists())

    def test_local_retention_repeated_frames(self):
        self.simulate_frame()
        self.call("watch_config", keep_images=True)
        policy = service._policy(self.db)
        for expected in ["inserted", "duplicates"]:
            saved = service._save_window(self.db, "test", policy)
            with patch.object(service, "recognize_crop", return_value="张三\n见面"):
                self.assertEqual(service._recognize_saved(self.db, "test", policy, saved), expected)
        photo, second = (self.db.parent / "captures").glob("*.png")
        self.assertNotEqual(photo, second)
        self.assertEqual(photo.stat().st_mode & 0o777, 0o600)
        with connect(self.db) as conn:
            self.assertIsNone(conn.execute("select image_path from captures").fetchone()[0])

    def test_inactive_window_and_schedule_never_capture(self):
        for hours, foreground in (("all", "Finder"), ("03:00-04:00", "微信")):
            self.call("watch_config", hours=hours)
            with patch.object(service, "WatchMenu"), patch.object(service, "datetime") as clock, \
                    patch.object(service, "frontmost_app_status") as front, \
                    patch.object(service, "_frame") as capture, \
                    patch.object(service.time, "sleep", side_effect=KeyboardInterrupt):
                clock.now.return_value = datetime(2026,12,22,12)
                front.return_value.name = foreground
                with self.assertRaises(KeyboardInterrupt):
                    service.run(self.db, Mock())
                capture.assert_not_called()
                if hours != "all":
                    front.assert_not_called()

    def test_focus_change_after_ocr_discards_frame(self):
        self.simulate_frame()
        with patch.object(service, "frontmost_window_id", side_effect=[42,43]):
            self.assertEqual(service._frame(self.db, "test", service._policy(self.db), None), ("cancelled", None))
        self.assertFalse(self.db.exists())

    def test_stale_pid_not_controlled(self):
        self.db.parent.mkdir()
        service._write(self.db, "service", {"pid": os.getpid(), "session": "stale"})
        self.assertEqual(self.call("watch_stop")["state"], "stopped")
        self.assertFalse(service._file(self.db, "policy").exists())

    @unittest.skipUnless(sys.platform == "darwin", "macOS service launcher")
    def test_detached_process_and_control_lifecycle_without_screen_access(self):
        # Substitute a child entry point so this test cannot read a real screen.
        job = service._job(self.db)
        code = """
import sys
from unittest.mock import Mock
from wsa import cli, watch_service as s
s.WatchMenu = Mock()
s.frontmost_app_status = lambda: Mock(name='Finder')
s._frame = lambda *args: sys.exit(7)
sys.exit(cli.main())
"""
        job["ProgramArguments"] = [sys.executable, "-E", "-c", code, *job["ProgramArguments"][4:]]
        self.call("watch_pause")
        with patch.object(service, "_job", return_value=job):
            try:
                first = self.call("watch_start")
                self.assertEqual(first["state"], "paused")
                self.assertEqual(self.call("watch_start")["pid"], first["pid"])
                self.assertEqual(self.call("watch_resume")["state"], "running")
                self.assertEqual(self.call("watch_pause", minutes=120)["state"], "paused")
                self.assertEqual(self.call("watch_stop")["state"], "stopped")
            finally:
                self.call("watch_stop")
        self.assertFalse(self.db.exists())
