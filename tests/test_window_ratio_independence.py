import _env_guard  # noqa: F401

from datetime import datetime
from pathlib import Path
import platform
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

from wsa import bubble_pixels, direct, layout, ocr, timeline, windows_capture
from wsa.observations import OCRObservation


def _make_wechat_png(
    width: int,
    height: int,
    *,
    dividers: tuple[int, ...] = (240,),
    header_y: int = 60,
    input_y: int | None = None,
    bubbles: tuple[tuple[int, int, int, int, str], ...] = (),
) -> bytes:
    """Synthesize a WeChat-like RGBA PNG with configurable vertical dividers and bubbles."""
    rgba = bytearray([250] * (width * height * 4))
    for i in range(3, len(rgba), 4):
        rgba[i] = 255
    chat_left = (dividers[-1] + 1) if dividers else 0
    # Paint sidebar region slightly darker gray
    for y in range(height):
        for x in range(chat_left):
            idx = (y * width + x) * 4
            rgba[idx] = rgba[idx + 1] = rgba[idx + 2] = 232
        for dx in dividers:
            if 0 < dx < width:
                idx = (y * width + dx) * 4
                rgba[idx] = rgba[idx + 1] = rgba[idx + 2] = 195
    # Paint chat header divider across the chat pane
    if header_y > 0:
        for x in range(chat_left, width):
            idx = (header_y * width + x) * 4
            rgba[idx] = rgba[idx + 1] = rgba[idx + 2] = 205
    # Paint optional input-box divider across the chat pane
    if input_y is not None:
        for x in range(chat_left, width):
            idx = (input_y * width + x) * 4
            rgba[idx] = rgba[idx + 1] = rgba[idx + 2] = 205
    # Paint optional green/gray bubbles
    for x0, x1, y0, y1, kind in bubbles:
        for y in range(max(0, y0), min(height, y1)):
            for x in range(max(0, x0), min(width, x1)):
                idx = (y * width + x) * 4
                if kind == "green":
                    rgba[idx], rgba[idx + 1], rgba[idx + 2] = 176, 240, 167
                else:
                    rgba[idx], rgba[idx + 1], rgba[idx + 2] = 238, 238, 240
    return windows_capture.encode_png_rgba(width, height, rgba)


