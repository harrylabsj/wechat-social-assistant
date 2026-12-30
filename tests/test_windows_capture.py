import _env_guard  # noqa: F401

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from wsa import autostart, connectors, ocr, watch_service, windows_capture
from wsa.observations import OCRObservation


def _make_wechat_window_png(width: int = 800, height: int = 600, divider_x: int = 240, header_y: int = 60) -> bytes:
    """Synthesize a clean WeChat-like 2-pane RGBA PNG with a vertical divider and header bar."""
    rgba = bytearray([245] * (width * height * 4))
    for i in range(3, len(rgba), 4):
        rgba[i] = 255
    for y in range(height):
        for x in range(divider_x):
            idx = (y * width + x) * 4
            rgba[idx] = rgba[idx + 1] = rgba[idx + 2] = 230
        # Crisp divider line at divider_x
        idx = (y * width + divider_x) * 4
        rgba[idx] = rgba[idx + 1] = rgba[idx + 2] = 200
    for y in range(header_y):
        for x in range(divider_x + 1, width):
            idx = (y * width + x) * 4
            rgba[idx] = rgba[idx + 1] = rgba[idx + 2] = 250
    for x in range(divider_x + 1, width):
        idx = (header_y * width + x) * 4
        rgba[idx] = rgba[idx + 1] = rgba[idx + 2] = 210
        start = ((height - 70) * width + x) * 4
        rgba[start:start + 3] = bytes([210] * 3)
    return windows_capture.encode_png_rgba(width, height, rgba)


