import _env_guard  # noqa: F401

import os
from datetime import datetime
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

from wsa import cli, mcp_server, watch_service as service
from wsa.ocr import CaptureError, NoVisibleWindowError, ScreenPermissionError, WindowSwitchedError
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

    def test_capture_scopes_default_on_and_persist_independently(self):
        def scopes():
            state = service.status(self.db)
            return state["capture_group_friends"], state["capture_friend_cards"]

        self.assertEqual(scopes(), (True, True))
        self.call("watch_config", capture_group_friends=False)
        self.assertEqual(scopes(), (False, True))
        self.call("watch_config", capture_friend_cards=False)
        self.assertEqual(scopes(), (False, False))
        self.call("watch_config", capture_group_friends=True)
        self.assertEqual(scopes(), (True, False))
        self.call("watch_config", capture_friend_cards=True)
        self.assertEqual(scopes(), (True, True))

    def test_status_distinguishes_writes_duplicates_and_saved_frames(self):
        self.db.parent.mkdir()
        info = dict(session="synthetic", inserted=0, duplicates=0, filtered=0, saved_frames=8, ocr_pending=1)
        log = Mock()
        with patch.object(service, "_live", return_value=info):
            def diagnosis():
                return service.status(self.db)["diagnosis"]

            self.assertEqual(diagnosis()["code"], "ocr_pending")
            self.assertIsNone(diagnosis()["last_text_insert_at"])
            info["ocr_pending"] = 0
            for event in ("inserted", "group:3:2", "duplicates", "group:0:1", "card_created", "card_updated"):
                service._report(self.db, info, log, event)
            before = diagnosis()
            self.assertEqual(before["last_text_source"], "group")
            self.assertEqual((before["private_inserted"], before["private_duplicates"]), (1, 1))
            self.assertEqual((before["group_inserted"], before["group_duplicates"]), (3, 3))
            self.assertEqual((info["inserted"], info["duplicates"]), (2, 2))
            with patch.object(service, "now_iso", return_value="later"):
                service._report(self.db, info, log, "card_unchanged")
                service._report(self.db, info, log, "filtered:background_app")
            after = diagnosis()
            self.assertEqual(after["code"], "background_app")
            self.assertEqual(after["last_event_at"], "later")
            for key in ("last_text_insert_at", "last_card_write_at"):
                self.assertTrue(before[key])
                self.assertEqual(after[key], before[key])

    def test_group_ocr_error_requires_group_evidence_before_recovery(self):
        self.db.parent.mkdir()
        info = dict(errors=0, inserted=0, duplicates=0, filtered=0)
        log = Mock()
        with patch.object(service, "_allowed", return_value=True), \
             patch("wsa.group_friends.load_known_friends", return_value={"张三": "张三"}), \
             patch("wsa.ocr.ocr_group_window", side_effect=service.CaptureError("private detail")):
            with self.assertRaises(service.CaptureError) as error:
                service._try_ingest_group_friends(self.db, "test", {}, self.root / "frame.png")
        service._record_error(self.db, info, log, error.exception, stage="ocr")
        self.assertEqual(info["last_error_stage"], "group_ocr")
        service._mark_recovered(self.db, info, log, "saved")
        for event in ("filtered:background_app", "filtered:group", "inserted", "card_created"):
            service._report(self.db, info, log, event)
            self.assertEqual(service._diagnosis("running", info)["code"], "error_unconfirmed")
        self.assertEqual(service._diagnosis("paused", info)["code"], "paused")
        self.assertNotIn("recovered_at", info)
        service._record_error(self.db, info, log, service.ScreenPermissionError("private detail"), stage="capture")
        service._mark_recovered(self.db, info, log, "saved")
        self.assertEqual(list(service._diagnosis("running", info)["unresolved_stages"]), ["group_ocr"])
        service._report(self.db, info, log, "group:0:1")
        self.assertTrue(info["recovered_at"])
        self.assertEqual(service._diagnosis("running", info)["code"], "duplicates")
        self.assertNotIn("private detail", str(info) + str(log.call_args_list))

    def test_card_failure_is_not_cleared_by_saved_frame_or_private_chat(self):
        self.db.parent.mkdir()
        log = Mock()
        info = dict(errors=0, inserted=0)
        with patch.object(service, "_allowed", return_value=True), \
             patch("wsa.friend_card.import_friend_card", side_effect=service.CaptureError("private detail")):
            with self.assertRaises(service.CaptureError) as error:
                service._try_ingest_friend_card(self.db, "test", {}, self.root / "frame.png")
        service._record_error(self.db, info, log, error.exception, stage="ocr")
        self.assertEqual(info["last_error_stage"], "card_ocr")
        service._mark_recovered(self.db, info, log, "saved")
        service._report(self.db, info, log, "inserted")
        self.assertEqual(info["consecutive_errors"], 0)
        self.assertEqual(service._diagnosis("running", info)["code"], "error_unconfirmed")
        service._report(self.db, info, log, "card_unchanged")
        self.assertEqual(info["consecutive_errors"], 0)
        self.assertIsNone(service._diagnosis("running", info)["last_card_write_at"])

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
        status = service.status(self.db)
        self.assertEqual(status["today"]["conversations"], 1)
        self.assertEqual(status["today"]["fragments"], 1)
        self.assertEqual((status["saved_frames"], status["inserted"], status["ocr_pending"]), (0,1,0))

    def test_stopped_daily_receipts_and_session_counters(self):
        from datetime import timedelta
        from wsa import frame_archive, store
        self.db.parent.mkdir()
        store.init_db(self.db, upgrade=True)
        frame = self.root/"sample.png"
        frame.write_bytes(b"fixture")
        now = datetime.now().astimezone()
        frame_archive.save(self.db,frame,now-timedelta(days=1))
        frame_archive.save(self.db,frame,now)
        before = self.db.read_bytes()
        status = service.status(self.db)
        self.assertEqual(status["counter_scope"], "today")
        self.assertEqual(status["diagnosis"]["code"], "stopped")
        self.assertTrue(status["diagnosis"]["summary"])
        self.assertEqual((status["saved_frames"],status["inserted"],status["ocr_pending"]),(1,0,0))
        with patch.object(service,"_live",return_value=dict(session="demo",saved_frames=0,inserted=0,ocr_pending=2)):
            live = service.status(self.db)
        self.assertEqual(live["counter_scope"], "session")
        self.assertEqual((live["saved_frames"],live["today"]["saved_frames"],live["today"]["ocr_pending"]),(0,1,2))
        self.assertEqual(before,self.db.read_bytes())
        with patch.object(frame_archive,"_open",side_effect=OSError):
            self.assertIsNone(service.status(self.db)["today"]["saved_frames"])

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

    def test_no_visible_window_and_window_switched_skip_without_errors(self):
        self.call("watch_config", keep_images=True)
        policy = service._policy(self.db)
        with patch.object(service, "frontmost_window_id", side_effect=NoVisibleWindowError()), \
                patch.object(service, "capture_screenshot") as cap:
            self.assertEqual(service._save_window(self.db, "test", policy), "filtered:no_visible_window")
            cap.assert_not_called()

        with patch.object(service, "frontmost_window_id", side_effect=WindowSwitchedError()), \
                patch.object(service, "capture_screenshot") as cap:
            self.assertEqual(service._save_window(self.db, "test", policy), "filtered:window_switched")
            cap.assert_not_called()

        self.call("watch_config", keep_images=False)
        policy = service._policy(self.db)
        with patch.object(service, "frontmost_window_id", side_effect=NoVisibleWindowError()), \
                patch.object(service, "capture_screenshot") as cap:
            self.assertEqual(service._frame(self.db, "test", policy, None), ("filtered:no_visible_window", None))
            cap.assert_not_called()

    def test_run_pauses_capture_on_no_visible_window_and_resumes_when_visible(self):
        self.call("watch_config", interval_seconds=5, keep_images=True)
        log = Mock()
        menu = Mock()
        clock = {"t": 0.0}
        saves = iter(["filtered:no_visible_window", (self.root / "f.png", None, "2026-12-24T18:00:00+08:00", None)])

        def fake_sleep(_delay):
            clock["t"] += 6.0
            if clock["t"] >= 12.0:
                raise KeyboardInterrupt

        front = Mock()
        front.name = "WeChat"
        with patch.object(service, "WatchMenu", return_value=menu), \
                patch.object(service, "frontmost_app_status", return_value=front), \
                patch.object(service, "_save_window", side_effect=lambda *a: next(saves)), \
                patch.object(service.time, "monotonic", side_effect=lambda: clock["t"]), \
                patch.object(service.time, "sleep", side_effect=fake_sleep), \
                patch.object(service, "_write") as write_mock:
            with self.assertRaises(KeyboardInterrupt):
                service.run(self.db, log)

        snapshots = [call.args[2] for call in write_mock.call_args_list if call.args[1] == "service"]
        final = snapshots[-1]
        self.assertEqual(final["errors"], 0)
        self.assertEqual(final["skip_reasons"].get("no_visible_window"), 1)
        self.assertEqual(final["saved_frames"], 1)
        self.assertNotIn(("error",), [c.args for c in menu.update.call_args_list])

    def test_real_capture_error_backs_off_logs_stage_and_records_recovery(self):
        self.call("watch_config", interval_seconds=5, keep_images=False)
        log = Mock()
        menu = Mock()
        # Tick 1 (t=0): real error -> backoff=5s (backoff_until=5.0)
        # Tick 2 (t=2): inside backoff -> _frame NOT called
        # Tick 3 (t=6): after backoff -> _frame succeeds -> recovered_at recorded
        clock = {"t": 0.0, "step": 0}
        frame_calls = []

        def fake_frame(*args):
            frame_calls.append(len(frame_calls))
            if len(frame_calls) == 1:
                raise ScreenPermissionError("Screen Recording permission not granted")
            return "inserted", ("win", b"hash")

        def fake_sleep(_delay):
            clock["step"] += 1
            if clock["step"] == 1:
                clock["t"] = 2.0
            elif clock["step"] == 2:
                clock["t"] = 6.0
            else:
                raise KeyboardInterrupt

        front = Mock()
        front.name = "WeChat"
        with patch.object(service, "WatchMenu", return_value=menu), \
                patch.object(service, "frontmost_app_status", return_value=front), \
                patch.object(service, "_frame", side_effect=fake_frame), \
                patch.object(service.time, "monotonic", side_effect=lambda: clock["t"]), \
                patch.object(service.time, "sleep", side_effect=fake_sleep), \
                patch.object(service, "_write") as write_mock:
            with self.assertRaises(KeyboardInterrupt):
                service.run(self.db, log)

        self.assertEqual(len(frame_calls), 2)
        snapshots = [call.args[2].copy() for call in write_mock.call_args_list if call.args[1] == "service"]
        final = snapshots[-1]
        self.assertEqual(final["errors"], 1)
        self.assertEqual(final["consecutive_errors"], 0)
        self.assertEqual(final["last_error_stage"], "permission")
        self.assertEqual(final["last_error_reason"], "screen_permission_denied")
        self.assertTrue(final["last_error_at"])
        self.assertTrue(final["recovered_at"])
        self.assertIsNone(final["backoff_until"])
        log_events = [(c.args[0], c.args[1]) for c in log.call_args_list]
        self.assertTrue(any(act == "error" and "stage=permission" in msg and "reason=screen_permission_denied" in msg and "backoff=5s" in msg for act, msg in log_events))
        self.assertTrue(any(act == "recovered" and "after=1" in msg for act, msg in log_events))

    def test_friend_profile_page_auto_imports_when_chat_header_missing(self):
        ocr = self.simulate_frame()
        policy = service._policy(self.db)

        def skip_missing_divider(_frame, *, on_skip, retain):
            on_skip("missing_divider")
            return None

        ocr.side_effect = skip_missing_divider
        with patch("wsa.friend_card.import_friend_card", return_value={"created": True, "updated": False}) as imp:
            result, key = service._frame(self.db, "test", policy, None)
            self.assertEqual(result, "card_created")
            self.assertIsNotNone(key)
            imp.assert_called_once()
            self.assertIsInstance(imp.call_args.kwargs["image_file"], str)

        with patch("wsa.friend_card.import_friend_card", return_value={"created": False, "updated": False}):
            result2, _ = service._frame(self.db, "test", policy, None)
            self.assertEqual(result2, "card_unchanged")

        # Non-friend-card pages fall back cleanly to filtered:missing_divider.
        with patch("wsa.friend_card.import_friend_card", side_effect=ValueError("not a friend card")):
            result3, _ = service._frame(self.db, "test", policy, None)
            self.assertEqual(result3, "filtered:missing_divider")
