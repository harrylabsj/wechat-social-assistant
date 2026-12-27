import _env_guard  # noqa: F401

from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from wsa import secretary, store, workbuddy, group_friends, crm


class ActionPlanTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())).resolve() / "social.db"
        self.now = datetime.fromisoformat("2026-01-12T15:00:00+08:00")
        store.init_db(self.db, upgrade=True)
        self.seq = 0

    def add(self, text, name="张三", *, hours=1, out=False):
        self.seq += 1
        at = (self.now-timedelta(hours=hours)+timedelta(seconds=self.seq)).isoformat()
        store.ingest_capture(self.db, source="manual",raw_text=("我" if out else name)+"："+text,
            contact_hint=name, captured_at=at, message_at=at, interaction_at=at, distinct=True)

    def ask(self, view, **args):
        return secretary.query(self.db, {"view":view, **args}, now=self.now)

    def test_empty_and_invalid_modes(self):
        counts = self.ask("availability")
        self.assertFalse(any(counts[k] for k in ("actions","opportunities","profiles","network","matches","distribution")))
        self.assertEqual(self.ask("distribution")["fields"],{})
        self.assertFalse(self.ask("brief")["actions"])
        for v,kwargs in (("brief",dict(section="bad")),("matches",dict(mode="offer")),
                         ("matches",dict(query="AI")),("opportunities",dict(bucket="bogus"))):
            with self.assertRaises(ValueError):
                self.ask(v,**kwargs)

    def test_plan_sections_and_context(self):
        self.add("能否给我发一份门店报表报价单？")
        self.add("方便确认物流方案吗？","李四",out=True,hours=72)
        self.add("我明天把合同发给你","王五",out=True)
        data=self.ask("brief")
        self.assertEqual(len(set(a["name"] for a in data["actions"])),2)
        self.assertEqual(data["counts"],{"reply":1,"promise":1})
        self.assertNotIn("李四",str(data["actions"]))
        self.assertTrue(all(a["actor"]=="me" for a in data["actions"]))
        promise,=self.ask("brief",section="promise")["actions"]
        self.assertIn("合同",promise["title"])
        self.assertIn("王五",promise["title"])
        self.assertFalse(promise.get("draft_available"))
        row,=self.ask("brief",section="reply")["actions"]
        self.assertIn("报价",row["excerpt"])
        self.assertTrue(row["evidence_id"])
        digest=self.db.read_bytes()
        draft=self.ask("action_draft",name="张三",anchor=row["anchor"])
        self.assertIn("报价",draft["draft"])
        self.assertFalse(draft["sent"])
        self.assertEqual(self.db.read_bytes(),digest)
        self.add("不用了")
        with self.assertRaises(ValueError):
            self.ask("action_draft",name="张三",anchor=row["anchor"])

    def test_pagination_after_dedup(self):
        for i in range(7):
            self.add("报表系统怎么收费？",f"联系人{i}")
        first=self.ask("brief")
        second=self.ask("brief",page=2)
        self.assertEqual([len(page["actions"]) for page in (first,second)],[5,2])
        self.assertEqual(first["total"],7)
        self.assertEqual(len({r["name"] for r in first["actions"]+second["actions"]}),7)

    def test_private_matching_and_permission_drafts(self):
        self.add("我们需要零售报表系统")
        self.add("我擅长零售报表","李四")
        self.add("我对零售感兴趣","王五")
        self.assertEqual(self.ask("matches",mode="need",query="想找零售报表")["total"],1)
        offer,=self.ask("matches",mode="offer",query="我能提供零售报表")["items"]
        self.assertEqual(offer["name"],"张三")
        self.assertFalse(offer["sent"])
        pair,=self.ask("matches")["items"]
        self.assertEqual((pair["need"],pair["provider"]),("张三","李四"))
        req=dict(need="张三",provider="李四")
        intro=self.ask("introduction",**req)
        self.assertTrue(intro["consent_required"])
        self.assertFalse(intro["sent"])
        for name in req.values():
            self.assertNotIn(name,str(intro))
        self.add("不再需要了")
        self.assertFalse(self.ask("matches",mode="offer",query="零售")["items"])
        with self.assertRaises(ValueError):
            self.ask("introduction",**req)

    def test_weak_and_third_party_mentions_never_become_sales_actions(self):
        self.add("朋友需要门店报表系统")
        self.add("午饭多少钱？")
        self.add("我擅长零售报表","李四")
        self.assertEqual(self.ask("opportunities",bucket="active")["total"],0)
        self.assertFalse(self.ask("matches")["items"])
        self.assertFalse(self.ask("matches",mode="offer",query="报表")["items"])

    def test_opportunity_draft_tracks_primary_not_last_weak_phrase(self):
        self.add("门店报表怎么收费？")
        self.add("门店报价如下")
        o,=self.ask("opportunities",bucket="active")["items"]
        self.assertIn("怎么收费",o["primary_signal"]["excerpt"])
        params=dict(name="张三",id=o["id"],anchor=o["primary_signal"]["evidence_id"])
        self.assertIn("报价",self.ask("opportunity_draft",**params)["draft"])
        self.add("门店报表不考虑了")
        with self.assertRaises(ValueError):
            self.ask("opportunity_draft",**params)
        self.assertEqual(self.ask("opportunities",bucket="paused")["total"],1)

    def test_identity_and_group_boundaries(self):
        self.add("我想采购物流系统")
        self.add("你好","李四")
        msg=group_friends.GroupFriendMessage("李四","李四","我擅长物流服务","项目群")
        group_friends.ingest_group_friend_messages(self.db,[msg])
        self.assertFalse(self.ask("matches")["items"])
        workbuddy.call(self.db,"set_contact_visibility",dict(name="张三",visible=False,confirmed=True,
                      confirmation_text=crm.VISIBILITY_CONFIRM))
        for view in ("brief","matches","opportunities","profiles","availability"):
            self.assertNotIn("张三",str(self.ask(view)))

    def test_private_resource_topic_is_not_proof(self):
        self.add("我在聊大模型")
        self.assertTrue(self.ask("resources",query="人工智能")["items"])
        self.assertFalse(self.ask("matches",mode="need",query="人工智能")["items"])

    def test_group_actions_and_invitation_are_specific(self):
        self.add("稍晚拉群哈",out=True)
        self.add("稍后建群","李四",out=True)
        self.add("1月15日举办一次沙龙，方便参加吗？","王五")
        rows={r["name"]:r for r in self.ask("brief")["actions"]}
        self.assertIn("拉张三进群",rows["张三"]["title"])
        self.assertIn("为李四建群",rows["李四"]["title"])
        self.assertIn("1月15日沙龙",rows["王五"]["title"])
        self.assertIn("日程",self.ask("action_draft",name="王五",anchor=rows["王五"]["anchor"])["draft"])

    def test_waiting_suppresses_automatic_sales_followup(self):
        self.add("零售报表怎么收费？",hours=75)
        self.add("请问这个方案合适吗？",hours=72,out=True)
        self.assertFalse(self.ask("brief")["actions"])
        self.assertEqual(self.ask("availability")["actions"],0)
        self.assertTrue(self.ask("opportunities")["items"])

    def test_only_my_due_tasks(self):
        from wsa import action_plan
        from unittest.mock import patch
        card=dict(name="张三",timeline=[],tasks=[])
        for i,(actor,due,progress) in enumerate([
                ("other","2026-01-10",""),("unknown",None,""),("me","2026-02-01",""),
                ("me",None,"waiting"),("me","2026-01-12","in_progress")]):
            card["tasks"].append(dict(task_id=i,actor=actor,due=due,progress_status=progress,title="发送方案",status="open"))
        digest=dict(hot_unfulfilled=[],unreplied_incoming=[],maintenance_picks=[])
        with patch.object(action_plan.maintenance,"daily_followup_digest",return_value=digest):
            item,=action_plan.build(self.db,[card],[],self.now)
        self.assertEqual(item["task_id"],4)
        self.assertIn("发送方案",item["title"])
