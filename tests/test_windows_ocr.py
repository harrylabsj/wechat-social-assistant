import _env_guard  # noqa: F401

import base64
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from wsa import friend_card, ocr, windows_ocr


class WindowsOcrParseTests(unittest.TestCase):
    def test_pixel_rects_to_vision_bbox_sorted_top_to_bottom(self):
        # iw=2000, ih=1000. Top line at y_top=100 (h=40) -> vision y = 1 - 140/1000 = 0.86.
        raw = b"\n".join([
            json.dumps({"text": "微信号：abc", "x": 300, "y_top": 800, "w": 400, "h": 40, "iw": 2000, "ih": 1000}).encode(),
            json.dumps({"text": "昵称甲", "x": 200, "y_top": 100, "w": 200, "h": 40, "iw": 2000, "ih": 1000}).encode(),
            b"not json line",
            json.dumps({"text": "", "x": 0, "y_top": 0, "w": 10, "h": 10, "iw": 2000, "ih": 1000}).encode(),
            json.dumps({"text": "zero", "x": 0, "y_top": 0, "w": 10, "h": 10, "iw": 0, "ih": 1000}).encode(),
            json.dumps({"text": "nan", "x": float("nan"), "y_top": 0, "w": 10, "h": 10, "iw": 2000, "ih": 1000}).encode(),
        ])
        obs = windows_ocr.parse_windows_ocr_output(raw)
        self.assertEqual([o.text for o in obs], ["昵称甲", "微信号：abc"])
        self.assertEqual(obs[0].bbox, (0.1, 0.86, 0.1, 0.04))
        self.assertEqual(obs[1].bbox, (0.15, 0.16, 0.2, 0.04))
        self.assertEqual(obs[0].source, "windows-ocr")
        self.assertEqual([o.sequence for o in obs], [0, 1])

    def test_unicode_escape_ascii_output_and_array_input(self):
        # PowerShell ConvertTo-Json escapes non-ASCII as \uXXXX ASCII; ensure UTF-8 decoding handles it.
        ascii_line = b'{"text":"\\u5fae\\u4fe1\\u53f7","x":10,"y_top":20,"w":30,"h":10,"iw":100,"ih":200}\n'
        obs = windows_ocr.parse_windows_ocr_output(ascii_line)
        self.assertEqual(obs[0].text, "微信号")
        arr = json.dumps([{"text": "地区", "x": 0, "y_top": 0, "w": 50, "h": 20, "iw": 100, "ih": 200}]).encode()
        obs2 = windows_ocr.parse_windows_ocr_output(arr)
        self.assertEqual(obs2[0].text, "地区")
        self.assertEqual(windows_ocr.parse_windows_ocr_output(b""), ())

    def test_powershell_script_static_safety(self):
        ps = windows_ocr.POWERSHELL_SCRIPT
        self.assertEqual(ps.count("{"), ps.count("}"))
        self.assertEqual(ps.count("("), ps.count(")"))
        self.assertNotIn("Add-Type -TypeDefinition", ps)
        self.assertIn("Windows.Media.Ocr.OcrEngine", ps)
        self.assertIn("TryCreateFromUserProfileLanguages", ps)
        self.assertIn("System.WindowsRuntimeSystemExtensions, System.Runtime.WindowsRuntime", ps)
        self.assertIn("MaxImageDimension", ps)
        self.assertIn("Bgra8", ps)


class WindowsOcrRunnerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.img = self.root / "card.png"
        self.img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 200)
        self.out = json.dumps(
            {"text": "昵称", "x": 100, "y_top": 50, "w": 100, "h": 20, "iw": 1000, "ih": 500}
        ).encode("ascii") + b"\n"

    def test_invocation_argv_isolated_and_temp_script_cleaned(self):
        seen = {}

        def fake_run(argv, **kw):
            ps_path = Path(argv[argv.index("-File") + 1])
            content = ps_path.read_bytes()
            seen["bom"] = content.startswith(b"\xef\xbb\xbf")
            seen["script_text"] = content[3:].decode("utf-8")
            seen["exists_during"] = ps_path.exists()
            self.assertIs(kw.get("capture_output"), True)
            return subprocess.CompletedProcess(argv, 0, stdout=self.out, stderr=b"")

        with patch("wsa.windows_ocr.subprocess.run", side_effect=fake_run):
            obs = windows_ocr.ocr_image_observations(self.img, executable="/fake/powershell.exe", language="zh-Hans-CN")
        self.assertTrue(seen["bom"])
        self.assertTrue(seen["exists_during"])
        self.assertNotIn(str(self.img), seen["script_text"], "image path must never be interpolated into script")
        self.assertEqual(obs[0].text, "昵称")

    def test_temp_script_deleted_after_exception_and_success(self):
        dirs = []

        def fake_run(argv, **kw):
            dirs.append(Path(argv[argv.index("-File") + 1]).parent)
            return subprocess.CompletedProcess(argv, 10, stdout=b"", stderr=b"err")

        with patch("wsa.windows_ocr.powershell_executable", return_value="/fake/ps"), \
             patch("wsa.windows_ocr.subprocess.run", side_effect=fake_run):
            with self.assertRaises(ocr.CaptureError) as ctx:
                windows_ocr.ocr_image_observations(self.img)
        self.assertIn("OCR", str(ctx.exception))
        self.assertIn("语言和区域", str(ctx.exception))
        self.assertFalse(dirs[0].exists(), "temp script directory cleaned up")

    def test_rejects_symlink_bad_suffix_and_language_injection(self):
        link = self.root / "link.png"
        link.symlink_to(self.img)
        with patch("wsa.windows_ocr.subprocess.run") as run:
            with self.assertRaises(ValueError):
                windows_ocr.ocr_image_observations(link)
            with self.assertRaises(ValueError):
                windows_ocr.ocr_image_observations(self.root / "doc.txt")
            with self.assertRaises(ValueError):
                windows_ocr.ocr_image_observations(self.img, language="zh-Hans-CN; Remove-Item")
            self.assertEqual(run.call_count, 0)

    def test_exit_codes_timeout_and_env_language(self):
        cases = [(11, ocr.CaptureError), (12, ocr.CaptureError), (13, ValueError), (7, ocr.CaptureError)]
        for code, exc_type in cases:
            with patch("wsa.windows_ocr.subprocess.run", return_value=subprocess.CompletedProcess([], code, stdout=b"", stderr=b"bad")):
                with self.assertRaises(exc_type):
                    windows_ocr.ocr_image_observations(self.img, executable="/fake/ps")

        def timeout_run(*a, **kw):
            raise subprocess.TimeoutExpired(cmd="ps", timeout=1)
        with patch("wsa.windows_ocr.subprocess.run", side_effect=timeout_run):
            with self.assertRaises(ocr.CaptureError) as ctx:
                windows_ocr.ocr_image_observations(self.img, executable="/fake/ps", timeout=1)
        self.assertIn("超时", str(ctx.exception))

        with patch.dict(os.environ, {"WSA_OCR_LANGUAGE": "en-US"}), \
             patch("wsa.windows_ocr.subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=b"", stderr=b"")) as run:
            windows_ocr.ocr_image_observations(self.img, executable="/fake/ps")
            argv = run.call_args.args[0]
            self.assertIn("-Language", argv)
            self.assertEqual(argv[argv.index("-Language") + 1], "en-US")


class PlatformDispatchAndSizeTests(unittest.TestCase):
    def test_ocr_dispatch_by_platform(self):
        with patch("wsa.ocr.platform.system", return_value="Windows"), \
             patch("wsa.windows_ocr.ocr_image_observations", return_value=("ok",)) as m:
            self.assertEqual(ocr.ocr_image_observations("/tmp/a.png"), ("ok",))
            m.assert_called_once_with("/tmp/a.png")
        with patch("wsa.ocr.platform.system", return_value="Linux"):
            with self.assertRaises(ocr.CaptureError):
                ocr.ocr_image_observations("/tmp/a.png")

    def test_pure_python_image_size_headers(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        png = root / "a.png"
        png.write_bytes(b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 1440, 900) + b"\x08\x06\x00\x00\x00" + b"0" * 20)
        self.assertEqual(friend_card._image_size(png), (1440, 900))

        jpg = root / "a.jpg"
        # SOI + APP0 (len 16) + SOF0 marker + len 17 + precision 8 + H(600) + W(800)
        jpg_bytes = (b"\xff\xd8" + b"\xff\xe0\x00\x10" + b"J" * 14 +
                     b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", 600, 800) + b"\x03" + b"0" * 8)
        jpg.write_bytes(jpg_bytes)
        self.assertEqual(friend_card._image_size(jpg), (800, 600))

        bmp = root / "a.bmp"
        bmp.write_bytes(b"BM" + b"\x00" * 16 + struct.pack("<ii", 1200, 700))
        self.assertEqual(friend_card._image_size(bmp), (1200, 700))

    def test_wechat_id_internal_spaces_removed(self):
        from test_friend_card import sample_obs, obs
        rows = [r if not r.text.startswith("微信号：") else obs("微信号：q 2598346245", r.bbox_x, r.bbox_y, r.bbox_width, r.bbox_height) for r in sample_obs()]
        d = friend_card.parse_friend_profile_observations(rows)
        self.assertEqual(d["wechat_id"], "q2598346245")


class SimulatedWindowsImportTests(unittest.TestCase):
    """Run the real import_friend_card -> ocr -> windows_ocr pipeline with mocked PowerShell I/O."""

    def _run_import(self, avatar_ok=True, region="示例地区"):
        from test_friend_card import sample_obs
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        db = root / "social.db"
        img = root / "win.png"
        W, H = 2000, 1000
        png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", W, H) + b"\x08\x06\x00\x00\x00" + b"0" * 120
        img.write_bytes(png)

        rows = sample_obs(nickname="小林演示", wx="wx_win_7788", region=region)
        ps_lines = []
        for o in rows:
            x, y, w, h = o.bbox
            ps_lines.append(json.dumps({
                "text": o.text, "x": x * W, "y_top": (1 - y - h) * H,
                "w": w * W, "h": h * H, "iw": W, "ih": H,
            }, ensure_ascii=True).encode("ascii"))
        stdout_bytes = b"\n".join(ps_lines) + b"\n"
        fake_jpeg = b"\xff\xd8\xff\xe0" + b"win-avatar-bytes" * 40

        def fake_ps_run(argv, **kw):
            script_file = Path(argv[argv.index("-File") + 1])
            body = script_file.read_bytes().decode("utf-8-sig")
            if "Windows.Media.Ocr.OcrEngine" in body:
                self.assertIn("-ImagePath", argv)
                self.assertEqual(argv[argv.index("-ImagePath") + 1], str(img))
                return subprocess.CompletedProcess(argv, 0, stdout=stdout_bytes, stderr=b"")
            self.assertIn("System.Drawing", body)
            if avatar_ok:
                out_path = Path(argv[argv.index("-OutPath") + 1])
                out_path.write_bytes(fake_jpeg)
                return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")
            return subprocess.CompletedProcess(argv, 3, stdout=b"", stderr=b"out of bounds")

        with patch("wsa.ocr.platform.system", return_value="Windows"), \
             patch("wsa.friend_card.platform.system", return_value="Windows"), \
             patch("wsa.windows_ocr.powershell_executable", return_value="/fake/powershell.exe"), \
             patch("subprocess.run", side_effect=fake_ps_run):
            return friend_card.import_friend_card(
                db, image_file=str(img), confirmed=True, confirmation_text=friend_card.IMPORT_CONFIRM)

    def test_full_import_with_avatar_and_fields(self):
        r = self._run_import(avatar_ok=True)
        self.assertTrue(r["created"])
        c = r["card"]
        self.assertEqual(c["nickname"], "小林演示")
        self.assertEqual(c["wechat_id"], "wx_win_7788")
        self.assertEqual(c["region"], "示例地区")
        self.assertEqual(c["remark"], "")
        self.assertEqual(c["common_groups_count"], 3)
        self.assertEqual(c["added_date"], "2019-05-06")
        self.assertTrue(c["has_photo"])
        self.assertTrue(c["photo_data_url"].startswith("data:image/jpeg;base64,"))
        b64 = c["photo_data_url"].split(",", 1)[1]
        self.assertTrue(base64.b64decode(b64).startswith(b"\xff\xd8\xff"))

    def test_import_succeeds_without_photo_when_crop_fails(self):
        r = self._run_import(avatar_ok=False)
        self.assertTrue(r["created"])
        self.assertEqual(r["card"]["wechat_id"], "wx_win_7788")
        self.assertFalse(r["card"]["has_photo"])


if __name__ == "__main__":
    unittest.main()
