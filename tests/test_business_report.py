import _env_guard  # noqa: F401
from datetime import date, datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from wsa import business_report as report, secretary, store, workbuddy


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.db=Path(self.enterContext(TemporaryDirectory())).resolve()/"social.db"
        store.init_db(self.db,upgrade=True)
        self.day=date(2026,1,18)
        self.windows=report.windows(self.day,"week")

    def event(self, day, direction="incoming", estimate=False, group=None):
        d=date(2026,1,day).isoformat()
        return dict(capture_date="2026-01-18",message_date=None if estimate else d,
                    estimated_date=d if estimate else None,group_name=group,
                    evidence_id="m_"+str(day),direction=direction)

    def add(self,text,day=14,name="张三"):
        stamp=f"2026-01-{day:02d}T10:00:00+08:00"
        store.ingest_capture(self.db,contact_hint=name,raw_text=name+"："+text,
                             source="manual",captured_at=stamp,message_at=stamp,distinct=True)

    def ask(self,**args):
        return secretary.query(self.db,dict(view="report",day="2026-01-18",**args))

    def test_six_aligned_windows(self):
        w=report.windows(date(2024,3,31),"month")
        self.assertEqual(w[:3],[("2024-03-01","2024-03-31"),("2024-02-01","2024-02-29"),("2024-01-01","2024-01-31")])
        self.assertEqual(len(w),6)
        self.assertEqual(report.windows(date(2026,1,1),"week")[1],("2025-12-22","2025-12-25"))

    def test_empty_and_invalid_filters(self):
        data=self.ask()
        self.assertFalse(data["narrative"]["facts"])
        self.assertIsNone(data["conversion"]["win_percent"])
        self.assertFalse(data["relationships"])
        for args in (dict(period="year"),dict(basis="guess"),dict(provider="remote")):
            with self.assertRaises(ValueError):
                self.ask(**args)

    def test_distinct_days_and_reciprocity(self):
        event=self.event
        previous=[event(8)]
        current=[event(13),event(14,"outgoing"),event(15)]
        cards=[dict(name="张三",timeline=previous+current),
               dict(name="李四",timeline=[event(6),event(7,"outgoing"),event(8),event(17)]),
               dict(name="王五",timeline=[event(1)]+current),
               dict(name="赵六",timeline=[event(8)]*8),
               dict(name="孙七",timeline=[event(7)]+[event(14)]*12)]
        trend,changes=report.activity(cards,self.windows,"confirmed")
        self.assertEqual(trend[0]["active"],4)
        self.assertEqual(trend[0]["mutual"],2)
        self.assertEqual({r["name"]:r["kind"] for r in changes},{"张三":"warming","李四":"cooling","王五":"returning","孙七":"inbound"})
        self.assertEqual(next(r for r in changes if r["kind"]=="warming")["evidence_id"],"m_15")

    def test_estimates_unknown_directions_and_group_separation(self):
        card=dict(name="张三",timeline=[self.event(14,estimate=True),self.event(14,"outgoing"),
                                     self.event(15,"unknown"),self.event(16,group="项目群")])
        cards=[card,dict(card,name="李四",identity_warning="冲突")]
        strict,_=report.activity(cards,self.windows,"confirmed")
        mixed,_=report.activity(cards,self.windows,"inclusive")
        self.assertEqual((strict[0]["messages"],strict[0]["mutual"],strict[0]["excluded"]),(1,0,1))
        self.assertEqual((mixed[0]["messages"],mixed[0]["mutual"],mixed[0]["estimated"]),(2,1,1))

    def test_weak_excluded_and_closed_counted(self):
        def opportunity(stage,weak=False):
            return dict(stage=stage,weak_signal=weak,first_observed="2026-01-14",suspended=False)
        rows=[opportunity("已成交"),opportunity("已关闭"),opportunity("已报价"),opportunity("待核实",True)]
        c=report.conversion(rows,*self.windows[0])
        self.assertEqual((c["won"],c["weak"],c["qualified"],c["win_percent"]),(1,1,3,33.3))
        self.assertEqual(c["progressing"],1)
        self.assertIsNone(report.conversion(rows,*self.windows[1])["win_percent"])

    def test_historical_cutoff_and_read_only_summary(self):
        self.add("门店报表怎么收费？")
        self.add("一起合作的名单",day=22,name="李四")
        key=workbuddy.call(self.db,"secretary",{"view":"opportunities","name":"张三"})["items"][0]
        from wsa.governance import DDL
        with store.connect(self.db) as conn:
            conn.execute(DDL)
            for at,stage in (("2026-01-15","已报价"),("2026-01-19","已成交")):
                conn.execute("insert into workspace_events(batch,target,capture_id,kind,value_json,created_at) values(?,?,?,?,?,?)",
                    (at,key["id"],key["capture_id"],"opportunity",json.dumps(dict(stage=stage)),at+"T12:00:00+08:00"))
        before=self.db.read_bytes()
        data=self.ask()
        self.assertEqual(data["conversion"]["stages"],{"已报价":1})
        self.assertEqual(data["conversion"]["weak"],0)
        self.assertNotIn("张三",str(data))
        self.assertNotIn("门店报表",str(data))
        self.assertEqual(self.db.read_bytes(),before)
        self.assertEqual(self.ask(period="month")["conversion"]["won"],0)
        later=secretary.query(self.db,dict(view="report",period="month",day="2026-01-20"))
        self.assertEqual(later["conversion"]["won"],1)

    def test_workbuddy_only_report(self):
        self.add("我方报价如下")
        with patch("wsa.local_model._apple") as apple, patch("wsa.local_extract._ollama_json") as ollama:
            for provider in ("apple","ollama","auto"):
                with self.assertRaises(ValueError):
                    self.ask(provider=provider)
            result=self.ask()
            apple.assert_not_called()
            ollama.assert_not_called()
        self.assertIsNone(result["saved_report"])
        args=dict(period="week",day="2026-01-18",basis="inclusive",snapshot=result["snapshot"],
                  summary="本周有私聊记录。",actions=["核对对方是否已回复。"],
                  confirmed=True,confirmation_text="save business report")
        def save(**extra):
            return workbuddy.call(self.db,"save_business_report",dict(args,**extra))
        for bad in (dict(confirmed=False),dict(summary="请联系13812345678"),dict(actions=["测试建议"]*3),
                    dict(snapshot="old"),dict(summary="<script>"),dict(basis="confirmed")):
            with self.assertRaises(ValueError):
                save(**bad)
        first=save()
        self.assertEqual(first,save())
        before=self.db.read_bytes()
        self.assertEqual(first,self.ask()["saved_report"])
        self.assertIsNone(self.ask(basis="confirmed")["saved_report"])
        self.assertIsNone(self.ask(period="month")["saved_report"])
        self.assertEqual(before,self.db.read_bytes())
        self.assertEqual(save(summary="本周尚需核对。"),self.ask()["saved_report"])
        self.add("另一条",name="李四")
        self.assertIsNone(self.ask()["saved_report"])
        with self.assertRaises(ValueError):
            save()

    def test_lopsided_bursts_are_not_warming(self):
        items=[self.event(8),self.event(14),self.event(15)]+[self.event(16,"outgoing")]*15
        _,changes=report.activity([dict(name="张三",timeline=items)],self.windows,"inclusive")
        self.assertEqual(changes[0]["kind"],"outbound")

    def test_named_details_do_not_leak_into_overview(self):
        self.add("之前安排",day=6)
        self.add("这周安排",day=12)
        self.add("继续讨论",day=13)
        self.add("进一步确认",day=14)
        store.ingest_capture(self.db,contact_hint="张三",raw_text="我：收到",source="manual",
                             captured_at="2026-01-15T10:00:00+08:00",message_at="2026-01-15T10:00:00+08:00")
        data=self.ask()
        rows=secretary.query(self.db,dict(view="relationship_changes",day="2026-01-18",kind="warming"))
        self.assertEqual(rows["total"],data["relationships"]["warming"])
        self.assertNotIn("张三",str(data))
        self.assertEqual(rows["items"][0]["name"],"张三")
