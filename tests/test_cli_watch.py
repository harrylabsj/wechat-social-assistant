import _env_guard  # noqa: F401 - scrub inherited WSA_* before importing wsa

import contextlib
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from wsa.cli import (
    WatchLogState,
    _append_watch_log,
    _contact_hint_from_observations,
    _should_emit_watch_log,
    _watch_log_line,
    build_parser,
    cmd_watch,
    main,
)
from wsa.observations import OCRObservation
from wsa.ocr import OCRText
from wsa.settings import save_watch_interval


class WatchLogTests(unittest.TestCase):
    def test_window_ocr_prefers_right_panel_chat_title_over_chat_list_rows(self):
        observations = (
            OCRObservation(text="Q 搜索", bbox_x=0.05, bbox_y=0.96, bbox_width=0.03, bbox_height=0.02),
            OCRObservation(text="李四』", confidence=1, bbox_x=0.21, bbox_y=0.96, bbox_width=0.04, bbox_height=0.02),
            OCRObservation(text="好的，周六见", bbox_x=0.25, bbox_y=0.88, bbox_width=0.12, bbox_height=0.02),
        )

        self.assertEqual("李四", _contact_hint_from_observations(observations))

    def test_watch_uses_observed_chat_title_when_contact_is_not_given(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            db_path = root / "data" / "social.db"
            log_file = root / "data" / "watch.log"
            image_path = root / "data" / "captures" / "private-chat.png"
            args = build_parser().parse_args(
                ["--db", str(db_path), "watch", "--interval", "5", "--log-file", str(log_file)]
            )
            ocr_result = OCRText(
                "Q 搜索\n李四』\n好的，周六见",
                (
                    OCRObservation(text="Q 搜索", bbox_x=0.05, bbox_y=0.96, bbox_width=0.03, bbox_height=0.02),
                    OCRObservation(text="李四』", confidence=1, bbox_x=0.21, bbox_y=0.96, bbox_width=0.04, bbox_height=0.02),
                    OCRObservation(text="好的，周六见", bbox_x=0.25, bbox_y=0.88, bbox_width=0.12, bbox_height=0.02),
                ),
            )

            def fake_capture(path, *_args, **_kwargs):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"watch screenshot")

            with (
                patch("wsa.cli.frontmost_app_status", return_value=SimpleNamespace(name="微信", method="swift", detail="ok")),
                patch("wsa.cli.next_capture_path", return_value=image_path),
                patch("wsa.cli.capture_screenshot", side_effect=fake_capture),
                patch("wsa.ocr.direct_ocr", return_value=ocr_result),
                patch("wsa.cli.time.sleep", side_effect=KeyboardInterrupt),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(KeyboardInterrupt),
            ):
                cmd_watch(args)

            with sqlite3.connect(db_path) as conn:
                names = [row[0] for row in conn.execute("select name from people")]

        self.assertEqual(["李四"], names)

    def test_watch_parser_defaults_log_file_next_to_database(self):
        parser = build_parser()
        args = parser.parse_args(
            [
                "--db",
                "/tmp/wsa-test/social.db",
                "watch",
            ]
        )

        self.assertEqual(Path("/tmp/wsa-test/watch.log"), args.log_file)

    def test_watch_parser_defaults_to_wechat_apps(self):
        args = build_parser().parse_args(["watch"])

        self.assertEqual(["WeChat", "微信"], args.app)
        self.assertEqual("window", args.mode)
        self.assertEqual("none", args.crop_preset)

    def test_watch_parser_allows_replacing_target_apps(self):
        args = build_parser().parse_args(["watch", "--app", "Comet"])

        self.assertEqual(["Comet"], args.app)

    def test_watch_uses_saved_interval_when_not_provided(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            db_path = root / "data" / "social.db"
            log_file = root / "data" / "watch.log"
            with contextlib.redirect_stdout(io.StringIO()):
                main(["--db", str(db_path), "watch-interval", "12"])
            args = build_parser().parse_args(
                [
                    "--db",
                    str(db_path),
                    "watch",
                    "--log-file",
                    str(log_file),
                ]
            )

            with (
                patch(
                    "wsa.cli.frontmost_app_status",
                    return_value=SimpleNamespace(name="Finder", method="swift", detail="not target app"),
                ),
                patch("wsa.cli.time.sleep", side_effect=KeyboardInterrupt) as sleep,
                self.assertRaises(KeyboardInterrupt),
            ):
                cmd_watch(args)

        sleep.assert_called_once_with(12)

    def test_watch_reloads_saved_interval_between_polls(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            db_path = root / "data" / "social.db"
            log_file = root / "data" / "watch.log"
            save_watch_interval(db_path, 12)
            args = build_parser().parse_args(
                [
                    "--db",
                    str(db_path),
                    "watch",
                    "--log-file",
                    str(log_file),
                ]
            )
            slept: list[int] = []

            def fake_sleep(seconds):
                slept.append(seconds)
                if len(slept) == 1:
                    save_watch_interval(db_path, 9)
                    return None
                raise KeyboardInterrupt

            with (
                patch(
                    "wsa.cli.frontmost_app_status",
                    return_value=SimpleNamespace(name="Finder", method="swift", detail="not target app"),
                ),
                patch("wsa.cli.time.sleep", side_effect=fake_sleep),
                self.assertRaises(KeyboardInterrupt),
            ):
                cmd_watch(args)

        self.assertEqual([12, 9], slept)

    def test_stop_watch_parser_supports_dry_run_alias(self):
        parser = build_parser()
        args = parser.parse_args(["stop", "--dry-run"])

        self.assertEqual("stop", args.command)
        self.assertTrue(args.dry_run)

    def test_stop_watch_command_passes_selected_database_to_process_filter(self):
        with patch("wsa.cli.stop_watch_processes", return_value=()) as stop_watch:
            exit_code = main(["--db", "/tmp/a/social.db", "stop-watch", "--dry-run"])

        self.assertEqual(0, exit_code)
        stop_watch.assert_called_once_with(dry_run=True, db_path=Path("/tmp/a/social.db"))

    def test_watch_log_line_includes_time_app_action_and_detail(self):
        line = _watch_log_line(
            "2026-05-26T20:00:00+08:00",
            app_name="Cursor",
            action="skip",
            detail="not target app",
        )

        self.assertEqual(
            "2026-05-26T20:00:00+08:00 app=Cursor action=skip detail=not target app",
            line,
        )

    def test_append_watch_log_creates_parent_directory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "logs" / "watch.log"

            _append_watch_log(path, "first line")
            _append_watch_log(path, "second line")

            self.assertEqual("first line\nsecond line\n", path.read_text(encoding="utf-8"))

    def test_repeated_skip_logs_are_throttled_with_heartbeat(self):
        state = WatchLogState()
        emitted = [
            _should_emit_watch_log(
                state,
                action="skip",
                app_name="loginwindow",
                detail="not target app via swift",
                quiet_skip_every=3,
            )
            for _ in range(7)
        ]

        self.assertEqual([True, False, False, True, False, False, True], emitted)

    def test_capture_logs_reset_skip_throttle(self):
        state = WatchLogState()
        self.assertTrue(
            _should_emit_watch_log(
                state,
                action="skip",
                app_name="loginwindow",
                detail="not target app via swift",
                quiet_skip_every=10,
            )
        )
        self.assertFalse(
            _should_emit_watch_log(
                state,
                action="skip",
                app_name="loginwindow",
                detail="not target app via swift",
                quiet_skip_every=10,
            )
        )
        self.assertTrue(
            _should_emit_watch_log(
                state,
                action="capture",
                app_name="微信",
                detail="ok via swift",
                quiet_skip_every=10,
            )
        )
        self.assertTrue(
            _should_emit_watch_log(
                state,
                action="skip",
                app_name="loginwindow",
                detail="not target app via swift",
                quiet_skip_every=10,
            )
        )

    def test_watch_capture_log_includes_insert_status_and_signals(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            db_path = root / "data" / "social.db"
            log_file = root / "data" / "watch.log"
            image_path = root / "data" / "captures" / "fixed.png"
            args = build_parser().parse_args(
                [
                    "--db",
                    str(db_path),
                    "watch",
                    "--contact",
                    "李四",
                    "--interval",
                    "5",
                    "--log-file",
                    str(log_file),
                ]
            )

            def fake_capture(path, *_args, **_kwargs):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"watch screenshot")

            stdout = io.StringIO()
            stderr = io.StringIO()
            with (
                patch(
                    "wsa.cli.frontmost_app_status",
                    return_value=SimpleNamespace(name="微信", method="swift", detail="ok"),
                ),
                patch("wsa.cli.next_capture_path", return_value=image_path),
                patch("wsa.cli.capture_screenshot", side_effect=fake_capture),
                patch("wsa.ocr.direct_ocr", return_value="李四\n最近看到一篇文章，挺有意思。"),
                patch("wsa.cli.time.sleep", side_effect=KeyboardInterrupt),
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
                self.assertRaises(KeyboardInterrupt),
            ):
                cmd_watch(args)

            log_text = log_file.read_text(encoding="utf-8")

        self.assertIn("action=capture", log_text)
        self.assertIn("detail=inserted capture=1 contact=李四", log_text)
        self.assertIn("signals=无", log_text)
        self.assertIn(f"image={image_path}", log_text)
        self.assertIn("via swift", log_text)
        self.assertNotIn("detail=ok via swift", log_text)

    def test_watch_removes_uningested_screenshot_when_ocr_text_is_empty(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            db_path = root / "data" / "social.db"
            log_file = root / "data" / "watch.log"
            image_path = root / "data" / "captures" / "empty.png"
            args = build_parser().parse_args(
                [
                    "--db",
                    str(db_path),
                    "watch",
                    "--contact",
                    "李四",
                    "--interval",
                    "5",
                    "--log-file",
                    str(log_file),
                ]
            )

            def fake_capture(path, *_args, **_kwargs):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"empty screenshot")

            with (
                patch(
                    "wsa.cli.frontmost_app_status",
                    return_value=SimpleNamespace(name="微信", method="swift", detail="ok"),
                ),
                patch("wsa.cli.next_capture_path", return_value=image_path),
                patch("wsa.cli.capture_screenshot", side_effect=fake_capture),
                patch("wsa.ocr.direct_ocr", return_value=" \n\t\n"),
                patch("wsa.cli.time.sleep", side_effect=KeyboardInterrupt),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(KeyboardInterrupt),
            ):
                cmd_watch(args)

            log_text = log_file.read_text(encoding="utf-8")

        self.assertFalse(image_path.exists())
        self.assertIn("action=error", log_text)
        self.assertIn("empty capture text", log_text)

    def test_watch_discards_capture_when_frontmost_app_changes_during_capture(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            db_path = root / "data" / "social.db"
            log_file = root / "data" / "watch.log"
            image_path = root / "data" / "captures" / "finder.png"
            args = build_parser().parse_args(
                [
                    "--db",
                    str(db_path),
                    "watch",
                    "--interval",
                    "5",
                    "--log-file",
                    str(log_file),
                ]
            )

            def fake_capture(path, *_args, **_kwargs):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"finder window, not wechat")

            frontmost_sequence = [
                SimpleNamespace(name="微信", method="swift", detail="ok"),
                SimpleNamespace(name="访达", method="swift", detail="ok"),
            ]
            with (
                patch("wsa.cli.frontmost_app_status", side_effect=frontmost_sequence),
                patch("wsa.cli.next_capture_path", return_value=image_path),
                patch("wsa.cli.capture_screenshot", side_effect=fake_capture),
                patch("wsa.ocr.direct_ocr", return_value="名称\n修改日期\n最近使用"),
                patch("wsa.cli.time.sleep", side_effect=KeyboardInterrupt),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(KeyboardInterrupt),
            ):
                cmd_watch(args)

            log_text = log_file.read_text(encoding="utf-8")

        # The wrong-app frame is discarded before ingest and its image removed.
        self.assertFalse(image_path.exists())
        self.assertIn("action=error", log_text)
        self.assertIn("frontmost app changed during capture: 访达", log_text)
        self.assertNotIn("action=capture", log_text)


if __name__ == "__main__":
    unittest.main()
