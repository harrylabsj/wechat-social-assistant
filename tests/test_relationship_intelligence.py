import _env_guard  # noqa: F401
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from wsa import crm, secretary, store, workbuddy


class IntelligenceTests(unittest.TestCase):
    def setUp(self):
        self.db=Path(self.enterContext(TemporaryDirectory())).resolve()/"test.db"
        store.init_db(self.db,upgrade=True)
        self.clock=datetime.fromisoformat("2026-12-28T11:00:00+08:00")
        self.seq=0

    def add(self,text,name="张三",*,me=False,days=0):
        self.seq+=1
        at=(self.clock-timedelta(days=days,hours=1)+timedelta(seconds=self.seq)).isoformat()
        store.ingest_capture(self.db,source="manual",raw_text=("我" if me else name)+"："+text,
                             contact_hint=name,captured_at=at,message_at=at,interaction_at=at,distinct=True)

    def ask(self,view,**kw):
        return secretary.query(self.db,dict(view=view,**kw),now=self.clock)

    def test_morning_is_quiet_when_only_waiting(self):
        self.add("我明天让负责核算的同事试用一下")
        before=self.db.read_bytes()
        data=self.ask("morning")
        self.assertTrue(data["quiet"])
        self.assertEqual(data["waiting_count"],1)
        self.assertEqual(data["digest_id"],self.ask("morning")["digest_id"])
        self.assertFalse(data["sent"])
        self.assertEqual(before,self.db.read_bytes())

    def test_priority_and_limit(self):
        for i in range(6):
            self.add("能否给我发一份门店报表报价单？","朋友"+str(i))
        self.add("我今天把合同发给你",me=True)
        result=self.ask("morning")
        self.assertEqual(len(result["actions"]),5)
        self.assertEqual(result["remaining"],2)
        self.assertEqual(result["actions"][0]["name"],"张三")
        self.assertTrue(all(r["why"] and r["next_step"] and r["actor"]=="me" for r in result["actions"]))

    def test_meeting_is_attendance_not_confirmation(self):
        self.add("下周见面讨论一下？",me=True,days=1)
        self.add("我都行，到时看您时间。",days=1)
        self.add("好，那就下周一上午10点，老地方星巴克。",me=True,days=1)
        self.add("好的",days=1)
        row,=self.ask("morning")["actions"]
        self.assertEqual(row["section"],"meeting")
        self.assertNotIn("确认",row["title"])
        self.assertIn("星巴克",row["next_step"])

    def test_trial_requires_direct_evidence(self):
        self.add("给你介绍一下 Kiwi 这个工具。",me=True)
        self.add("我明天安排同事试用一下。")
        first,=self.ask("progress")["items"]
        self.assertEqual(first["stage"],"同意试用")
        self.assertEqual(first["product"],"Kiwi")
        f=self.ask("report",period="day")["trial_funnel"]
        self.assertEqual((f["agreed"],f["tried"],f["feedback"]),(1,0,0))
        hit,=self.ask("people_search",query="最近答应试用产品但还没有反馈的有哪些")["items"]
        self.assertEqual(hit["name"],"张三")
        self.add("我还没有试用，明天再看。")
        self.assertEqual(self.ask("progress")["items"][0]["stage"],"同意试用")
        self.add("我已经试用了。")
        self.assertEqual(self.ask("progress")["items"][0]["stage"],"实际试用")
        self.add("我试用了，建议优化导出功能。")
        f=self.ask("report",period="day")["trial_funnel"]
        self.assertEqual((f["agreed"],f["tried"],f["feedback"]),(1,1,1))
        self.assertFalse(self.ask("people_search",query="谁答应试用还没反馈")["items"])
        self.assertFalse(self.ask("report",period="day")["conversion"]["won"])
        self.assertNotIn("张三",str(self.ask("ai_plan",period="day")["facts"]))

    def test_no_invented_outcomes(self):
        self.add("您的车险报价单您先看下。")
        self.add("您想了解我们的产品吗？")
        self.add("我们明天准备签约。")
        self.add("听说他已经试用了 Kiwi。")
        self.add("我已经试用了，建议提速",me=True)
        self.assertFalse(self.ask("progress")["items"])

    def test_product_isolation_and_pause(self):
        self.add("我愿意试用 Kiwi。")
        self.add("我已经试用了 WorkBuddy，感觉很好用。")
        self.assertEqual(self.ask("report",period="day")["trial_funnel"]["tried"],0)
        self.add("Kiwi 暂时不需要了。")
        self.assertEqual(self.ask("progress",product="kiwi")["items"][0]["stage"],"已暂停")
        self.assertFalse(self.ask("people_search",query="Kiwi 待反馈",stage="待反馈")["items"])

    def test_combined_search_and_privacy(self):
        self.add("我们从事跨境电商业务，主要做海外仓。")
        self.add("我有个朋友在做跨境电商。","李四")
        self.add("我想找酒店资源。","王五",me=True)
        for name in ("张三","李四"):
            version=workbuddy.call(self.db,"get_contact_profile",dict(name=name))["version"]
            workbuddy.call(self.db,"update_contact_profiles",dict(changes=[dict(name=name,version=version,region="北京 海淀",tags=["合作伙伴"])],confirmed=True,confirmation_text=crm.CONFIRM))
        hit,=self.ask("people_search",query="北京有哪些做跨境电商的朋友？",tag="合作伙伴")["items"]
        self.assertEqual(hit["name"],"张三")
        self.assertTrue(hit["evidence"][0]["evidence_id"])
        self.assertFalse(self.ask("people_search",query="酒店")["items"])
        workbuddy.call(self.db,"set_contact_visibility",dict(name="张三",visible=False,confirmed=True,confirmation_text=crm.VISIBILITY_CONFIRM))
        self.assertFalse(self.ask("people_search",query="北京做跨境电商的朋友")["items"])

    def test_invalid_query_and_time_limit(self):
        self.add("我们从事酒店业务。",days=35)
        self.assertFalse(self.ask("people_search",query="酒店",days=30)["items"])
        for args in ({},{"query":"酒店","days":True},{"query":"酒店","days":0},{"stage":"成交率"},{"relation":"bad"}):
            with self.assertRaises(ValueError):
                self.ask("people_search",**args)

    def test_unknown_intent_does_not_assume_a_need(self):
        self.add("酒店行业上周开会了。")
        result = self.ask("people_search", query="需要酒店", intent="unknown")
        self.assertEqual(result["filters"]["intent"], "unknown")
        self.assertEqual(result["total"], 1)
        self.assertNotIn("明确需求", result["items"][0]["reason"])
        self.assertEqual(self.ask("people_search", query="酒店", intent="need")["total"], 0)

    def test_topic_distinguishes_my_words_and_direct_offer(self):
        self.add("我想找酒店资源。",me=True)
        self.add("我负责酒店运营。","李四")
        rows=self.ask("people_search",query="聊过酒店的朋友")["items"]
        self.assertEqual(len(rows),2)
        self.assertIn("我方提及",next(r for r in rows if r["name"]=="张三")["reason"])
        self.assertEqual(self.ask("people_search",query="做酒店的朋友")["total"],1)

    def test_stalled_and_refusal(self):
        self.add("我们想了解 Kiwi 产品。",days=18)
        row,=self.ask("progress",bucket="stalled")["items"]
        self.assertEqual(row["days_since"],18)
        self.add("Kiwi 先不试了。")
        self.assertEqual(self.ask("progress",bucket="active")["total"],0)
        self.assertEqual(self.ask("progress",stage="已暂停")["total"],1)

    def test_report_cutoff_and_no_retroactive_conversion(self):
        self.add("我明天试用 Kiwi。",days=1)
        self.add("已经试用了 Kiwi。")
        yesterday=self.ask("report",period="day",day="2026-12-27")
        self.assertEqual(yesterday["trial_funnel"]["tried"],0)
        self.assertNotIn("实际试用",yesterday["trial_funnel"]["counts"])
        today=self.ask("report",period="day")
        self.assertEqual(today["trial_funnel"]["counts"]["实际试用"],1)
        self.assertIsNone(today["trial_funnel"]["trial_percent"])

    def test_person_grouped_before_paging_and_repeat_events(self):
        self.add("我打算明天试用 Kiwi。")
        self.add("我愿意试用 Kiwi。")
        self.add("我已经试用了 WorkBuddy。")
        result=self.ask("progress",group_by="contact")
        self.assertEqual(result["total"],1)
        self.assertEqual(len(result["items"][0]["journeys"]),2)
        stats=self.ask("report",period="day")["trial_funnel"]
        self.assertEqual(stats["agreed"],1)
        self.assertEqual(stats["tried"],0)

    def test_direct_evidence_only(self):
        self.add("我想试用 Kiwi。")
        self.add("我还没试用，明天看看。")
        self.assertEqual(self.ask("progress")["items"][0]["stage"],"有兴趣")
        self.add("我们已签约 Kiwi。")
        self.assertEqual(self.ask("progress")["items"][0]["stage"],"已合作")
        self.assertFalse(self.ask("report",period="day")["conversion"]["won"])

    def test_same_search_with_index_and_cold_roster(self):
        from unittest.mock import patch
        from wsa import directory_index
        self.add("我从事酒店运营。")
        self.add("我想找酒店渠道。","李四")
        expected=self.ask("people_search",query="酒店")
        with patch.object(directory_index,"large",return_value=True):
            directory_index.rebuild(self.db)
            indexed=self.ask("people_search",query="酒店")
        self.assertEqual(indexed["total"],2)
        self.assertEqual([r["name"] for r in indexed["items"]],[r["name"] for r in expected["items"]])
        self.assertFalse(indexed["limited"])
