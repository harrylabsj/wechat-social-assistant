import _env_guard  # noqa: F401 - scrub inherited WSA_* before importing wsa

from pathlib import Path
import subprocess
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

from wsa.connectors import TextCapture
from wsa.observations import OCRObservation
from wsa.ocr import (
    CaptureError,
    CropRegion,
    FrontmostAppStatus,
    NoVisibleWindowError,
    ScreenPermissionError,
    WindowSwitchedError,
    capture_screenshot,
    frontmost_app_name,
    frontmost_app_status,
    frontmost_window_id,
    next_capture_path,
    ocr_image,
    accessibility_text_capture,
    _parse_ocr_output,
    parse_crop_spec,
    resolve_crop_region,
)


class GroupWindowTests(unittest.TestCase):
    def test_darwin_group_header_and_body_use_installed_helper(self):
        from wsa import ocr
        header = OCRObservation("项目群 (12)", .99, .30, .96, .10, .02, source="right-wide@0.28")
        body = OCRObservation("张三", .99, .34, .81, .05, .02, source="vision-right-body")
        with tempfile.TemporaryDirectory() as folder, patch.object(ocr.platform, "system", return_value="Darwin"), \
                patch.object(ocr, "ensure_ocr_helper", return_value=Path("/test/ocr")) as helper, \
                patch.object(ocr, "_run", return_value=subprocess.CompletedProcess([], 0, stdout="")) as run, \
                patch.object(ocr, "_parse_ocr_output", side_effect=[(header,), (body,)]):
            frame = Path(folder) / "test.png"
            self.assertEqual(ocr.ocr_group_window(frame), ("项目群", .28, (body,)))
            helper.assert_called_once_with()
            self.assertEqual([call.args[0] for call in run.call_args_list], [
                ["/test/ocr", str(frame), "header"], ["/test/ocr", str(frame), "body", "0.28", "discard"]])


