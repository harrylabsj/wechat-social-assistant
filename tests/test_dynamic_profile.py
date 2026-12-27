import _env_guard  # noqa: F401
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from wsa import store, workbuddy, profile_signals, group_friends, crm


class DynamicProfileTests(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())).resolve() / "social.db"
        store.init_db(self.db, upgrade=True)
        self.seq = 0

    def add(self, text, name="张三", day=10):
        self.seq += 1
        stamp = f"2026-02-{day:02d}T12:{self.seq:02d}:00+08:00"
        store.ingest_capture(self.db, raw_text=name+"："+text, contact_hint=name, source="manual",
                             captured_at=stamp, message_at=stamp, distinct=True)

    def ask(self, view, **opts):
        return workbuddy.call(self.db, "secretary", dict(view=view, **opts))

    def test_summary_and_evidence(self):
        self.add("我擅长物流仓储")
        self.add("我想采购零售报表系统")
        self.add("我对人工智能感兴趣")
        self.add("我们是老同事。")
        before = self.db.read_bytes()
        stats = self.ask("profile_summary")
        self.assertNotIn("张三",str(stats))
        self.assertEqual(stats["with_signals"],1)
        row, = self.ask("profiles")["items"]
        s = row["signals"]
        self.assertEqual(s["offers"][0]["label"],"物流")
        self.assertIn("零售",[x["label"] for x in s["needs"]])
        self.assertEqual(s["interests"][0]["label"],"人工智能")
        self.assertEqual(s["relationship"][0]["label"],"同事")
        profile = workbuddy.call(self.db,"get_contact_profile",{"name":"张三","portrait":True})
        self.assertEqual(profile["portrait"]["signals"],s)
        self.assertEqual(before,self.db.read_bytes())

    def test_mentions_are_not_resources(self):
        self.add("这次聊到人工智能")
        self.add("我想找人工智能系统","李四")
        self.assertEqual(self.ask("resources")["total"],0)
        hits=self.ask("resources",query="AI")["items"]
        self.assertEqual({h["level"] for h in hits},{"topics","needs"})
        self.assertFalse(self.ask("matches")["items"])

    def test_cancellation_and_new_evidence(self):
        self.add("我想采购门店系统")
        self.add("我擅长零售系统","李四")
        self.assertEqual(self.ask("matches")["total"],1)
        self.add("我已经不再做零售了","李四",day=11)
        self.add("我擅长零售","李四",day=9)
        self.assertFalse(self.ask("matches")["items"])
        self.add("暂时不需要了",day=11)
        self.assertEqual(self.ask("profiles",section="needs")["total"],0)

    def test_conflicts_forwarded_questions_and_hidden(self):
        self.add("他说我擅长人工智能")
        self.add("我能提供物流服务吗？")
        self.add("我以前负责经营报表")
        self.add("我不擅长电商")
        self.assertFalse(self.ask("profiles",section="offers")["items"])
        self.add("我负责零售门店")
        workbuddy.call(self.db,"set_contact_visibility",dict(name="张三",visible=False,confirmed=True,
                       confirmation_text=crm.VISIBILITY_CONFIRM))
        self.assertFalse(self.ask("profiles")["items"])
        self.assertFalse(self.ask("resources",query="零售")["items"])
        self.assertFalse(profile_signals.derive({"identity_warning":"冲突"}))
        self.assertFalse(profile_signals.derive({"alias_candidates":[{"name":"李四"}]}))

    def test_group_not_in_private_and_summary_is_anonymous(self):
        self.add("收到")
        msg=group_friends.GroupFriendMessage("张三","张三","我擅长企业软件","项目群")
        group_friends.ingest_group_friend_messages(self.db,[msg])
        self.assertFalse(self.ask("profiles")["items"])
        self.assertNotIn("张三",str(self.ask("availability")))
        with self.assertRaises(ValueError):
            self.ask("profiles",section="invalid")

    def test_career_updates_do_not_overwrite(self):
        self.add("我在星河有限公司担任产品总监。")
        self.add("我刚跳槽到星海科技",day=11)
        self.add("我最近升任技术总监",day=12)
        change,=self.ask("profiles",section="changes")["items"]
        fields={r["field"]:r["value"] for r in change["signals"]["changes"]}
        self.assertEqual(fields,dict(company="星海科技",role="技术总监"))
        profile=workbuddy.call(self.db,"get_contact_profile",{"name":"张三"})
        self.assertFalse(profile["fields"]["company"])
