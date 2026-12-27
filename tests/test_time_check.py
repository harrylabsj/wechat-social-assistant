import _env_guard  # noqa: F401

from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from wsa import speech_time, store, timeline, workbuddy
from wsa.observations import OCRObservation


class IndependentChecks(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())).resolve() / "social.db"
        store.init_db(self.db, upgrade=True)
        rows = [("搜索", .05, .96), ("张三", .25, .96), ("侧栏", .1, .61),
                ("昨天 19:00", .58, .85), ("昨天的安排", .3, .72),
                ("10:15", .58, .54), ("本周项目计划", .3, .39), ("输入区", .3, .04)]
        observations = [OCRObservation(text, .99, x, y, .09, .018) for text,x,y in rows]
        store.ingest_capture(self.db, raw_text="\n".join(o.text for o in observations),
                             observations=observations, source="workbuddy-watch", distinct=True,
                             interaction_at=None, captured_at="2026-02-10T13:00:00+08:00")

    def check(self, state="summary", **kwargs):
        return workbuddy.call(self.db, "secretary", dict(view="time_check", state=state, **kwargs))

    def item(self, value="2026-02-10T10:55+08:00"):
        row = next(r for r in self.check("blind")["items"] if r["excerpt"] == "本周项目计划")
        return dict(kind="time_check", name=row["name"], evidence_id=row["evidence_id"], value=value)

    def preview(self, items):
        return workbuddy.call(self.db, "preview_workspace", dict(items=items))

    def save(self, items, preview=None):
        p = preview or self.preview(items)
        return workbuddy.call(self.db, "apply_workspace", dict(items=items, preview_ref=p["preview_ref"],
                              confirmed=True, confirmation_text="apply reviewed workspace changes"))

    def test_no_predictions_before_confirmation(self):
        sample = self.check("blind")
        self.assertEqual(sample["total"], 2)
        for row in sample["items"]:
            self.assertEqual(set(row), {"excerpt", "name", "evidence_id"})
        self.assertNotIn("versions",sample)
        self.assertIsNone(self.check()["versions"][speech_time.TIME_ALGORITHM]["agreement_percent"])
        preview = self.preview([self.item()])
        self.assertEqual(set(preview["items"][0]), {"kind","name","target","value"})
        self.assertEqual(self.check("blind"), sample)

    def test_freeze_and_undo_does_not_correct_messages(self):
        def dates():
            return workbuddy.call(self.db,"query_crm",dict(view="message_times",name="张三"))
        original = dates()
        items = [self.item("2026-02-09T10:00+08:00")]
        p = self.preview(items)
        result = self.save(items,p)
        self.assertTrue(self.save(items,p)["duplicate"])
        self.assertEqual(self.check("blind")["total"],1)
        self.assertEqual(self.check("disagreements")["items"][0]["day"],"2026-02-10")
        with patch.object(speech_time,"TIME_ALGORITHM","future"):
            report = self.check()["versions"]
            self.assertEqual(report["future"]["checked"],0)
            old = report["3.3.1"]
            self.assertEqual(old["agreement_percent"],0)
            self.assertEqual(old["sources"]["segment_clock"]["within_hour_percent"],0)
        self.assertEqual(dates(),original)
        with self.assertRaises(ValueError):
            self.preview(items)
        self.save([dict(kind="undo",batch=result["batch"])])
        self.assertEqual(self.check("blind")["total"],2)
        self.assertEqual(self.check("disagreements")["total"],0)

    def test_hour_and_date_denominators(self):
        items = [self.item()]
        second = next(r for r in self.check("blind")["items"] if r["excerpt"]=="昨天的安排")
        items.append(dict(kind="time_check",name=second["name"],evidence_id=second["evidence_id"],value="2026-02-09"))
        self.save(items)
        result = self.check()["versions"][speech_time.TIME_ALGORITHM]
        self.assertEqual((result["checked"],result["hour_checked"]),(2,1))
        self.assertEqual((result["agreement_percent"],result["within_hour_percent"]),(100,100))

    def test_invalid_or_stale_reference_is_rejected(self):
        item=self.item()
        for invalid in (dict(item,name="李四"),dict(item,value="2026-02-10T13:01+08:00"),
                        dict(item,value="今天"),dict(item,day="2026-02-10")):
            with self.assertRaises(ValueError):
                self.preview([invalid])
        with self.assertRaises(ValueError):
            self.preview([item,dict(item,kind="time")])
        preview = self.preview([item])
        with patch.object(speech_time,"TIME_ALGORITHM","future"), self.assertRaises(ValueError):
            self.save([item],preview)
        self.assertEqual(self.check()["pending"],2)

    def test_calendar_and_source_timezone(self):
        stamp = "2025-01-01T00:15:00+08:00"
        self.assertEqual(speech_time.reference_time("2024-12-31T16:08Z", stamp),"2025-01-01T00:08+08:00")
        self.assertEqual(speech_time.reference_time("2024-12-31T23:50",stamp),"2024-12-31T23:50+08:00")
        at = datetime.fromisoformat(stamp)
        self.assertEqual(timeline.separator("2月29日星期四",at),("2024-02-29","inferred_year"))
        self.assertIsNone(timeline.separator("2月29日周五",at))
        self.assertIsNone(timeline.separator("2025年2月29日",at))

    def test_capture_window_is_inclusive_and_does_not_expose_prediction(self):
        self.assertEqual(self.check("blind", since="2026-02-10", until="2026-02-10")["total"],2)
        self.assertEqual(self.check(since="2026-02-11")["pending"],0)
        with self.assertRaises(ValueError):
            self.check(since="2026-02-11",until="2026-02-10")
        with self.assertRaises(ValueError):
            self.check("blind",source="segment_clock")
