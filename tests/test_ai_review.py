import _env_guard  # noqa: F401
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from wsa import opportunities, secretary, store, workbuddy


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.db=Path(self.enterContext(TemporaryDirectory())).resolve()/"social.db"
        store.init_db(self.db,upgrade=True)
        self.add("我们想了解零售报表系统怎么收费？")

    def add(self,text,name="张三"):
        now=datetime.now().astimezone().isoformat(timespec="seconds")
        store.ingest_capture(self.db,source="manual",contact_hint=name,raw_text=name+"："+text,
                             captured_at=now,message_at=now,distinct=True)

    def query(self,view="ai_plan",**kwargs):
        return workbuddy.call(self.db,"secretary",dict(view=view,**kwargs))

    def test_scope_idempotency_changes_and_expiry(self):
        before=self.db.read_bytes()
        plan=self.query()
        self.assertEqual(before,self.db.read_bytes())
        self.assertNotIn("张三",str(plan))
        self.assertNotIn("怎么收费",str(plan))
        item,=plan["items"]
        args=dict(ref=item["ref"],snapshot=item["snapshot"],portrait="对方询问零售报表系统价格。",
                  suggestion="先确认门店数量。",confirmed=True,confirmation_text="save workbuddy insight")
        def save(**kw):
            return workbuddy.call(self.db,"save_ai_insight",dict(args,**kw))
        for bad in [dict(confirmed=False),dict(ref="other"),dict(snapshot="other"),dict(portrait="电话13812345678")]:
            with self.assertRaises(ValueError):
                save(**bad)
        self.assertFalse(save()["reused"])
        self.assertTrue(save()["reused"])
        self.assertEqual(self.query("ai_usage")["saved"],1)
        self.assertEqual(self.query()["reusable"],1)
        self.assertEqual(self.query("profiles")["items"][0]["insight"]["source"],"workbuddy_ai")
        self.add("最近在关注人工智能行业。","李四")
        self.assertEqual(self.query(name="张三")["reusable"],1)
        expired=secretary.query(self.db,dict(view="ai_plan",name="张三"),
                                now=datetime.now().astimezone()+timedelta(days=31))
        self.assertEqual(expired["reusable"],0)
        self.add("我想要测试物流软件的演示。")
        self.assertEqual(self.query(name="张三")["reusable"],0)
        with self.assertRaises(ValueError):
            save()

    def test_completed_periods_only_on_calendar_boundaries(self):
        before=self.db.read_bytes()
        for day,periods in (("2026-06-01",{"day","week","month"}),("2026-06-02",{"day"})):
            now=datetime.fromisoformat(day+"T10:00:00+08:00")
            queue=secretary.query(self.db,dict(view="report_queue"),now=now)
            self.assertEqual(set(queue["skipped"])|{r["period"] for r in queue["items"]},periods)
            self.assertEqual(queue["day"],(now.date()-timedelta(days=1)).isoformat())
        self.assertEqual(before,self.db.read_bytes())

    def test_report_plan_and_accounting(self):
        p=self.query(period="week")
        self.assertEqual(p["status"],"generate")
        args={k:p[k] for k in ("period","day","basis","snapshot")}
        args.update(summary="本周有互动。",actions=[],confirmed=True,confirmation_text="save business report")
        for _ in range(2):
            workbuddy.call(self.db,"save_business_report",args)
        self.assertEqual(self.query("ai_usage")["saved"],1)
        self.assertEqual(self.query(period="week")["status"],"reuse")
        self.assertIsNone(self.query(period="week")["facts"])
        self.add("另有一件事。","李四")
        self.assertEqual(self.query(period="week")["status"],"generate")

    def test_commercial_cache_isolated_and_incremental(self):
        cache=opportunities.DiscoveryCache()
        cards,history,_=secretary.snapshot(self.db)
        baseline=opportunities.discover(cards,history)
        self.assertTrue(baseline)
        cache.discover(cards,history)[0]["stage"]="已成交"
        with patch.object(opportunities,"discover",wraps=opportunities.discover) as discover:
            self.assertEqual(cache.discover(cards,history),baseline)
            discover.assert_not_called()
            self.add("我们想了解物流系统怎么收费？","李四")
            more,history,_=secretary.snapshot(self.db)
            cache.discover(more,history)
            self.assertEqual(discover.call_count,1)
            self.assertEqual(discover.call_args.args[0][0]["name"],"李四")
        self.assertFalse(cache.discover([dict(cards[0],identity_warning="冲突")],history))
