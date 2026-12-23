"""Repeated private viewports, OCR dropouts and confirmed contact aliases."""
import _env_guard  # noqa: F401

import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from wsa import identity, store
from wsa.contact_directory import read_directory
from wsa.observations import OCRObservation
from wsa.timeline import Bubble, Stream


def bubble(text, y, anchor=None, ink=None):
    return Bubble(text, "incoming", "", anchor, (0,), ink=ink, position=(.29, y))


class ViewportTests(unittest.TestCase):
    def setUp(self):
        self.stream = Stream()
        self.at = datetime.fromisoformat("2026-06-01T10:00:00+08:00")

    def emit(self, *items, gap=5):
        self.at += timedelta(seconds=gap)
        return [m.body for m in self.stream.delta(1, self.at, list(items))]

    def test_static_after_900_seconds_requires_position_or_ink(self):
        a = bubble("天气预报说明天有大雨", .72)
        self.assertEqual(self.emit(a), [a.body])
        self.assertEqual(self.emit(a, gap=901), [])
        moved = bubble(a.body, .43)
        self.assertEqual(self.emit(moved, gap=901), [a.body])
        self.assertEqual(self.emit(moved, gap=86400), [a.body])

    def test_flicker_retains_occurrence_count_and_new_reply(self):
        a, b, c = bubble("请确认时间", .84), bubble("好", .73), bubble("好", .62)
        self.assertEqual(self.emit(a, b), [a.body, "好"])
        for _ in range(3):
            self.assertEqual(self.emit(a), [])
            self.assertEqual(self.emit(a, b), [])
        self.assertEqual(self.emit(a), [])
        self.assertEqual(self.emit(a, b, c), ["好"])

    def test_middle_dropout_and_recovery(self):
        a, b, c = bubble("上午开会", .84), bubble("收到", .73), bubble("下午再联系", .62)
        self.emit(a, b, c)
        self.assertEqual(self.emit(a, c), [])
        self.assertEqual(self.emit(a, b, c), [])

    def test_moved_reply_after_dropout_is_new(self):
        a, b = bubble("请确认时间", .84), bubble("好", .73)
        self.emit(a, b)
        self.emit(a)
        self.assertEqual(self.emit(a, bubble("好", .52)), ["好"])

    def test_clock_and_semantic_changes_survive(self):
        mark = ("2026-06-01T10:00:00+08:00", "dated")
        a = bubble("收到", .7, mark)
        b = bubble("采购计划已安排完毕，请在周五前按原计划提交项目验收材料。", .55, mark)
        self.emit(a, b)
        changed = bubble(b.body.replace("请", "勿"), .65, mark)
        self.assertEqual(self.emit(bubble(a.body, .8, mark), changed, gap=1800), [changed.body])
        later = bubble("收到", .8, ("2026-06-01T10:40:00+08:00", "dated"))
        self.assertEqual(self.emit(later, changed), ["收到"])

    def test_overlay_recovery_requires_same_ink_and_anchor(self):
        a = bubble("明天上午收到材料", .6, ink="one")
        different = bubble("今天上午收到材料", .6, ink="two")
        self.emit(a)
        self.assertEqual(self.emit(different), [different.body])
        self.assertEqual(self.emit(a), [])
        self.emit(different)
        self.assertEqual(self.emit(bubble(a.body, .6, ink="new")), [a.body])

    def test_drift_between_neighbours_preserves_real_change(self):
        anchor = ("2026-06-01T09:30:00+08:00", "dated")
        a, b = bubble("准备开始", .8, anchor), bubble("下周再核对", .3, anchor)
        def show(word):
            s = "本周的会议材料已经全部整理完毕，请大家核对最后一" + word
            return self.emit(a, bubble(s, .55, anchor), b)
        show("页")
        self.assertEqual(len(show("贡")), 1)
        self.assertEqual(show("页"), [])
        self.assertEqual(len(show("1")), 1)
        self.assertEqual(len(show("页")), 1)

    def test_long_gap_and_scrolled_matches_with_middle_change(self):
        mark = ("2026-06-01T09:00:00+08:00", "dated")
        self.emit(bubble("材料", .7, mark), bubble("第一版", .6), bubble("已经发出", .5, mark))
        self.assertEqual(self.emit(bubble("材料", .8), bubble("第二版", .7),
                                   bubble("已经发出", .6, mark), gap=9983), ["第二版"])


class AliasTests(unittest.TestCase):
    def test_confirmed_link_and_unlink(self):
        db = Path(self.enterContext(TemporaryDirectory())).resolve() / "demo.db"
        def capture(title, minute):
            rows = [OCRObservation(t, .99, x, y, w, .018) for t, x, y, w in [
                ("搜索", .05, .96, .04), (title, .25, .96, .07), ("明天一起开会", .29, .75, .16)]]
            return store.ingest_capture(db, raw_text="\n".join(o.text for o in rows),
                observations=rows, source="workbuddy-watch", interaction_at=None,
                captured_at=f"2026-06-01T10:{minute:02d}:00+08:00")
        a = capture("张三", 0)
        b = capture("张叁", 1)
        def count():
            return sum(c["message_count"] for c in read_directory(db)["crm"]["contacts"])
        self.assertEqual(count(), 2)
        with store.connect(db) as c:
            c.execute("insert into contact_links(member_id,primary_id) values(?,?)", (b.person_id,a.person_id))
        self.assertEqual(count(), 2)
        with store.connect(db) as c:
            c.execute("delete from contact_links where member_id=?", (b.person_id,))
        args = dict(confirmed=True, source=0, id=b.capture_id, owner_id=b.person_id)
        identity.change(db, dict(args, action="link", name="张三", label=""))
        self.assertEqual(count(), 1)
        identity.change(db, dict(args, action="unlink", target_id=a.person_id))
        self.assertEqual(count(), 2)
