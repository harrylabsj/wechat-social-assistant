"""Regression checks for transcript stability, independent of retained images."""
import _env_guard  # noqa: F401

import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_bubble_pixels import make_planes
from wsa import bubble_pixels, store, timeline
from wsa.contact_directory import read_directory
from wsa.observations import OCRObservation


class IncrementalTests(unittest.TestCase):
    def setUp(self):
        self.stream = timeline.Stream()
        self.at = datetime.fromisoformat("2026-06-01T10:00:00+08:00")

    def delta(self, *lines, anchor=None, ink=None):
        batch = [timeline.Bubble(t, "incoming", "", anchor, (i,), ink=ink)
                 for i, t in enumerate(lines)]
        self.at += timedelta(seconds=5)
        return [b.body for b in self.stream.delta(1, self.at, batch)]

    def test_scroll_masks_need_context_and_protect_numbers(self):
        def message(body, mask):
            return timeline.Bubble(body, "incoming", "", None, (0,), ink=mask)
        a, b = message("请先确认材料", "a"), message("核对清单", "b")
        old = [a, b, message("周末的计划", "c")]
        new = [a, b, message("周末计划", "c")]
        self.assertEqual(timeline._ink_overlap(old, new), {0, 1, 2})
        self.assertFalse(timeline._ink_overlap(old[:2], new[:2]))
        self.assertNotIn(2, timeline._ink_overlap(old, [a, b, message("周末不计划", "c")]))
        self.assertNotIn(2, timeline._ink_overlap(old, [a, b, message("共1000", "c")]))
        self.assertNotIn(3, timeline._ink_overlap(old, new + [a]))

    def test_reverse_scroll_preserves_new_turns(self):
        anchor = ("2026-06-01T09:30", "anchor")
        batch = ("发给您了请查收", "好的我去核对")
        self.assertEqual(self.delta(*batch, anchor=anchor), list(batch))
        self.delta("别的内容")
        self.delta("早先内容")
        self.assertEqual(self.delta(*batch, anchor=anchor), [])
        self.assertEqual(self.delta(*batch, batch[-1], anchor=anchor), [batch[-1]])
        self.assertEqual(self.delta(*batch, anchor=("2026-06-01T09:50", "anchor")), list(batch))

    def test_static_and_appended_occurrences(self):
        self.assertEqual(self.delta("清单已发"), ["清单已发"])
        self.assertFalse(self.delta("清单已发"))
        self.assertFalse(self.delta("清单已发"))
        self.assertEqual(self.delta("清单已发", "收到"), ["收到"])
        self.assertEqual(self.delta("清单已发", "收到", "收到"), ["收到"])
        self.assertEqual(self.delta("收到", anchor=("2026-06-01T10:01:00", "dated")), ["收到"])

    def test_negation_and_amount_are_not_ocr_noise(self):
        for a, b in (("请", "勿"), ("1", "2"), ("先", "晚")):
            base = "本次的合同和清单已经全部准备好，请将第二部分发送给"
            self.delta(base + a, "确认")
            self.assertIn(base + b, self.delta(base + b, "确认"))

    def test_ocr_substitution_requires_identical_ink(self):
        base = "本次的合同和清单已经全部准备好，请检查最后一"
        self.delta(base + "页", ink="same")
        self.assertFalse(self.delta(base + "贡", ink="same"))
        self.assertTrue(self.delta(base + "页", ink="different"))

    def test_occurrences_in_scroll(self):
        self.delta("第一条", "第二条", "第三条")
        self.assertEqual(self.delta("第二条", "第三条", "第四条"), ["第四条"])


class StoredLayoutTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.db = self.dir / "social.db"
        self.frame = self.dir / "frame.png"
        self.frame.touch()
        self.rows = [OCRObservation("搜索", .99, .05, .96, .04, .02),
                     OCRObservation("蓝星演示", .99, .25, .96, .065, .02)]
        self.rows.extend(OCRObservation(text, .99, x, y, width, .025) for text,x,y,width in [
            ("第一条是对方的消息", .45, .84, .35), ("收到", .922, .733, .021),
            ("稍后会和您核对清单", .64, .62, .29)])
        self.planes = make_planes(1000, 1000, [(430,830,100,180,"gray"),
                                 (915,950,220,288,"green"), (620,950,320,405,"green")])

    def capture(self, frame):
        return store.ingest_capture(self.db, raw_text="\n".join(r.text for r in self.rows),
            observations=self.rows, source="workbuddy-watch", interaction_at=None,
            captured_at="2026-06-01T10:00:00+08:00", layout_frame=frame)

    def messages(self, db):
        return read_directory(db, name="蓝星演示")["contact"]["timeline"]

    def test_retention_does_not_change_short_reply_or_evidence(self):
        with patch.object(bubble_pixels, "_bmp_planes", return_value=(1000, 1000, self.planes)):
            self.capture(self.frame)
        before = self.messages(self.db)
        self.assertEqual([m["direction"] for m in before], ["incoming", "outgoing", "outgoing"])
        self.assertEqual(before[1]["summary"], "收到")
        self.frame.unlink()
        with patch.object(bubble_pixels, "detect_bubble_boxes", side_effect=AssertionError):
            self.assertEqual(before, self.messages(self.db))
        with store.connect(self.db) as c:
            self.assertNotIn("收到", c.execute("select boxes from capture_bubble_layouts").fetchone()[0])
            c.execute("delete from captures")
            self.assertFalse(c.execute("select * from capture_bubble_layouts").fetchall())

    def test_legacy_copy_uses_source_directory_once(self):
        self.capture(None)
        folder = self.dir / "captures"
        folder.mkdir()
        image = folder / "frame-20260601-100000-123456-abcdef12.png"
        image.touch()
        with patch.object(bubble_pixels, "_bmp_planes", return_value=(1000, 1000, self.planes)):
            copied = store.upgrade_copy(self.db, self.dir/"isolated")
        image.unlink()
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute("select count(*) from capture_bubble_layouts").fetchone()[0], 0)
        self.assertEqual([m["direction"] for m in self.messages(copied)], ["incoming", "outgoing", "outgoing"])

    def test_ambiguous_timestamp_does_not_guess(self):
        folder = self.dir / "captures"
        folder.mkdir()
        for name in ("abcdef01", "abcdef02"):
            (folder / f"frame-20260601-100000-123456-{name}.png").touch()
        self.assertIsNone(bubble_pixels.find_image_for_timestamp(self.db, "2026-06-01T10:00:00"))

    def test_partial_pixel_match_keeps_unboxed_reply(self):
        boxes = bubble_pixels._detect_from_planes(1000, 1000, self.planes)
        boxes = [b for b in boxes if b["x1"] - b["x0"] > .1]
        with patch.object(bubble_pixels, "detect_bubble_boxes", return_value=boxes):
            self.capture(self.frame)
        self.assertEqual([m["summary"] for m in self.messages(self.db)],
                         ["第一条是对方的消息", "收到", "稍后会和您核对清单"])

    def test_crop_offsets_use_the_same_coordinates_as_ocr(self):
        with patch.object(bubble_pixels, "_bmp_planes", return_value=(1000, 1000, self.planes)):
            boxes = bubble_pixels.detect_bubble_boxes(self.frame, transient=True, crop=(.25, .8))
        self.assertAlmostEqual(boxes[0]["x0"], .25 + .43 * .75, delta=.005)
        self.assertAlmostEqual(boxes[0]["y1"], .115 + .9 * .8, delta=.005)

    def test_upgrade_preserves_explicit_legacy_layout_only_inside_archive(self):
        result = self.capture(None)
        folder = self.dir / "captures"
        folder.mkdir()
        image = folder / "wechat-20260601-100000-123456.png"
        image.touch()
        with store.connect(self.db) as conn:
            conn.execute("update captures set image_path=?", (str(self.frame),))
        with patch.object(bubble_pixels, "detect_bubble_boxes", side_effect=AssertionError):
            store.init_db(self.db, upgrade=True)
        with store.connect(self.db) as conn:
            conn.execute("update captures set image_path=?", (str(image),))
        with patch.object(bubble_pixels, "_bmp_planes", return_value=(1000, 1000, self.planes)):
            copied = store.upgrade_copy(self.db, self.dir / "legacy-copy")
        with closing(sqlite3.connect(copied)) as conn:
            self.assertEqual(conn.execute("select capture_id from capture_bubble_layouts").fetchone()[0],
                             result.capture_id)

    def test_empty_geometry_is_cacheable_but_decode_error_is_not(self):
        from wsa import frame_index
        with patch.object(bubble_pixels,"_bmp_planes",return_value=None), \
             patch.object(bubble_pixels,"_png_planes",return_value=None):
            self.assertIsNone(bubble_pixels.detect_bubble_boxes(self.frame,transient=True))
        with patch.object(bubble_pixels,"_bmp_planes",return_value=(1000,1000,self.planes)), \
             patch.object(bubble_pixels,"_detect_from_planes",return_value=[]):
            self.capture(self.frame)
        self.assertTrue(frame_index.refresh(self.db)["complete"])
        with patch.object(timeline,"bubbles",side_effect=AssertionError):
            self.assertEqual(frame_index.refresh(self.db)["changed"],0)
