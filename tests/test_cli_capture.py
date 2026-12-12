import _env_guard  # noqa: F401 - scrub inherited WSA_* before importing wsa

import contextlib
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from wsa.cli import main
from wsa.ocr import CaptureError
from wsa.observations import OCRObservation


class CaptureCommandTests(unittest.TestCase):
    def test_accessibility_capture_ingests_structured_text_without_screenshot(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            db_path = root / "data" / "social.db"
            stdout = io.StringIO()
            text_capture = SimpleNamespace(
                text="张三\n明天一起吃饭吗？",
                observations=(
                    OCRObservation(text="张三", confidence=1.0, source="accessibility", sequence=0),
                    OCRObservation(text="明天一起吃饭吗？", confidence=1.0, source="accessibility", sequence=1),
                ),
            )
            with (
                patch("wsa.cli.accessibility_text_capture", return_value=text_capture),
                patch("wsa.cli.capture_screenshot") as capture_screenshot,
                contextlib.redirect_stdout(stdout),
            ):
                exit_code = main(
                    ["--db", str(db_path), "capture", "--mode", "accessibility", "--contact", "张三"]
                )

            with contextlib.closing(sqlite3.connect(db_path)) as conn:
                stored = conn.execute(
                    "select source, image_path from captures"
                ).fetchone()
                observations = conn.execute(
                    "select text, source, confidence from ocr_observations order by sequence"
                ).fetchall()

        self.assertEqual(0, exit_code)
        self.assertFalse(capture_screenshot.called)
        self.assertEqual(("accessibility", None), stored)
        self.assertEqual(
            [("张三", "accessibility", 1.0), ("明天一起吃饭吗？", "accessibility", 1.0)],
            observations,
        )
        self.assertIn("connector=accessibility", stdout.getvalue())

    def test_accessibility_capture_falls_back_to_window_ocr(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            db_path = root / "data" / "social.db"
            image_path = root / "data" / "captures" / "fallback.png"

            def fake_capture(path, *_args, **_kwargs):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"fallback screenshot")

            stdout = io.StringIO()
            with (
                patch("wsa.cli.next_capture_path", return_value=image_path),
                patch("wsa.cli.accessibility_text_capture", side_effect=CaptureError("AX unavailable")),
                patch("wsa.cli.capture_screenshot", side_effect=fake_capture),
                patch("wsa.cli.ocr_image", return_value="张三\nOCR 兜底文本"),
                contextlib.redirect_stdout(stdout),
            ):
                exit_code = main(
                    ["--db", str(db_path), "capture", "--mode", "accessibility", "--contact", "张三"]
                )

            with contextlib.closing(sqlite3.connect(db_path)) as conn:
                stored = conn.execute("select source, image_path from captures").fetchone()

        self.assertEqual(0, exit_code)
        self.assertEqual(("ocr-fallback", str(image_path)), stored)
        self.assertIn("connector=accessibility->ocr-fallback", stdout.getvalue())

    def test_capture_prints_person_and_chinese_signal_labels(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            db_path = root / "data" / "social.db"
            image_path = root / "data" / "captures" / "fixed.png"

            stdout = io.StringIO()
            with (
                patch("wsa.cli.next_capture_path", return_value=image_path),
                patch("wsa.cli.capture_screenshot"),
                patch(
                    "wsa.cli.ocr_image",
                    return_value="王志平\n智能客服项目本周推出还有哪些工作？我还需要提供哪些？",
                ),
                contextlib.redirect_stdout(stdout),
            ):
                exit_code = main(
                    [
                        "--db",
                        str(db_path),
                        "capture",
                        "--contact",
                        "王志平",
                        "--mode",
                        "screen",
                    ]
                )

        output = stdout.getvalue()
        self.assertEqual(0, exit_code)
        self.assertIn("contact=王志平", output)
        self.assertIn("person=1", output)
        self.assertIn("signals=项目/合作,问题", output)
        self.assertNotIn("signals=project,question", output)

    def test_capture_observation_does_not_claim_a_new_interaction(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            db_path = root / "data" / "social.db"
            image_path = root / "data" / "captures" / "observed.png"

            with (
                patch("wsa.cli.next_capture_path", return_value=image_path),
                patch("wsa.cli.capture_screenshot"),
                patch("wsa.cli.ocr_image", return_value="王五\n这是一段被观察到的旧聊天。"),
                patch("wsa.cli.now_iso", return_value="2026-05-27T10:00:00+08:00"),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(
                    0,
                    main(["--db", str(db_path), "capture", "--contact", "王五"]),
                )

            with contextlib.closing(sqlite3.connect(db_path)) as conn:
                interaction = conn.execute(
                    "select last_interaction_at from people where name = '王五'"
                ).fetchone()[0]

        self.assertIsNone(interaction)

    def test_capture_removes_new_image_when_ocr_text_is_duplicate(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            db_path = root / "data" / "social.db"
            first_image = root / "data" / "captures" / "first.png"
            second_image = root / "data" / "captures" / "second.png"

            def fake_capture(path, *_args, **_kwargs):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"duplicate screenshot")

            stdout = io.StringIO()
            with (
                patch("wsa.cli.next_capture_path", side_effect=[first_image, second_image]),
                patch("wsa.cli.capture_screenshot", side_effect=fake_capture),
                patch("wsa.cli.ocr_image", return_value="李四\n最近看到一篇文章，挺有意思。"),
                contextlib.redirect_stdout(stdout),
            ):
                first_exit = main(["--db", str(db_path), "capture", "--contact", "李四"])
                second_exit = main(["--db", str(db_path), "capture", "--contact", "李四"])

            output = stdout.getvalue()
            self.assertEqual(0, first_exit)
            self.assertEqual(0, second_exit)
            self.assertTrue(first_image.exists())
            self.assertFalse(second_image.exists())
            self.assertIn("inserted capture=", output)
            self.assertIn("duplicate capture=", output)
            self.assertIn(f"duplicate_image_removed={second_image}", output)

    def test_capture_attaches_image_when_duplicate_manual_record_has_no_image(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            db_path = root / "data" / "social.db"
            image_path = root / "data" / "captures" / "manual-duplicate.png"

            with patch("wsa.cli.now_iso", return_value="2026-05-27T09:59:30+08:00"), \
                    contextlib.redirect_stdout(io.StringIO()):
                main(
                    [
                        "--db",
                        str(db_path),
                        "ingest",
                        "--contact",
                        "李四",
                        "--text",
                        "最近看到一篇文章，挺有意思。",
                        "--source",
                        "manual",
                    ]
                )

            def fake_capture(path, *_args, **_kwargs):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"manual duplicate screenshot")

            stdout = io.StringIO()
            with (
                patch("wsa.cli.next_capture_path", return_value=image_path),
                patch("wsa.cli.capture_screenshot", side_effect=fake_capture),
                patch("wsa.cli.ocr_image", return_value="李四\n最近看到一篇文章，挺有意思。"),
                patch("wsa.cli.now_iso", return_value="2026-05-27T10:00:00+08:00"),
                contextlib.redirect_stdout(stdout),
            ):
                exit_code = main(["--db", str(db_path), "capture", "--contact", "李四", "--source", "ocr"])

            output = stdout.getvalue()
            with contextlib.closing(sqlite3.connect(db_path)) as conn:
                stored = conn.execute("select image_path, source, captured_at from captures").fetchone()

            self.assertEqual(0, exit_code)
            self.assertTrue(image_path.exists())
            self.assertEqual(str(image_path), stored[0])
            self.assertEqual("ocr", stored[1])
            self.assertEqual("2026-05-27T10:00:00+08:00", stored[2])
            self.assertIn("duplicate capture=", output)
            self.assertIn(f"image_attached={image_path}", output)
            self.assertNotIn("duplicate_image_removed=", output)

    def test_manual_capture_keeps_screenshot_when_ocr_text_is_empty(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            db_path = root / "data" / "social.db"
            image_path = root / "data" / "captures" / "empty.png"

            def fake_capture(path, *_args, **_kwargs):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"empty screenshot")

            stderr = io.StringIO()
            with (
                patch("wsa.cli.next_capture_path", return_value=image_path),
                patch("wsa.cli.capture_screenshot", side_effect=fake_capture),
                patch("wsa.cli.ocr_image", return_value=" \n\t\n"),
                contextlib.redirect_stderr(stderr),
            ):
                exit_code = main(["--db", str(db_path), "capture", "--contact", "李四"])
            image_exists_after_capture = image_path.exists()

        self.assertEqual(2, exit_code)
        self.assertTrue(image_exists_after_capture)
        self.assertIn("ingest error: empty capture text", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
