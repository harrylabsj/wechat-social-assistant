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
        # 2. Incoming invitation unanswered
        self._add("郭伟", "郭伟：1月9日周六CIO沙龙邀请你来参加，方便报名吗？", "2026-12-22T16:00:00+08:00")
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
        self.assertNotIn("免维护人", by_name)


if __name__ == "__main__":
    unittest.main()