class WindowRatioIndependenceTests(unittest.TestCase):
    def test_chat_preset_never_returns_or_leaves_uncropped_capture(self):
        raw = _make_wechat_png(1000, 700, dividers=(105, 340, 650), input_y=600)
        def capture(args, **kwargs):
            Path(args[-1]).write_bytes(raw)
            return subprocess.CompletedProcess(args, 0)
        with TemporaryDirectory() as tmp, patch.object(ocr, "_run", side_effect=capture):
            target = Path(tmp) / "target.png"
            target.write_bytes(b"previous")
            with self.assertRaises(ocr.CaptureError):
                ocr._capture_screenshot_legacy(target, mode="window", window_id=123, crop_preset="wechat-chat")
            self.assertEqual(target.read_bytes(), b"previous")
            self.assertEqual(list(Path(tmp).iterdir()), [target])

    def test_crop_keeps_only_the_chat_marker(self):
        from wsa import connectors
        raw = _make_wechat_png(1000, 700, dividers=(150,), input_y=460, bubbles=(
            (4, 80, 130, 160, "green"), (500, 650, 530, 590, "green"),
            (550, 600, 180, 212, "green"),
        ))
        def capture(path, *args):
            path.write_bytes(raw)
            return path

        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "chat.png"
            request = connectors.CaptureRequest(target, window_id=123, crop_preset="wechat-chat")
            for backend, func in [(connectors.WindowsWindowCaptureConnector(), "capture_window_png"),
                                  (connectors.WindowsScreenCaptureConnector(), "capture_screen_png")]:
                with patch("platform.system", return_value="Windows"), patch.object(windows_capture, func, capture):
                    self.assertEqual(backend.capture(request), target)
                    w, h, pixels = windows_capture.decode_png_rgba(target.read_bytes())
                    self.assertEqual((w, h), (848, 460))
                    self.assertEqual(pixels.count(bytes([176, 240, 167, 255])), 50 * 32)
            if platform.system() == "Darwin":
                ocr._capture_chat_only(target, capture)
                w, h, pixels = windows_capture.decode_png_rgba(target.read_bytes())
                self.assertEqual((w, h), (848, 460))
                self.assertEqual(sum(pixels[i+1] > pixels[i]+30 for i in range(0, len(pixels), 4)), 50 * 32)

    def test_inset_composer_needs_both_side_borders(self):
        # Same offsets as the 3024x1898 Retina window, with a shorter body.
        w, h, rgba = windows_capture.decode_png_rgba(
            _make_wechat_png(1100, 760, dividers=(280,), header_y=104))
        top = 500
        def line(y, a, b):
            rgba[(y*w+a)*4:(y*w+b)*4] = bytes([223, 223, 223, 255]) * (b-a)
        line(top, 307, w-37)
        line(top+1, 303, w-33)
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "rounded.png"
            for sides in (0, 1, 2):
                for y in range(top+10, h-10):
                    if sides >= 1:
                        line(y, 294, 296)
                    if sides == 2:
                        line(y, w-22, w-20)
                self.assertEqual(windows_capture.detect_input_top(w, h, rgba, 282, 105),
                                 top if sides == 2 else None)
                if platform.system() == "Darwin":
                    p.write_bytes(windows_capture.encode_png_rgba(w, h, rgba))
                    result = subprocess.run([str(ocr.ensure_ocr_helper()), str(p), "body", "0", "crop"])
                    if sides == 2:
                        self.assertEqual(result.returncode, 0)
                        self.assertEqual(windows_capture.png_image_size(p), (818, top - 105))
                    else:
                        self.assertNotEqual(result.returncode, 0)

    def test_weak_sidebar_and_resized_input_boundaries(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "test.png"
            for contrast, divider in [(2, 600), (0, 600), (18, 460), (18, None)]:
                with self.subTest(contrast=contrast, divider=divider):
                    w, h, rgba = windows_capture.decode_png_rgba(
                        _make_wechat_png(1000, 700, dividers=(150,), input_y=divider))
                    for y in range(h):
                        start = y * w * 4
                        rgba[start:start + 151 * 4] = bytes([250 - contrast] * 3 + [255]) * 151
                    p.write_bytes(windows_capture.encode_png_rgba(w, h, rgba))
                    if contrast == 0 or divider is None:
                        with self.assertRaises(ocr.CaptureError):
                            ocr.resolve_crop_region(p, crop_preset="wechat-chat")
                    else:
                        region = ocr.resolve_crop_region(p, crop_preset="wechat-chat")
                        self.assertGreaterEqual(region.x, 151)
                        self.assertEqual(region.height, divider)
                    if platform.system() == "Darwin":
                        result = subprocess.run([str(ocr.ensure_ocr_helper()), str(p), "body", "0", "crop"])
                        if contrast == 0 or divider is None:
                            self.assertNotEqual(result.returncode, 0)
                        else:
                            self.assertEqual(result.returncode, 0)
                            cw, ch = windows_capture.png_image_size(p)
                            self.assertLessEqual(cw, 849)
                            self.assertEqual(ch, divider - 61)

    def test_detect_chat_pane_across_arbitrary_left_right_ratios(self):
        cases = [
            # (label, w, h, dividers, header_y, input_y, expected_left_range)
            ("ultra_narrow_sidebar_10pct", 1000, 700, (100,), 60, 600, (101, 102)),
            ("narrow_sidebar_12pct", 1200, 800, (144,), 68, 690, (145, 146)),
            ("standard_sidebar_28pct", 1000, 700, (280,), 60, 600, (281, 282)),
            ("wide_sidebar_55pct", 1000, 700, (550,), 60, 600, (551, 552)),
            ("extra_wide_sidebar_68pct", 1000, 700, (680,), 60, 600, (681, 682)),
            # Narrow WeChat 3-column window where nav rail divider (110px) exceeds w/7 (~91px)
            ("three_column_narrow_window", 640, 520, (110, 260), 52, 440, (261, 262)),
            # Standard 3-column wide window (nav rail + wide session list + chat pane)
            ("three_column_wide_sidebar", 1200, 800, (80, 720), 64, 690, (721, 722)),
            # Popped-out standalone single-chat window (no vertical divider, both header + input dividers)
            ("standalone_chat_window", 520, 640, (), 56, 540, (0, 0)),
        ]
        for label, w, h, dividers, hdr_y, inp_y, expected in cases:
            with self.subTest(label=label):
                raw = _make_wechat_png(w, h, dividers=dividers, header_y=hdr_y, input_y=inp_y)
                pw, ph, rgba = windows_capture.decode_png_rgba(raw)
                pane = windows_capture.detect_chat_pane(pw, ph, rgba)
                self.assertIsNotNone(pane, f"{label} should detect chat pane")
                left, top, pane_w, header_h = pane
                self.assertEqual(top, 0)
                self.assertTrue(expected[0] <= left <= expected[1], (label, left, expected))
                self.assertEqual(pane_w, w - left)
                self.assertIn(header_h, (hdr_y, hdr_y + 1))

    def test_detect_chat_pane_rejects_non_chat_and_multi_column_screens(self):
        # Single-column page with header only and no input divider (e.g., profile card / login)
        raw_no_input = _make_wechat_png(600, 600, dividers=(), header_y=60, input_y=None)
        w, h, rgba = windows_capture.decode_png_rgba(raw_no_input)
        self.assertIsNone(windows_capture.detect_chat_pane(w, h, rgba))

        # Unrelated 4-column table / IDE layout (3 vertical dividers)
        raw_multi = _make_wechat_png(1200, 700, dividers=(120, 360, 640), header_y=60, input_y=600)
        w, h, rgba = windows_capture.decode_png_rgba(raw_multi)
        self.assertIsNone(windows_capture.detect_chat_pane(w, h, rgba))

        # Two wide columns where first divider is NOT a narrow nav rail
        raw_two_wide = _make_wechat_png(1000, 700, dividers=(320, 560), header_y=60, input_y=600)
        w, h, rgba = windows_capture.decode_png_rgba(raw_two_wide)
        self.assertIsNone(windows_capture.detect_chat_pane(w, h, rgba))

    def test_bubble_pixels_detects_incoming_and_outgoing_at_extreme_sidebar_ratios(self):
        for label, w, h, div_x in [
            ("narrow_10pct", 1000, 700, 100),
            ("wide_60pct", 1000, 700, 600),
            ("standalone_0pct", 600, 700, 0),
        ]:
            with self.subTest(label=label), TemporaryDirectory() as tmp:
                pane_x = div_x + 1 if div_x else 0
                pane_w = w - pane_x
                in_x0 = pane_x + int(pane_w * 0.08)
                in_x1 = pane_x + int(pane_w * 0.42)
                out_x0 = pane_x + int(pane_w * 0.56)
                out_x1 = pane_x + int(pane_w * 0.92)
                raw = _make_wechat_png(
                    w, h,
                    dividers=(div_x,) if div_x else (),
                    header_y=58,
                    input_y=590,
                    bubbles=(
                        (in_x0, in_x1, 140, 220, "gray"),
                        (out_x0, out_x1, 280, 360, "green"),
                    ),
                )
                p = Path(tmp) / f"{label}.png"
                p.write_bytes(raw)
                boxes = bubble_pixels.detect_bubble_boxes(p, transient=True)
                self.assertIsNotNone(boxes)
                sides = [b["side"] for b in boxes]
                self.assertEqual(sides, ["incoming", "outgoing"], (label, boxes))

    def test_direct_header_and_group_body_detection_independent_of_pane_ratio(self):
        for boundary in (0.0, 0.10, 0.30, 0.58, 0.72):
            with self.subTest(boundary=boundary):
                pane_w = 1.0 - boundary
                tx = boundary + 0.03 * pane_w
                rows = [
                    OCRObservation("李四", 0.98, tx, 0.95, 0.05 * pane_w, 0.02, f"right-wide@{boundary}"),
                    OCRObservation("李四", 0.98, tx, 0.95, 0.05 * pane_w, 0.02, f"right-title@{boundary}"),
                ]
                chosen, reason = direct.resolve_header(rows)
                self.assertIsNotNone(chosen, (boundary, reason))
                self.assertEqual(chosen.text, "李四")
                self.assertEqual(reason, "consensus")

                # Group body cues (two distinct sender labels above left bubbles) must still trigger even at 60%+ sidebar.
                body = [
                    OCRObservation("王五", 0.95, boundary + 0.08 * pane_w, 0.82, 0.08 * pane_w, 0.015, "vision-right-body"),
                    OCRObservation("明天开会吗", 0.99, boundary + 0.08 * pane_w, 0.78, 0.22 * pane_w, 0.022, "vision-right-body"),
                    OCRObservation("赵六", 0.95, boundary + 0.08 * pane_w, 0.68, 0.08 * pane_w, 0.015, "vision-right-body"),
                    OCRObservation("我这边准时到", 0.99, boundary + 0.08 * pane_w, 0.64, 0.24 * pane_w, 0.022, "vision-right-body"),
                ]
                self.assertTrue(direct.body_looks_like_group("李四", body, pane_left=boundary))

    def test_timeline_bubbles_clocks_files_and_voice_across_all_window_ratios(self):
        now = datetime.fromisoformat("2026-12-30T11:00:00+08:00")
        for pane_left in (0.0, 0.10, 0.28, 0.55, 0.68):
            with self.subTest(pane_left=pane_left):
                pane_w = 1.0 - pane_left
                title_x = pane_left + (0.015 if pane_left == 0.0 else 0.018)
                obs = [
                    OCRObservation("王总", 0.99, title_x, 0.96, 0.06 * pane_w, 0.02, "vision-right-validated"),
                    # Centered time anchor inside the right chat pane
                    OCRObservation("昨天 14:30", 0.99, pane_left + 0.44 * pane_w, 0.88, 0.12 * pane_w, 0.018, "vision-right-body"),
                    # Incoming text bubble on left side of chat pane
                    OCRObservation("合作方案我看完了，整体挺合适", 0.99, pane_left + 0.10 * pane_w, 0.80, 0.45 * pane_w, 0.022, "vision-right-body"),
                    # Outgoing text bubble right-aligned in chat pane
                    OCRObservation("好的王总，明天上午发您正式报价", 0.99, pane_left + 0.42 * pane_w, 0.70, 0.48 * pane_w, 0.022, "vision-right-body"),
                    # Incoming voice bubble
                    OCRObservation("12\"", 0.95, pane_left + 0.10 * pane_w, 0.58, 0.04 * pane_w, 0.020, "vision-right-body"),
                    # Outgoing voice bubble
                    OCRObservation("8\"", 0.95, pane_left + 0.86 * pane_w, 0.50, 0.04 * pane_w, 0.020, "vision-right-body"),
                    # Incoming file card
                    OCRObservation("需求清单.pdf", 0.99, pane_left + 0.10 * pane_w, 0.40, 0.22 * pane_w, 0.020, "vision-right-body"),
                    OCRObservation("2.4MB", 0.99, pane_left + 0.10 * pane_w, 0.37, 0.10 * pane_w, 0.016, "vision-right-body"),
                    # Outgoing file card
                    OCRObservation("报价单.xlsx", 0.99, pane_left + 0.65 * pane_w, 0.28, 0.22 * pane_w, 0.020, "vision-right-body"),
                    OCRObservation("320KB", 0.99, pane_left + 0.65 * pane_w, 0.25, 0.10 * pane_w, 0.016, "vision-right-body"),
                ]
                win = layout.split_window(obs)
                self.assertIsNotNone(win)
                self.assertEqual(win.title, "王总")
                self.assertIsNotNone(win.pane_left)
                self.assertAlmostEqual(win.pane_left, pane_left, delta=0.02)

                result = timeline.bubbles(win, now)
                summary = [(b.kind, b.direction, b.body, b.anchor_raw) for b in result]
                self.assertEqual(
                    [(k, d) for k, d, _, _ in summary],
                    [
                        ("text", "incoming"),
                        ("text", "outgoing"),
                        ("voice", "incoming"),
                        ("voice", "outgoing"),
                        ("file", "incoming"),
                        ("file", "outgoing"),
                    ],
                    f"pane_left={pane_left}, got={summary}",
                )
                # Every bubble should inherit the centered time anchor
                self.assertTrue(all(anchor == "昨天 14:30" for _, _, _, anchor in summary), summary)

    @unittest.skipUnless(platform.system() == "Darwin", "macOS Swift OCR binary test")
    def test_macos_swift_ocr_helper_crops_extreme_ratios_consistently(self):
        binary = ocr.ensure_ocr_helper()
        self.assertTrue(binary.is_file())
        with TemporaryDirectory() as tmp:
            for label, w, h, dividers in [
                ("narrow_10pct", 1000, 700, (100,)),
                ("wide_68pct", 1000, 700, (680,)),
                ("three_col_narrow", 640, 520, (110, 260)),
                ("standalone_0pct", 520, 640, ()),
            ]:
                with self.subTest(label=label):
                    p = Path(tmp) / f"{label}.png"
                    p.write_bytes(_make_wechat_png(w, h, dividers=dividers, header_y=56, input_y=int(h * 0.85)))
                    expected_left = (dividers[-1] + 1) if dividers else 0
                    x_arg = str(expected_left / w)
                    res = subprocess.run(
                        [str(binary), str(p), "body", x_arg, "crop"],
                        capture_output=True,
                        text=True,
                        timeout=20,
                    )
                    self.assertEqual(res.returncode, 0, (label, res.stderr))
                    cw, ch = windows_capture.png_image_size(p)
                    self.assertIn(cw, (w - expected_left, w - expected_left - 1))
                    self.assertTrue(int(h * 0.60) <= ch <= int(h * 0.86), (label, ch))


if __name__ == "__main__":
    unittest.main()
