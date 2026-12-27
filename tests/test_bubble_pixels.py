import _env_guard  # noqa: F401

import unittest
from datetime import datetime
from wsa import bubble_pixels as bp
from wsa.timeline import bubbles
from wsa.layout import Layout
from wsa.observations import OCRObservation


def make_planes(W, H, rects):
    rp = bytearray([250] * (W * H)); gp = bytearray([250] * (W * H)); bp = bytearray([250] * (W * H))
    for (x0, x1, yt, yb, kind) in rects:
        for y in range(yt, yb):
            for x in range(x0, x1):
                i = y * W + x
                if kind == "green":
                    rp[i], gp[i], bp[i] = 176, 240, 167
                else:
                    rp[i], gp[i], bp[i] = 238, 238, 240
    out = []
    for y in range(H):
        rp_y = rp[y*W:(y+1)*W]; gp_y = gp[y*W:(y+1)*W]; bp_y = bp[y*W:(y+1)*W]
        out.append((bytes(rp_y), bytes(gp_y), bytes(bp_y)))
    return out


class PixelBubbleTests(unittest.TestCase):
    def test_detects_separate_green_and_gray_boxes_with_sides(self):
        W, H = 1000, 1000
        planes = make_planes(W, H, [
            (430, 830, 100, 200, "gray"),
            (490, 910, 240, 360, "green"),
            (490, 910, 420, 500, "green"),
        ])
        boxes = bp._detect_from_planes(W, H, planes)
        self.assertEqual(len(boxes), 3)
        self.assertEqual(boxes[0]["side"], "incoming")
        self.assertEqual(boxes[1]["side"], "outgoing")
        self.assertEqual(boxes[2]["side"], "outgoing")

    def test_bubbles_assign_rows_to_pixel_boxes_one_block_each(self):
        bboxes = [
            dict(x0=.48, x1=.91, y0=.60, y1=.85, side="outgoing"),
            dict(x0=.48, x1=.91, y0=.30, y1=.52, side="outgoing"),
        ]
        rows = []
        for i in range(6):
            rows.append(OCRObservation(f"第一泡第{i+1}行内容文字", .99, .50, .80 - .035*i, .38, .025, source="vision-right-body"))
        for i in range(4):
            rows.append(OCRObservation(f"第二泡第{i+1}行内容文字", .99, .50, .48 - .035*i, .38, .025, source="vision-right-body"))
        lay = Layout("张三", tuple(rows))
        out = bubbles(lay, datetime(2026, 12, 23, 12, 0), bboxes=bboxes)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0].direction, "outgoing")
        self.assertEqual(len(out[0].body.splitlines()), 6)
        self.assertEqual(out[1].direction, "outgoing")
        self.assertEqual(len(out[1].body.splitlines()), 4)

    def test_long_edge_reply_needs_alignment_and_time_marker(self):
        boxes = [dict(x0=.24,x1=.40,y0=.70,y1=.76,side="incoming"),
                 dict(x0=.5,x1=.95,y0=.40,y1=.48,side="outgoing")]
        def read(x, marker):
            rows = [OCRObservation(t, .99, left, y, .10, .019, source="vision-right-body")
                    for t, left, y in [("前一条消息",.25,.72),("介绍产品",.8,.46),("帮我看看",.8,.43),
                                       (marker,.55,.23),("好嘞，我有空去学习下",x,.174)]]
            return [b.body for b in bubbles(Layout("张三",tuple(rows)), datetime(2026,12,23,12), bboxes=boxes)]
        self.assertIn("好嘞，我有空去学习下", read(.251,"礼拜二 10:27"))
        self.assertNotIn("好嘞，我有空去学习下", read(.31,"昨天 10:27"))
        self.assertNotIn("好嘞，我有空去学习下", read(.251,"文字"))


if __name__ == "__main__":
    unittest.main()
