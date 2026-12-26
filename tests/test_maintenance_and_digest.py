import _env_guard  # noqa: F401

from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from wsa import crm, maintenance, workbuddy
from wsa.store import ingest_capture, init_db


class MaintenanceAndDigestTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.db = Path(self.folder.name) / "social.db"
        init_db(self.db, upgrade=True)
        self.now = datetime.fromisoformat("2026-12-25T15:00:00+08:00")

    def _add(self, name: str, content: str, at: str):
        ingest_capture(
            self.db,
            raw_text=content,
            contact_hint=name,
            source="manual",
            captured_at=at,
            interaction_at=at,
        )

    def _set_profile(self, name: str, **fields):
        prof = workbuddy.call(self.db, "get_contact_profile", {"name": name})
        workbuddy.call(self.db, "update_contact_profiles", {
            "confirmed": True,
            "confirmation_text": crm.CONFIRM,
            "changes": [{"name": name, "version": prof["version"], **fields}],
        })

    def test_daily_followup_digest_classifies_hot_unreplied_and_stalled(self):
        # 1. Hot promise within 48h
        self._add("索纪", "索纪：好，那怎么用呢，我有 WorkBuddy\n我：稍晚拉群哈", "2026-12-25T11:45:00+08:00")
        # 2. Incoming invitation unanswered (with URL & date cue)
        self._add("郭伟", "郭伟：1月9日周六CIO沙龙邀请你来参加，报名链接 http://a.d1net.com/reg 方便报名吗？", "2026-12-22T16:00:00+08:00")
        # 3. Outgoing stalled > 48h
        self._add("吴勇智", "吴勇智：这个想法不错\n我：脱敏表结构请安排人提供一下", "2026-12-22T10:00:00+08:00")
        # 4. Hidden contact must not appear
        self._add("测试隐藏", "测试隐藏：你好，方便聊聊吗？", "2026-12-25T12:00:00+08:00")
        workbuddy.call(self.db, "set_contact_visibility", {
            "name": "测试隐藏",
            "visible": False,
            "confirmed": True,
            "confirmation_text": crm.VISIBILITY_CONFIRM,
        })

        digest = maintenance.daily_followup_digest(self.db, {"days": 14}, now=self.now)
        self.assertEqual([x["name"] for x in digest["hot_unfulfilled"]], ["索纪"])
        self.assertEqual([x["name"] for x in digest["unreplied_incoming"]], ["郭伟"])
        self.assertEqual([x["name"] for x in digest["stalled_outgoing"]], ["吴勇智"])
        all_names = {x["name"] for x in digest["recent_active_threads"]}
        self.assertNotIn("测试隐藏", all_names)
        self.assertEqual(all_names, {"索纪", "郭伟", "吴勇智"})
        # Top 3 focused actions carry URLs, date cues and hook quotes.
        self.assertEqual([x["name"] for x in digest["top_actions"]], ["索纪", "郭伟", "吴勇智"])
        self.assertEqual(digest["remaining_count"], 0)
        gw = digest["top_actions"][1]
        self.assertTrue(gw["has_link"])
        self.assertIn("1月9日", gw["date_cues"])
        self.assertIn("CIO沙龙", gw["hook_quote"])

    def test_digest_distinguishes_interest_direction_and_group(self):
        from wsa import group_friends
        stamp = self.now.isoformat()
        self._add("张三", "张三：怎么用这个软件？", stamp)
        self._add("李四", "我来安排明天发给你", stamp)
        self._add("王五", "我：稍晚一起吃饭", stamp)
        msg = group_friends.GroupFriendMessage("王五", "王五", "发我一下资料？", "群甲")
        group_friends.ingest_group_friend_messages(self.db, [msg], captured_at=stamp)
        digest = maintenance.daily_followup_digest(self.db, now=self.now)
        self.assertEqual(digest["hot_unfulfilled"], [])
        self.assertEqual([(i["name"], i["action_kind"]) for i in digest["top_actions"]],
                         [("张三", "unreplied_incoming")])
        self.assertNotIn("群甲", str(digest))

    def test_completed_evidence_and_old_promise_do_not_resurface(self):
        from unittest.mock import patch
        self._add("张三", "我：明天发给你资料", self.now.isoformat())
        self._add("李四", "我：明天发给你资料", "2026-12-20T10:00:00+08:00")
        self._add("李四", "李四：好的收到", self.now.isoformat())
        directory = maintenance.read_directory(self.db)
        card = next(c for c in directory["crm"]["contacts"] if c["name"] == "张三")
        directory["crm"]["tasks"] = [dict(status="done", primary_message=card["timeline"][-1]["evidence_id"])]
        with patch.object(maintenance, "read_directory", return_value=directory):
            digest = maintenance.daily_followup_digest(self.db, now=self.now)
        self.assertEqual(digest["top_actions"], [])

    def test_confirmed_deadline_outside_chat_window_and_priority(self):
        from unittest.mock import patch
        stamp = self.now.isoformat()
        self._add("张三", "张三：方便聊聊吗？", stamp)
        self._add("李四", "李四：可以吗？", stamp)
        self._set_profile("李四", priority="核心")
        directory = maintenance.read_directory(self.db)
        task = dict(name="王五", task_id=1, revision=1, title="发送报价", status="open",
                    stage="open", actor="me", due="2026-12-26")
        directory["crm"]["tasks"] = [task, dict(task, name="赵六", status="done")]
        with patch.object(maintenance, "read_directory", return_value=directory):
            result = maintenance.daily_followup_digest(self.db, now=self.now)
        self.assertEqual([i["name"] for i in result["top_actions"]], ["王五", "李四", "张三"])
        self.assertEqual(result["top_actions"][0]["task_id"], 1)

    def test_maintenance_due_supports_dunbar_defaults_custom_cadence_and_exempt(self):
        # 3-day custom cadence, 4 days ago -> due
        self._add("高热伙伴", "高热伙伴：下周我们再碰一下方案", "2026-12-21T15:00:00+08:00")
        self._set_profile("高热伙伴", priority="核心", cadence_days="3")

        # Default 核心 (7 days), 16 days ago -> cooling (ratio >= 2.0)
        self._add("核心客户", "核心客户：合同细节再沟通", "2026-12-09T15:00:00+08:00")
        self._set_profile("核心客户", priority="核心")

        # Default 重要 (14 days), 12 days ago -> due_soon (0.8 <= ratio < 1.0)
        self._add("重要朋友", "重要朋友：最近项目怎么样", "2026-12-13T15:00:00+08:00")
        self._set_profile("重要朋友", priority="重要")

        # Default 普通 (30 days), 5 days ago -> healthy
        self._add("普通同行", "普通同行：回头聊", "2026-12-20T15:00:00+08:00")

        # Exempt (cadence_days="0")
        self._add("免维护人", "免维护人：收到", "2026-10-01T15:00:00+08:00")
        self._set_profile("免维护人", cadence_days="0")

        # Reject invalid cadence_days
        with self.assertRaises(ValueError):
            self._set_profile("普通同行", cadence_days="999")

        res = maintenance.maintenance_due(self.db, now=self.now)
        self.assertEqual(res["summary"]["due_today"], 2)
        self.assertEqual(res["summary"]["cooling"], 1)
        self.assertEqual(res["summary"]["due_soon"], 1)
        self.assertEqual(res["summary"]["healthy"], 1)
        self.assertEqual(res["summary"]["exempt"], 1)

        by_name = {item["name"]: item for item in res["items"]}
        self.assertEqual(by_name["核心客户"]["health_state"], "cooling")
        self.assertEqual(by_name["核心客户"]["cadence_days"], 7)
        self.assertEqual(by_name["高热伙伴"]["health_state"], "due")
        self.assertEqual(by_name["高热伙伴"]["cadence_days"], 3)
        self.assertEqual(by_name["高热伙伴"]["cadence_source"], "custom")
        self.assertEqual([x["name"] for x in res["due_soon"]], ["重要朋友"])
        self.assertEqual([x["name"] for x in res["cooling"]], ["核心客户"])
        self.assertNotIn("免维护人", by_name)

    def test_cadence_int_snooze_hot_false_positive_and_link_guard(self):
        from wsa import identity
        # 1. Integer cadence_days accepted; bool rejected; direct crm.update works without ACTIVE.
        self._add("整数周期", "整数周期：你好", "2026-12-20T10:00:00+08:00")
        prof = workbuddy.call(self.db, "get_contact_profile", {"name": "整数周期"})
        crm.update(self.db, {
            "confirmed": True,
            "confirmation_text": crm.CONFIRM,
            "changes": [{"name": "整数周期", "version": prof["version"], "cadence_days": 3}],
        })
        prof2 = workbuddy.call(self.db, "get_contact_profile", {"name": "整数周期"})
        self.assertEqual(prof2["fields"]["cadence_days"], "3")
        with self.assertRaises(ValueError):
            self._set_profile("整数周期", cadence_days=True)

        # 2. Already-fulfilled outgoing message must not false-positive in hot_unfulfilled.
        self._add("已交付客户", "已交付客户：麻烦发下资料\n我：已经发给你了，请查收", "2026-12-25T13:00:00+08:00")
        # 2b. Benign reply ("好的谢谢") after our promise must NOT erase hot_unfulfilled.
        self._add("王五", "王五：怎么用呢\n我：稍晚拉群哈\n王五：好的谢谢", "2026-12-25T13:30:00+08:00")
        digest = maintenance.daily_followup_digest(self.db, {"days": 14}, now=self.now)
        hot_names = [x["name"] for x in digest["hot_unfulfilled"]]
        self.assertNotIn("已交付客户", hot_names)
        self.assertIn("王五", hot_names)

        # 3. Active snooze filters contact out of both digest and maintenance_due.
        workbuddy.call(self.db, "feedback", {
            "person_name": "整数周期",
            "action": "snooze",
            "until_at": "2026-12-28T15:00:00+08:00",
            "confirmed": True,
            "confirmation_text": "record local feedback",
        })
        digest2 = maintenance.daily_followup_digest(self.db, {"days": 14}, now=self.now)
        self.assertNotIn("整数周期", [x["name"] for x in digest2["recent_active_threads"]])
        maint2 = maintenance.maintenance_due(self.db, now=self.now)
        self.assertNotIn("整数周期", [x["name"] for x in maint2["items"]])

        # 4. link_contacts rejects group-like people rows.
        self._add("项目群（12）", "项目群（12）：群消息", "2026-12-25T10:00:00+08:00")
        with self.assertRaises(ValueError):
            workbuddy.call(self.db, "link_contacts", {
                "action": "link",
                "member_name": "项目群（12）",
                "primary_name": "已交付客户",
                "confirmed": True,
                "confirmation_text": identity.LINK_CONFIRM,
            })


if __name__ == "__main__":
    unittest.main()