class FrontmostAppTests(unittest.TestCase):
    @patch("wsa.ocr.time.sleep")
    @patch("wsa.connectors.text_connector")
    def test_accessibility_text_capture_merges_requested_frames(self, text_connector, sleep):
        connector = text_connector.return_value
        connector.read_text.side_effect = [
            TextCapture("张三\n稳定", (OCRObservation(text="张三"), OCRObservation(text="稳定"))),
            TextCapture("张三\n稳定", (OCRObservation(text="张三"), OCRObservation(text="稳定"))),
        ]

        result = accessibility_text_capture(stable_frames=2, stable_interval=0.2)

        self.assertEqual(["张三", "稳定"], [item.text for item in result.observations])
        self.assertEqual(2, result.frame_count)
        sleep.assert_called_once_with(0.2)

    def test_parse_structured_ocr_output_keeps_confidence_and_bbox(self):
        observations = _parse_ocr_output(
            '{"text":"群成员A","confidence":0.91,"bbox":{"x":0.1,"y":0.2,"width":0.3,"height":0.04},"source":"vision"}\n'
            "legacy text\n"
        )

        self.assertEqual(["群成员A", "legacy text"], [item.text for item in observations])
        self.assertEqual(0.91, observations[0].confidence)
        self.assertEqual((0.1, 0.2, 0.3, 0.04), observations[0].bbox)
        self.assertEqual("vision-legacy", observations[1].source)

    @patch("wsa.ocr.platform.system", return_value="Darwin")
    @patch("wsa.ocr.ensure_ocr_helper")
    @patch("wsa.ocr.subprocess.run")
    def test_ocr_image_remains_string_compatible_and_exposes_observations(self, run, ensure_helper, system):
        with tempfile.TemporaryDirectory() as tmpdir:
            binary = Path(tmpdir) / "macos-ocr"
            binary.write_bytes(b"helper")
            ensure_helper.return_value = binary
            run.return_value = subprocess.CompletedProcess(
                args=[str(binary), "/tmp/capture.png"],
                returncode=0,
                stdout='{"text":"项目方向","confidence":0.8,"bbox":{"x":0,"y":0,"width":0.2,"height":0.1},"source":"vision"}\n',
                stderr="",
            )

            result = ocr_image("/tmp/capture.png")

        self.assertIsInstance(result, str)
        self.assertEqual("项目方向", result)
        self.assertEqual(0.8, result.observations[0].confidence)

    @patch("wsa.ocr.platform.system", return_value="Darwin")
    @patch("wsa.ocr.ensure_frontmost_window_helper")
    @patch("wsa.ocr.subprocess.run")
    def test_frontmost_window_id_requires_a_positive_integer(self, run, ensure_helper, system):
        ensure_helper.return_value = "/tmp/frontmost-window"
        run.return_value = subprocess.CompletedProcess(
            args=["/tmp/frontmost-window"],
            returncode=0,
            stdout="4242\n",
            stderr="",
        )

        self.assertEqual(4242, frontmost_window_id())

    @patch("wsa.ocr.platform.system", return_value="Darwin")
    @patch("wsa.ocr.frontmost_window_id", return_value=4242)
    @patch("wsa.ocr.resolve_crop_region", return_value=None)
    @patch("wsa.ocr.subprocess.run")
    def test_window_capture_targets_only_the_frontmost_window(self, run, resolve_crop, window_id, system):
        run.return_value = subprocess.CompletedProcess(
            args=["screencapture"],
            returncode=0,
            stdout="",
            stderr="",
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            path = capture_screenshot(Path(tmpdir) / "capture.png", mode="window")

        self.assertTrue(path.name == "capture.png")
        self.assertEqual(
            ["screencapture", "-x", "-o", "-l", "4242", str(path)],
            run.call_args.args[0],
        )

    @patch("wsa.ocr.ensure_frontmost_helper")
    @patch("wsa.ocr.subprocess.run")
    def test_frontmost_app_status_uses_swift_helper(self, run, ensure_helper):
        ensure_helper.return_value = "/tmp/frontmost"
        run.return_value = subprocess.CompletedProcess(
            args=["/tmp/frontmost"],
            returncode=0,
            stdout="WeChat\n",
            stderr="",
        )

        status = frontmost_app_status()

        self.assertEqual(FrontmostAppStatus(name="WeChat", method="swift", detail="ok"), status)

    @patch("wsa.ocr.ensure_frontmost_helper")
    @patch("wsa.ocr.subprocess.run")
    def test_frontmost_app_status_falls_back_to_osascript(self, run, ensure_helper):
        ensure_helper.side_effect = RuntimeError("compile failed")
        run.return_value = subprocess.CompletedProcess(
            args=["osascript"],
            returncode=0,
            stdout="微信\n",
            stderr="",
        )

        status = frontmost_app_status()

        self.assertEqual("微信", status.name)
        self.assertEqual("osascript", status.method)

    @patch("wsa.ocr.platform.system", return_value="Linux")
    @patch("wsa.ocr.subprocess.run", side_effect=FileNotFoundError("osascript"))
    def test_frontmost_app_status_reports_unavailable_without_osascript(self, run, system):
        status = frontmost_app_status()

        self.assertIsNone(status.name)
        self.assertEqual("swift+osascript", status.method)
        self.assertIn("not macOS", status.detail)
        self.assertIn("osascript unavailable", status.detail)

    @patch("wsa.ocr.frontmost_app_status")
    def test_frontmost_app_name_returns_only_name(self, status):
        status.return_value = FrontmostAppStatus(name="Codex", method="swift", detail="ok")

        self.assertEqual("Codex", frontmost_app_name())

    @patch("wsa.ocr.datetime")
    def test_next_capture_path_uses_subsecond_precision(self, clock):
        local_tz = datetime.now().astimezone().tzinfo
        clock.now.side_effect = [
            datetime(2026, 5, 27, 12, 0, 0, 1000, tzinfo=local_tz),
            datetime(2026, 5, 27, 12, 0, 0, 2000, tzinfo=local_tz),
        ]

        first = next_capture_path(Path("/tmp/wsa"))
        second = next_capture_path(Path("/tmp/wsa"))

        self.assertNotEqual(first, second)
        self.assertEqual("wechat-20260527-120000-001000.png", first.name)
        self.assertEqual("wechat-20260527-120000-002000.png", second.name)

    def test_parse_crop_spec_accepts_x_y_width_height(self):
        self.assertEqual(CropRegion(x=540, y=70, width=2460, height=1770), parse_crop_spec("540,70,2460,1770"))

    def test_resolve_wechat_chat_crop_preset_adapts_to_window_ratio(self):
        from wsa import windows_capture

        def make_png(width: int, height: int, divider_x: int, header_y: int, input_y: int) -> bytes:
            rgba = bytearray([245] * (width * height * 4))
            for i in range(3, len(rgba), 4):
                rgba[i] = 255
            for y in range(height):
                for x in range(divider_x):
                    idx = (y * width + x) * 4
                    rgba[idx] = rgba[idx + 1] = rgba[idx + 2] = 230
                idx = (y * width + divider_x) * 4
                rgba[idx] = rgba[idx + 1] = rgba[idx + 2] = 200
            for x in range(divider_x + 1, width):
                idx = (header_y * width + x) * 4
                rgba[idx] = rgba[idx + 1] = rgba[idx + 2] = 210
                idx2 = (input_y * width + x) * 4
                rgba[idx2] = rgba[idx2 + 1] = rgba[idx2 + 2] = 210
            return windows_capture.encode_png_rgba(width, height, rgba)

        with tempfile.TemporaryDirectory() as tmpdir:
            for divider_x in (100, 300, 560):
                p = Path(tmpdir) / f"wechat-{divider_x}.png"
                p.write_bytes(make_png(1000, 700, divider_x, 60, 590))
                region = resolve_crop_region(p, crop_preset="wechat-chat")
                self.assertIsNotNone(region)
                self.assertIn(region.x, (divider_x + 1, divider_x + 2))
                self.assertEqual(region.width, 1000 - region.x)
                self.assertIn(region.height, (590, 591))
            missing = Path(tmpdir) / "missing.png"
            with self.assertRaises(CaptureError):
                resolve_crop_region(missing, crop_preset="wechat-chat")


    @patch("wsa.ocr.platform.system", return_value="Darwin")
    @patch("wsa.ocr.ensure_frontmost_window_helper", return_value=Path("/tmp/frontmost_window"))
    @patch("wsa.ocr.subprocess.run")
    def test_frontmost_window_id_classifies_no_visible_window_and_switch(self, run, helper, system):
        run.return_value = subprocess.CompletedProcess(
            ["/tmp/frontmost_window"], 2, "", "frontmost application has no visible window\n"
        )
        with self.assertRaises(NoVisibleWindowError) as ctx:
            frontmost_window_id()
        self.assertEqual(ctx.exception.stage, "window_lookup")
        self.assertEqual(ctx.exception.code, "no_visible_window")

        run.return_value = subprocess.CompletedProcess(
            ["/tmp/frontmost_window"], 3, "", "请切换到微信聊天窗口，再开始采集。\n"
        )
        with self.assertRaises(WindowSwitchedError) as ctx:
            frontmost_window_id()
        self.assertEqual(ctx.exception.stage, "window_lookup")
        self.assertEqual(ctx.exception.code, "window_switched")

    @patch("wsa.ocr.frontmost_window_id")
    @patch("wsa.connectors.capture_connector")
    def test_capture_screenshot_distinguishes_mid_capture_window_loss_from_real_error(self, connector_fn, window_id):
        connector = connector_fn.return_value
        connector.capture.side_effect = CaptureError("screencapture failed", stage="capture", code="screencapture_failed")
        window_id.side_effect = [42, NoVisibleWindowError()]
        with self.assertRaises(NoVisibleWindowError):
            capture_screenshot(Path("/tmp/out.png"), mode="window", window_id=42)

        window_id.side_effect = [42, 42]
        with self.assertRaises(CaptureError) as ctx:
            capture_screenshot(Path("/tmp/out.png"), mode="window", window_id=42)
        self.assertNotIsInstance(ctx.exception, (NoVisibleWindowError, WindowSwitchedError))
        self.assertEqual(ctx.exception.stage, "capture")

        connector.capture.side_effect = ScreenPermissionError()
        window_id.side_effect = [42]
        with self.assertRaises(ScreenPermissionError) as ctx:
            capture_screenshot(Path("/tmp/out.png"), mode="window", window_id=42)
        self.assertEqual(ctx.exception.stage, "permission")
        self.assertEqual(ctx.exception.code, "screen_permission_denied")


if __name__ == "__main__":
    unittest.main()