class WindowsCaptureTests(unittest.TestCase):
    def test_png_codec_crop_and_chat_pane_detection(self):
        raw = _make_wechat_window_png(800, 600, divider_x=240, header_y=60)
        w, h, rgba = windows_capture.decode_png_rgba(raw)
        self.assertEqual((w, h), (800, 600))

        pane = windows_capture.detect_chat_pane(w, h, rgba)
        self.assertIsNotNone(pane)
        left, top, pw, ph = pane
        self.assertEqual(top, 0)
        self.assertIn(left, (241, 242))
        self.assertEqual(pw, 800 - left)
        self.assertIn(ph, (60, 61))

        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "win.png"
            p.write_bytes(raw)
            self.assertEqual(windows_capture.png_image_size(p), (800, 600))
            windows_capture.crop_png_file(p, 242, 61, 558, 470)
            self.assertEqual(windows_capture.png_image_size(p), (558, 470))

    def test_direct_ocr_windows_validates_private_chat_and_rejects_group(self):
        from wsa import windows_ocr
        raw = _make_wechat_window_png(800, 600, divider_x=240, header_y=60)
        with TemporaryDirectory() as tmp:
            img = Path(tmp) / "frame.png"
            img.write_bytes(raw)

            # Use real parse_windows_ocr_batch_output / parse_windows_ocr_output contract (confidence=None).
            batch_calls = []
            def fake_win_batch(paths):
                batch_calls.append(sorted(paths.keys()))
                lines = [
                    f'{{"key":"{k}","text":"张三","x":10,"y_top":10,"w":60,"h":20,"iw":500,"ih":80}}'
                    for k in paths
                ]
                return windows_ocr.parse_windows_ocr_batch_output("\n".join(lines), list(paths.keys()))

            def fake_win_body(path):
                return windows_ocr.parse_windows_ocr_output(
                    '{"text":"明天上午发你方案","x":60,"y_top":200,"w":200,"h":30,"iw":500,"ih":500}'
                )

            with patch("wsa.ocr.platform.system", return_value="Windows"), \
                    patch("wsa.windows_ocr.ocr_batch_observations", side_effect=fake_win_batch), \
                    patch("wsa.windows_ocr.ocr_image_observations", side_effect=fake_win_body):
                text = ocr.direct_ocr(img, retain=False)
                self.assertIsNotNone(text)
                self.assertIn("张三", str(text))
                self.assertIn("明天上午发你方案", str(text))
                # First 4 header passes run in a single batched PowerShell call.
                self.assertEqual(len(batch_calls), 1)
                self.assertEqual(batch_calls[0], ["focus", "title", "wide", "zoom"])

                # crop_only mode crops in place and returns valid header tuple.
                header = ocr.direct_ocr(img, crop_only=True)
                self.assertIsNotNone(header)
                title, _, left_norm, scale = header
                self.assertEqual(title.text, "张三")
                self.assertAlmostEqual(left_norm, 242 / 800, places=2)
                self.assertTrue(0.68 <= scale <= 0.87)

            # Group header is rejected before body OCR.
            img.write_bytes(raw)
            reasons = []
            def fake_group_batch(paths):
                lines = [
                    f'{{"key":"{k}","text":"项目群(12)","x":10,"y_top":10,"w":100,"h":20,"iw":500,"ih":80}}'
                    for k in paths
                ]
                return windows_ocr.parse_windows_ocr_batch_output("\n".join(lines), list(paths.keys()))

            def forbid_body(_path):
                raise AssertionError("body OCR must not run for group chats")

            with patch("wsa.ocr.platform.system", return_value="Windows"), \
                    patch("wsa.windows_ocr.ocr_batch_observations", side_effect=fake_group_batch), \
                    patch("wsa.windows_ocr.ocr_image_observations", side_effect=forbid_body):
                self.assertIsNone(ocr.direct_ocr(img, on_skip=reasons.append))
                self.assertEqual(reasons, ["group"])

    def test_windows_retention_and_frame_archive_without_os_getuid(self):
        import os as _os
        from wsa import frame_archive, retention
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            cap = root / "wechat-20261225-120000-000001.png"
            cap.write_bytes(b"png")
            frm = root / "frame-20261225-120000-000001-deadbeef.png"
            frm.write_bytes(b"png")
            with patch.object(_os, "getuid", None, create=True):
                self.assertIsNotNone(retention._identity(cap))
                self.assertIsNotNone(frame_archive.identity(frm))

    def test_windows_connector_and_frontmost_routing(self):
        with patch("wsa.connectors.platform.system", return_value="Windows"), \
                patch("wsa.ocr.platform.system", return_value="Windows"):
            conn = connectors.capture_connector("window")
            self.assertEqual(conn.name, "windows-window-capture")
            self.assertTrue(conn.status().available)
            self.assertEqual([s.name for s in connectors.connector_statuses()],
                             ["windows-window-capture", "windows-screen-capture"])

            with patch("wsa.windows_capture.frontmost_window_id", return_value=12345):
                self.assertEqual(ocr.frontmost_window_id(), 12345)

            with patch("wsa.windows_capture._is_screen_locked", return_value=True):
                self.assertEqual(windows_capture.frontmost_app_status().name, "screensaver")

    def test_windows_process_name_matching(self):
        self.assertTrue(windows_capture._matches_allowed_app("WeChat.exe"))
        self.assertTrue(windows_capture._matches_allowed_app("Weixin.exe"))
        self.assertTrue(windows_capture._matches_allowed_app("Weixin.exe", ("微信", "WeChat")))
        self.assertFalse(windows_capture._matches_allowed_app("explorer.exe"))

    def test_windows_watch_service_start_uses_detached_no_window_flags(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "social.db"
            fake_proc = Mock(pid=4321)
            fake_proc.poll.return_value = None
            with patch.object(sys, "platform", "win32"), \
                    patch.object(watch_service, "_live", side_effect=[{"pid": 4321}]), \
                    patch.object(watch_service.subprocess, "Popen", return_value=fake_proc) as popen:
                watch_service._start(db)
            kwargs = popen.call_args.kwargs
            self.assertIn("creationflags", kwargs)
            self.assertNotIn("umask", kwargs)
            self.assertNotIn("start_new_session", kwargs)

    def test_windows_autostart_command_parses_db_path(self):
        db = Path("C:/Users/test/AppData/Local/wechat-social-assistant/workbuddy/social.db")
        cmd = autostart._windows_command(db)
        with patch.object(autostart, "_read_windows_run", return_value=cmd):
            self.assertEqual(autostart.windows_login_db(), db)


if __name__ == "__main__":
    unittest.main()
