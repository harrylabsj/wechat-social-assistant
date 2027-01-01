import _env_guard  # noqa: F401

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from wsa import commitments, crm, crm_review, direct, identity, memory_cards, workbuddy
from wsa.observations import OCRObservation
from wsa.store import connect, init_db


class ContactVisibilityAndTaskProgressTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.db = Path(self.folder.name) / "social.db"
        init_db(self.db, upgrade=True)
        workbuddy.call(self.db, "add_transcript", {
            "name": "张三",
            "content": "我：明天我把方案发给你。\n张三：好的，辛苦发我看看。",
            "message_at": "2026-12-24T10:00:00+08:00",
            "confirmed": True,
            "confirmation_text": "save provided transcript",
        })
        workbuddy.call(self.db, "add_transcript", {
            "name": "李四",
            "content": "我：明天我把合同发给你。\n李四：收到。",
            "message_at": "2026-12-24T11:00:00+08:00",
            "confirmed": True,
            "confirmation_text": "save provided transcript",
        })

    def test_hide_and_restore_contact_across_views_without_deleting_data(self):
        # Must require explicit confirmation.
        with self.assertRaises(ValueError):
            workbuddy.call(self.db, "set_contact_visibility", {"name": "张三", "visible": False})

        res = workbuddy.call(self.db, "set_contact_visibility", {
            "name": "张三",
            "visible": False,
            "reason": "不再需要跟进",
            "confirmed": True,
            "confirmation_text": crm.VISIBILITY_CONFIRM,
        })
        self.assertEqual(res["name"], "张三")
        self.assertFalse(res["visible"])
        self.assertTrue(res["changed"])
        self.assertTrue(res["hidden_at"])

        # Hidden from contacts, tasks, profile, search, commitments, and daily brief.
        contacts = workbuddy.call(self.db, "query_crm", {"view": "contacts"})
        self.assertEqual([c["name"] for c in contacts["items"]], ["李四"])
        tasks = workbuddy.call(self.db, "query_crm", {"view": "tasks"})
        self.assertTrue(all(t["name"] != "张三" for t in tasks["items"]))
        with self.assertRaises(ValueError):
            workbuddy.call(self.db, "get_contact_profile", {"name": "张三"})
        self.assertEqual(workbuddy.call(self.db, "search_contacts", {"query": "张三"})["items"], [])
        self.assertEqual(workbuddy.call(self.db, "search_messages", {"query": "方案"})["items"], [])
        listed = workbuddy.call(self.db, "list_commitments", {})
        self.assertTrue(all(t["name"] != "张三" for t in listed["items"]))
        brief = workbuddy.call(self.db, "get_daily_brief", {})
        self.assertTrue(all(item["name"] != "张三" for item in brief["items"]))

        # Listed in hidden contacts and raw captures preserved in DB.
        hidden = workbuddy.call(self.db, "list_hidden_contacts", {})
        self.assertEqual(hidden["total"], 1)
        self.assertEqual(hidden["items"][0]["name"], "张三")
        self.assertEqual(hidden["items"][0]["reason"], "不再需要跟进")
        with connect(self.db) as conn:
            self.assertGreater(conn.execute("select count(*) from captures").fetchone()[0], 0)
        with connect(self.db) as conn:
            memory_cards.install(conn)
        with self.assertRaises(ValueError):
            workbuddy.call(self.db, "get_memory_card", {"name": "张三"})
        with self.assertRaises(ValueError):
            workbuddy.call(self.db, "update_memory_card", {
                "name": "张三", "action": "add", "category": "other", "content": "不应写入",
                "confirmed": True, "confirmation_text": memory_cards.CONFIRM,
            })

        # Restore visibility.
        restored = workbuddy.call(self.db, "set_contact_visibility", {
            "name": "张三",
            "visible": True,
            "confirmed": True,
            "confirmation_text": crm.VISIBILITY_CONFIRM,
        })
        self.assertTrue(restored["visible"])
        self.assertTrue(restored["changed"])
        contacts_after = workbuddy.call(self.db, "query_crm", {"view": "contacts"})
        self.assertEqual({c["name"] for c in contacts_after["items"]}, {"张三", "李四"})
        self.assertEqual(workbuddy.call(self.db, "list_hidden_contacts", {})["total"], 0)
        self.assertIn("members", workbuddy.call(self.db, "get_memory_card", {"name": "张三"}))

    def test_update_task_progress_via_commitment_and_crm_review(self):
        tasks = workbuddy.call(self.db, "query_crm", {"view": "tasks"})["items"]
        self.assertGreaterEqual(len(tasks), 2)
        zhang_task = next(t for t in tasks if t["name"] == "张三")
        li_task = next(t for t in tasks if t["name"] == "李四")

        # Update progress directly via update_commitment.
        updated = workbuddy.call(self.db, "update_commitment", {
            "task_id": zhang_task["task_id"],
            "revision": zhang_task["revision"],
            "action": "progress",
            "actor": "me",
            "progress_status": "in_progress",
            "progress_note": "已整理初稿，待明早复核后发出",
            "confirmed": True,
            "confirmation_text": commitments.CONFIRMATION,
        })
        self.assertEqual(updated["status"], "open")
        self.assertEqual(updated["progress_status"], "in_progress")
        self.assertEqual(updated["progress_note"], "已整理初稿，待明早复核后发出")

        # Verify readback in both query_crm(view="tasks") and list_commitments.
        crm_tasks = workbuddy.call(self.db, "query_crm", {"view": "tasks"})["items"]
        refreshed = next(t for t in crm_tasks if t["task_id"] == zhang_task["task_id"])
        self.assertEqual(refreshed["status"], "open")
        self.assertEqual(refreshed["progress_status"], "in_progress")
        self.assertEqual(refreshed["progress_note"], "已整理初稿，待明早复核后发出")

        listed = workbuddy.call(self.db, "list_commitments", {"query": "张三"})["items"]
        self.assertEqual(listed[0]["progress_status"], "in_progress")
        self.assertEqual(listed[0]["progress_note"], "已整理初稿，待明早复核后发出")

        # Update progress via preview_crm_changes + apply_crm_changes (including action=progress and action=update).
        prev = workbuddy.call(self.db, "preview_crm_changes", {
            "items": [{
                "item_id": "t1",
                "task_id": zhang_task["task_id"],
                "revision": updated["revision"],
                "action": "progress",
                "progress_status": "waiting",
                "progress_note": "初稿已发，等待对方反馈",
            }]
        })
        self.assertEqual(prev["items"][0]["before"]["progress_status"], "in_progress")
        self.assertEqual(prev["items"][0]["after"]["progress_status"], "waiting")
        self.assertEqual(prev["items"][0]["after"]["progress_note"], "初稿已发，等待对方反馈")
        applied = workbuddy.call(self.db, "apply_crm_changes", {
            "preview_ref": prev["preview_ref"],
            "selected": ["t1"],
            "request_id": "req-progress-1",
            "confirmed": True,
            "confirmation_text": crm_review.APPLY_CONFIRM,
        })
        self.assertEqual(applied["written"], 1)

        crm_tasks2 = workbuddy.call(self.db, "query_crm", {"view": "tasks"})["items"]
        refreshed2 = next(t for t in crm_tasks2 if t["task_id"] == zhang_task["task_id"])
        self.assertEqual(refreshed2["progress_status"], "waiting")
        self.assertEqual(refreshed2["progress_note"], "初稿已发，等待对方反馈")

        # Confirm then complete syncs progress_status=done.
        confirmed = workbuddy.call(self.db, "update_commitment", {
            "task_id": li_task["task_id"],
            "revision": li_task["revision"],
            "action": "confirm",
            "actor": "me",
            "confirmed": True,
            "confirmation_text": commitments.CONFIRMATION,
        })
        done = workbuddy.call(self.db, "update_commitment", {
            "task_id": li_task["task_id"],
            "revision": confirmed["revision"],
            "action": "complete",
            "progress_note": "合同已发送并确认",
            "confirmed": True,
            "confirmation_text": commitments.CONFIRMATION,
        })
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["progress_status"], "done")
        self.assertEqual(done["progress_note"], "合同已发送并确认")

        # Reject invalid progress_status.
        with self.assertRaises(ValueError):
            workbuddy.call(self.db, "update_commitment", {
                "task_id": zhang_task["task_id"],
                "revision": refreshed2["revision"],
                "action": "progress",
                "progress_status": "invalid_state",
                "confirmed": True,
                "confirmation_text": commitments.CONFIRMATION,
            })

    def test_body_looks_like_group_catches_group_cues_without_false_positives(self):
        # Group chat with @mention and multiple distinct left sender nicknames
        group_rows = [
            OCRObservation("老婆", 1.0, 0.291, 0.788, 0.018, 0.014, "vision-right-body"),
            OCRObservation("骑车", 1.0, 0.299, 0.753, 0.020, 0.018, "vision-right-body"),
            OCRObservation("张昶", 0.5, 0.291, 0.661, 0.018, 0.016, "vision-right-body"),
            OCRObservation("老厉害了", 1.0, 0.292, 0.539, 0.078, 0.034, "vision-right-body"),
        ]
        self.assertTrue(direct.body_looks_like_group("AI 蓝军", group_rows))

        at_rows = [
            OCRObservation("@氦-3明天你留在家里", 1.0, 0.64, 0.26, 0.30, 0.024, "vision-right-body"),
        ]
        self.assertTrue(direct.body_looks_like_group("AI 蓝军", at_rows))

        # Private chat with email address and normal 1-on-1 messages must NOT be rejected.
        private_rows = [
            OCRObservation("我的邮箱是 test@example.com 发这里就行", 1.0, 0.30, 0.75, 0.28, 0.022, "vision-right-body"),
            OCRObservation("好的收到，明天发给你。", 1.0, 0.65, 0.68, 0.25, 0.022, "vision-right-body"),
        ]
        self.assertFalse(direct.body_looks_like_group("张三", private_rows))

    def test_link_and_unlink_contacts_merges_simplified_and_traditional_names(self):
        workbuddy.call(self.db, "add_transcript", {
            "name": "詩雯",
            "content": "詩雯：下周一起喝咖啡。",
            "message_at": "2026-12-24T12:00:00+08:00",
            "confirmed": True,
            "confirmation_text": "save provided transcript",
        })
        workbuddy.call(self.db, "add_transcript", {
            "name": "诗雯",
            "content": "诗雯：周三下午可以。",
            "message_at": "2026-12-24T13:00:00+08:00",
            "confirmed": True,
            "confirmation_text": "save provided transcript",
        })
        res = workbuddy.call(self.db, "link_contacts", {
            "action": "link",
            "member_name": "詩雯",
            "primary_name": "诗雯",
            "confirmed": True,
            "confirmation_text": identity.LINK_CONFIRM,
        })
        self.assertTrue(res["changed"])
        contacts = workbuddy.call(self.db, "query_crm", {"view": "contacts"})["items"]
        names = [c["name"] for c in contacts]
        self.assertIn("诗雯", names)
        self.assertNotIn("詩雯", names)
        links_list = workbuddy.call(self.db, "list_contact_links", {})
        self.assertEqual(links_list["total"], 1)
        self.assertEqual(links_list["items"][0]["member_name"], "詩雯")
        self.assertEqual(links_list["items"][0]["primary_name"], "诗雯")

        unlinked = workbuddy.call(self.db, "link_contacts", {
            "action": "unlink",
            "member_name": "詩雯",
            "confirmed": True,
            "confirmation_text": identity.LINK_CONFIRM,
        })
        self.assertTrue(unlinked["changed"])
        contacts_after = workbuddy.call(self.db, "query_crm", {"view": "contacts"})["items"]
        self.assertIn("詩雯", [c["name"] for c in contacts_after])
        self.assertIn("诗雯", [c["name"] for c in contacts_after])


if __name__ == "__main__":
    unittest.main()
