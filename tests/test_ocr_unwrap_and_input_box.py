import _env_guard  # noqa: F401

import unittest

from wsa import emoji_vision, timeline, windows_capture
from wsa.observations import OCRObservation


class OcrUnwrapAndInputBoxTests(unittest.TestCase):
    def test_tail_pass_rechecks_overlap_and_falls_back_on_scroll(self):
        from wsa.ocr import _changed_tail
        state={}
        def row(text,y):
            return OCRObservation(text,.99,.30,y,.15,.03)
        rows=(row("早上好",.8),row("上次报价",.5))
        all_rows=rows+(row("新需求",.18),)
        calls=[]
        pixels=bytearray(1000*4*10)
        def scan(mode):
            calls.append(mode)
            if len(calls)==1:
                return rows
            return all_rows if mode=="discard" else all_rows[1:]
        def run(key="private"):
            return _changed_tail(state,key,pixels,10,1000,2,scan)
        self.assertEqual(run(),rows)
        self.assertEqual(run(),rows)
        self.assertEqual(len(calls),1)
        pixels[790*40+20]=1
        self.assertEqual(run(),all_rows)
        self.assertTrue(calls[-1].startswith("tail:"))
        pixels[100*40+20]=1
        self.assertEqual(run(),all_rows)
        self.assertEqual(calls[-1],"discard")
        self.assertEqual(run("different"),all_rows)
        self.assertEqual(len(calls),4)

    def test_join_bubble_rows_unwraps_soft_wrap_and_preserves_real_breaks(self):
        # Soft-wrapped Chinese paragraph inside a wide bubble should join without newline.
        soft_rows = [
            OCRObservation(
                "大家知道，我一直对认知这个领域很感兴趣，在开发一个WorkBuddy认知觉醒专家，招募8名免费使用者，我会深",
                0.95, 0.25, 0.70, 0.48, 0.022, "vision-right-body",
            ),
            OCRObservation(
                "入的和这个小组讨论有关认知的话题。有意者，请私信我。",
                0.95, 0.25, 0.675, 0.30, 0.022, "vision-right-body",
            ),
        ]
        joined = timeline._join_bubble_rows(soft_rows)
        self.assertEqual(
            joined,
            "大家知道，我一直对认知这个领域很感兴趣，在开发一个WorkBuddy认知觉醒专家，招募8名免费使用者，我会深入的和这个小组讨论有关认知的话题。有意者，请私信我。",
        )

        # Explicit list items and short paragraph breaks must preserve newline.
        list_rows = [
            OCRObservation("今天安排如下：", 0.95, 0.25, 0.70, 0.14, 0.022, "vision-right-body"),
            OCRObservation("1. 先确认方案", 0.95, 0.25, 0.675, 0.16, 0.022, "vision-right-body"),
            OCRObservation("2. 下午三点碰头", 0.95, 0.25, 0.65, 0.20, 0.022, "vision-right-body"),
        ]
        self.assertEqual(timeline._join_bubble_rows(list_rows), "今天安排如下：\n1. 先确认方案\n2. 下午三点碰头")

    def test_detect_input_top_finds_horizontal_divider_above_input_box(self):
        w, h, div_x, hdr_y, input_y = 800, 600, 240, 60, 450
        rgba = bytearray([245] * (w * h * 4))
        for i in range(3, len(rgba), 4):
            rgba[i] = 255
        # Draw crisp horizontal input-box divider across the right pane at y=450.
        for x in range(div_x + 1, w):
            idx = (input_y * w + x) * 4
            rgba[idx] = rgba[idx + 1] = rgba[idx + 2] = 210
        detected = windows_capture.detect_input_top(w, h, rgba, div_x + 1, hdr_y)
        self.assertIn(detected, (450, 451))

    def test_emoji_edge_drift_deduplicates_same_anchor_without_merging_negations(self):
        # CJK leading-edge emoji jitter only deduplicates when pixel ink matches (same unchanged bubble).
        a = timeline.Bubble("昨老的太幸福了", "incoming", "", ("2026-12-23T10:36", "anchor"), (1,), "星期三 10:36", ink="ink-1")
        b = timeline.Bubble("哈的吃太幸福了", "incoming", "", ("2026-12-23T10:36", "anchor"), (1,), "星期三 10:36", ink="ink-1")
        self.assertTrue(timeline.equivalent(a, b))

        # Pure non-CJK symbol/emoji tail drift deduplicates on same anchor.
        s1 = timeline.Bubble("我现在也退休了😊", "incoming", "", ("2026-12-23T10:36", "anchor"), (1,), "星期三 10:36")
        s2 = timeline.Bubble("我现在也退休了o", "incoming", "", ("2026-12-23T10:36", "anchor"), (1,), "星期三 10:36")
        self.assertTrue(timeline.equivalent(s1, s2))

        # Semantic changes (names, numerals, pronouns, weekdays, lettered plans) must NEVER collapse without matching ink.
        for t1, t2 in (
            ("王芳明天去开会", "李明明天去开会"),
            ("明天上午九点开会", "明天上午十点开会"),
            ("明天上午九点见！", "明天上午十点见！"),
            ("今天上午我请假！", "今天上午她请假！"),
            ("我今天上午请假！", "她今天上午请假！"),
            ("周三下午三点开会", "周五下午三点开会"),
            ("方案A我来准备", "方案B我来准备"),
        ):
            b1 = timeline.Bubble(t1, "incoming", "", ("2026-12-23T10:36", "anchor"), (1,), "星期三 10:36")
            b2 = timeline.Bubble(t2, "incoming", "", ("2026-12-23T10:36", "anchor"), (1,), "星期三 10:36")
            self.assertFalse(timeline.equivalent(b1, b2), (t1, t2))

        # Negation or digit change must never be merged.
        c = timeline.Bubble("不去了太幸福了", "incoming", "", ("2026-12-23T10:36", "anchor"), (1,), "星期三 10:36")
        self.assertFalse(timeline.equivalent(a, c))

    def test_detect_input_top_ignores_mid_window_horizontal_line(self):
        w, h = 800, 600
        rgba = bytearray([245] * (w * h * 4))
        for i in range(3, len(rgba), 4):
            rgba[i] = 255
        # Put a wide horizontal line at y=300 (50%) and y=400 (66.7%) -> must NOT truncate.
        for line_y in (300, 400):
            rgba = bytearray([245] * (w * h * 4))
            for i in range(3, len(rgba), 4):
                rgba[i] = 255
            for x in range(250, w - 10):
                idx = (line_y * w + x) * 4
                rgba[idx] = rgba[idx + 1] = rgba[idx + 2] = 180
            self.assertIsNone(windows_capture.detect_input_top(w, h, rgba, left=240, header=60))
            for x in range(240, w):
                offset = (510 * w + x) * 4
                rgba[offset:offset+3] = bytes([180] * 3)
            self.assertEqual(windows_capture.detect_input_top(w, h, rgba, left=240, header=60), 510)
        d = timeline.Bubble("转你500元吧", "incoming", "", ("2026-12-23T10:36", "anchor"), (1,), "星期三 10:36")
        e = timeline.Bubble("转你800元吧", "incoming", "", ("2026-12-23T10:36", "anchor"), (1,), "星期三 10:36")
        self.assertFalse(timeline.equivalent(d, e))

    def test_emoji_vision_detects_masks_and_merges_inline_and_standalone_emojis(self):
        # Load bundled templates and verify 👍 / 🙏 / 😊 self-match cleanly.
        tpls = emoji_vision.load_templates()
        self.assertTrue({"👍", "🙏", "😊"} <= set(tpls))
        for sym in ("👍", "🙏", "😊"):
            matched, score = emoji_vision.match_emoji(tpls[sym], tpls)
            self.assertEqual(matched, sym)
            self.assertGreaterEqual(score, 0.99)

        # Synthetic white bubble with a template-matched 32x32 emoji gets detected and masked to white,
        # while an unmatched pure-blue URL-like block is NOT overwritten with [表情].
        w, h = 400, 200
        rgba = bytearray([255] * (w * h * 4))
        smile_grid = tpls["😊"]
        for dy in range(24):
            gy = dy // 3
            for dx in range(24):
                gx = dx // 3
                cell = smile_grid[gy * 8 + gx]
                if cell[0] >= 50:
                    idx = ((80 + dy) * w + (120 + dx)) * 4
                    rgba[idx], rgba[idx + 1], rgba[idx + 2], rgba[idx + 3] = cell[1], cell[2], cell[3], 255
        # Add an unmatched pure-blue block (like WeChat URL text) that must NOT be masked.
        for y in range(80, 104):
            for x in range(200, 224):
                idx = (y * w + x) * 4
                rgba[idx], rgba[idx + 1], rgba[idx + 2], rgba[idx + 3] = 30, 100, 220, 255
        found, masked = emoji_vision.detect_and_mask_emojis(w, h, rgba)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].symbol, "😊")
        # Masked pixel should now match white bubble background.
        center = (92 * w + 132) * 4
        self.assertGreaterEqual(masked[center], 235)

        # Merge prefix, mid-line (split fragments), suffix, and standalone emojis.
        obs = (
            OCRObservation("太幸福了", 1.0, 0.30, 0.26, 0.06, 0.02, "vision-right-body"),
            OCRObservation("我现在也退休了", 1.0, 0.85, 0.36, 0.08, 0.02, "vision-right-body"),
            OCRObservation("看看怎么帮他吧", 1.0, 0.25, 0.70, 0.20, 0.02, "vision-right-body"),
            OCRObservation("他不会说的", 1.0, 0.48, 0.70, 0.12, 0.02, "vision-right-body"),
        )
        ems = [
            emoji_vision.DetectedEmoji("👍", 0.99, 0.26, 0.26, 0.015, 0.02),
            emoji_vision.DetectedEmoji("👍", 0.99, 0.28, 0.26, 0.015, 0.02),
            emoji_vision.DetectedEmoji("😊", 0.99, 0.935, 0.36, 0.015, 0.02),
            emoji_vision.DetectedEmoji("🙏", 0.99, 0.455, 0.70, 0.015, 0.02),
            emoji_vision.DetectedEmoji("🙏", 0.99, 0.26, 0.50, 0.015, 0.02),
            emoji_vision.DetectedEmoji("🙏", 0.99, 0.28, 0.50, 0.015, 0.02),
        ]
        merged = emoji_vision.merge_emojis_into_observations(obs, ems)
        texts = [m.text for m in merged]
        self.assertIn("👍👍太幸福了", texts)
        self.assertIn("我现在也退休了😊", texts)
        self.assertIn("看看怎么帮他吧🙏他不会说的", texts)
        self.assertIn("🙏🙏", texts)


if __name__ == "__main__":
    unittest.main()
