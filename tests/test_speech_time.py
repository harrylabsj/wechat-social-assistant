import _env_guard  # noqa: F401

from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from wsa import timeline, workbuddy, group_friends, speech_time
from wsa.store import connect, ingest_capture, init_db
from wsa.observations import OCRObservation


class SpeechTimeTests(unittest.TestCase):
    def setUp(self):
        self.db=Path(self.enterContext(TemporaryDirectory())).resolve()/"social.db"
        init_db(self.db,upgrade=True)

    def add(self, when=None, name="张三", body="原始私聊"):
        return ingest_capture(self.db,raw_text=name+"："+body,contact_hint=name,source="manual",
            captured_at="2026-02-10T12:00:00+08:00",message_at=when,interaction_at=None,distinct=True)

    def report(self, **kwargs):
        return workbuddy.call(self.db,"query_crm",dict(view="message_times",name="张三",**kwargs))

    def test_precision_persistence_and_month_query(self):
        self.add("2026-01-01")
        self.add("2026-01-02T09:12+08:00")
        self.add("2026-01-03T09:12:46+08:00")
        self.add()
        self.assertEqual(self.report()["counts"],dict(exact=2,date_only=1,estimated=0,unknown=1))
        rows=self.report(month="2026-01")["items"]
        self.assertEqual([r["time_precision"] for r in rows],["second","minute","day"])
        self.assertIsNone(rows[-1]["message_at"])
        self.assertEqual(rows[-1]["message_date"],"2026-01-01")
        self.assertEqual(self.report(month="2026-02")["total"],0)
        self.assertNotIn("原始私聊",str(rows))
        with connect(self.db) as conn:
            self.assertEqual(conn.execute("select count(*) from crm22_sources where extractor='speech-v26'").fetchone()[0],4)

    def test_explicit_confirm_and_undo(self):
        self.add()
        self.add(name="李四")
        row=self.report()["items"][0]
        self.assertEqual(row["capture_date"],"2026-02-10")
        args=dict(person_name="张三",action="confirm_message_time",evidence_id=row["evidence_id"],
                  message_at="2026-02-05",confirmation_text="record local feedback")
        with self.assertRaises(ValueError):
            workbuddy.call(self.db,"feedback",args)
        args["confirmed"]=True
        with self.assertRaises(ValueError):
            workbuddy.call(self.db,"feedback",dict(args,person_name="李四"))
        with self.assertRaises(ValueError):
            workbuddy.call(self.db,"feedback",dict(args,message_at="2026-02-11"))
        workbuddy.call(self.db,"feedback",args)
        updated=self.report()["items"][0]
        self.assertEqual(updated["date_source"],"confirmed")
        self.assertEqual(updated["message_date"],"2026-02-05")
        self.assertIsNone(updated["message_at"])
        self.assertEqual(workbuddy.call(self.db,"maintenance_due",{"name":"张三"})["detail"]["last_contact_at"][:10],"2026-02-05")
        args.pop("message_at")
        workbuddy.call(self.db,"feedback",dict(args,action="clear_message_time"))
        self.assertEqual(self.report()["items"][0],row)

    def test_group_label_is_estimate_only(self):
        self.add("2026-01-01")
        msg=group_friends.GroupFriendMessage("张三","张三","这里是群内消息","群甲","昨天 09:21")
        group_friends.ingest_group_friend_messages(self.db,[msg],captured_at="2026-02-10T11:00:00+08:00")
        self.assertEqual(self.report()["total"],1)
        r,=self.report(include_groups=True,month="2026-02")["items"]
        self.assertEqual(r["estimated_date"],"2026-02-09")
        self.assertIsNone(r["message_at"])

    def test_ocr_index_with_separator_and_no_day(self):
        def frame(mark,text):
            rows=[("搜索",.05,.96),("张三",.25,.96),("侧栏",.1,.6),(mark,.58,.81),(text,.3,.76),("输入区",.3,.04)]
            obs=[OCRObservation(s,.99,x,y,.09,.018) for s,x,y in rows]
            return ingest_capture(self.db,raw_text="\n".join(o.text for o in obs),source="workbuddy-watch",
                        observations=obs,distinct=True,captured_at="2026-02-10T13:00:00+08:00",interaction_at=None)
        frame("昨天 12:30","昨天的讨论")
        frame("09:10","时间待确认")
        res=self.report(direction="all")
        self.assertEqual(res["counts"]["estimated"],2)
        self.assertEqual(res["counts"]["unknown"],0)
        first,previous=res["items"]
        self.assertEqual((first["estimated_date"],first["estimated_hour"]),("2026-02-10",9))
        self.assertEqual(first["date_source"],"screenshot_clock")
        self.assertEqual(previous["estimated_date"],"2026-02-09")
        self.assertIsNone(first["message_date"])
        self.assertIsNone(first["message_at"])
        self.assertEqual(self.report(direction="all",month="2026-02")["total"],2)
        hit=workbuddy.call(self.db,"search_messages",{"query":"时间待确认"})["items"][0]
        self.assertEqual(hit["estimated_hour"],9)
        self.assertEqual(hit["date_source"],"screenshot_clock")
        with connect(self.db) as conn:
            self.assertGreaterEqual(conn.execute("select count(*) from crm22_messages where anchor_raw is not null").fetchone()[0],2)

    def test_screenshot_hour_precision_and_override_priority(self):
        stamp="2026-01-01T12:47:55+08:00"
        row=speech_time.annotate(dict(captured_at=stamp,message_at=None))
        speech_time.estimate_frame([row],stamp)
        self.assertEqual((row["estimated_hour"],row["estimated_date"],row["time_precision"]),(12,"2026-01-01","hour"))
        self.assertIsNone(row["message_at"])
        exact=dict(captured_at=stamp,message_at="2025-12-31T23:30:00+08:00")
        old=speech_time.annotate(exact)
        missing=dict(captured_at=stamp)
        speech_time.estimate_frame([missing,old],stamp)
        self.assertEqual(missing["date_uncertainty"],"mixed_history")
        self.assertFalse(missing.get("estimated_date"))
        self.assertEqual(old["message_date"],"2025-12-31")

    def test_midnight_grace_and_conflicting_clock(self):
        stamp="2026-01-01T00:12:00+08:00"
        late=dict(anchor_raw="晚上11:52")
        new=dict(anchor_raw="00:03")
        speech_time.estimate_frame([late,new],stamp)
        self.assertEqual((late["estimated_date"],late["estimated_hour"]),("2025-12-31",23))
        self.assertEqual((new["estimated_date"],new["estimated_hour"]),("2026-01-01",0))
        for raw in (None,"18:00","26:72","2月30日"):
            row=dict(anchor_raw=raw)
            speech_time.estimate_frame([row],stamp)
            self.assertIsNone(row.get("estimated_date"))

    def test_no_screenshot_inference_for_manual_history(self):
        self.add()
        event=self.report()["items"][0]
        self.assertEqual(event["date_source"],"unknown")
        self.assertIsNone(event["estimated_hour"])

    def test_calendar_only_and_cross_year(self):
        now=datetime.fromisoformat("2026-01-02T09:00:00+08:00")
        self.assertEqual(timeline.separator("12月31日",now),("2025-12-31","inferred_year"))
        self.assertEqual(timeline.separator("2025年12月30日",now),("2025-12-30","dated"))
        self.assertIsNone(timeline.separator("2025年2月30日",now))
