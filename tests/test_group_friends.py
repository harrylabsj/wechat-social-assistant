import _env_guard  # noqa: F401

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from wsa import crm, group_friends, maintenance, watch_service, workbuddy
from wsa.contact_directory import read_directory
from wsa.observations import OCRObservation
from wsa.store import connect, ingest_capture, init_db, now_iso


class GroupFriendsTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.db = Path(self.folder.name) / "social.db"
        init_db(self.db, upgrade=True)
        # Existing local contacts (known friends)
        ingest_capture(self.db, raw_text="张三：下周一起吃个饭", contact_hint="张三", source="manual")
        ingest_capture(self.db, raw_text="李四：收到", contact_hint="李四", source="manual")
        # Hidden contact must NOT be captured from groups (use declared placeholder name 王五)
        ingest_capture(self.db, raw_text="王五：你好", contact_hint="王五", source="manual")
        workbuddy.call(self.db, "set_contact_visibility", {
            "name": "王五",
            "visible": False,
            "confirmed": True,
            "confirmation_text": crm.VISIBILITY_CONFIRM,
        })

    def test_dedupe_is_scoped_and_source_write_atomic(self):
        stamp = now_iso()
        body = "怎么用这个软件？"

        def private():
            return ingest_capture(self.db, raw_text="张三：" + body, contact_hint="张三",
                                  source="manual", captured_at=stamp)

        def group(name):
            msg = group_friends.GroupFriendMessage("张三", "张三", body, name)
            return group_friends.ingest_group_friend_messages(self.db, [msg], captured_at=stamp)

        private_id = private().capture_id
        for name in ("群甲", "群乙"):
            self.assertEqual(group(name)["inserted"], 1)
        self.assertEqual(group("群甲")["duplicates"], 1)
        self.assertEqual(private().capture_id, private_id)
        with connect(self.db) as conn:
            sources = group_friends.group_source_map(conn)
            self.assertNotIn(private_id, sources)
            self.assertCountEqual(sources.values(), ["群甲", "群乙"])
            conn.execute("""create trigger reject_source before insert on capture_group_sources
                            begin select raise(abort, 'test rollback'); end""")
            count = conn.execute("select count(*) from captures").fetchone()[0]
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            group("群丙")
        with connect(self.db) as conn:
            self.assertEqual(conn.execute("select count(*) from captures").fetchone()[0], count)

    def test_read_only_provenance_check(self):
        from tools.check_group_sources import check
        self.assertEqual(check(self.db)["suspect_count"], 0)
        with connect(self.db) as conn:
            group_friends.ensure_group_sources_table(conn)
            conn.execute("insert into capture_group_sources values(1, '群甲')")
        result = check(self.db)
        self.assertEqual(result["needs_review"], [{"capture_id": 1, "reason": "source_backend_mismatch"}])
        self.assertEqual(result["modified"], 0)
        self.assertNotIn("张三", str(result))
        self.assertEqual(check(self.db), result)

    def test_alias_collision_and_hidden_card_are_skipped(self):
        with connect(self.db) as conn:
            conn.execute("create table contact_friend_cards(person_id integer, nickname text, remark text)")
            conn.execute("insert into contact_friend_cards select id, '同名', name from people")
            conn.execute("update contact_friend_cards set nickname='隐身别名' where remark='王五'")
        known = group_friends.load_known_friends(self.db)
        self.assertNotIn("同名", known)
        self.assertNotIn("隐身别名", known)
        self.assertEqual(known["张三"], "张三")

    def test_group_header_does_not_absorb_pinned_message(self):
        for suffix in ("wide", "title"):
            source = f"right-{suffix}@0.25"
            pinned = OCRObservation("置顶：讨论下周安排", .99, .26, .91, .24, .02, source=source)
            title = OCRObservation("项目组(4)", .99, .27, .96, .12, .02, source=source)
            self.assertEqual(group_friends.extract_group_name([pinned, title]), "项目组")
            private = OCRObservation("小李", .99, .27, .96, .12, .02, source=source)
            self.assertIsNone(group_friends.extract_group_name([private, OCRObservation(
                "群公告", .99, .26, .91, .24, .02, source=source)]))

    def test_repeated_view_after_resize(self):
        def ingest(group, anchor, stamp, body="确认"):
            msg = group_friends.GroupFriendMessage("张三", "张三", body, group, anchor)
            return group_friends.ingest_group_friend_messages(
                self.db, [msg], captured_at="2026-12-30T"+stamp+"+08:00")["inserted"]
        self.assertEqual(ingest("置顶...>项目 讨论组", None, "10:01:00"), 1)
        self.assertEqual(ingest("项目 讨论组", None, "10:01:01"), 0)
        self.assertEqual(ingest("项目讨论组(4)公告...>", None, "10:01:00", "早"), 1)
        self.assertEqual(ingest("项目讨论组", None, "10:01:05", "早"), 0)
        self.assertEqual(ingest("项目讨论组", "10:00", "10:01:10"), 0)
        self.assertEqual(ingest("另一组", "10:00", "10:01:15"), 1)
        self.assertEqual(ingest("另一组", "10:01", "10:01:20"), 1)
        self.assertEqual(ingest("项目讨论组", None, "10:05:00"), 1)
        self.assertEqual(ingest("项目讨论组", None, "10:05:01", "不确认"), 1)

    def test_extract_group_name_from_header_passes(self):
        top = [
            OCRObservation("AI蓝军(128)", 0.99, 0.30, 0.96, 0.12, 0.02, source="right-wide@0.28"),
            OCRObservation("AI蓝军(128)", 0.99, 0.30, 0.96, 0.12, 0.02, source="right-title@0.28"),
        ]
        self.assertEqual(group_friends.extract_group_name(top), "AI蓝军")

        # Private chat header has no group marker -> returns None
        priv = [OCRObservation("张三", 0.99, 0.30, 0.96, 0.06, 0.02, source="right-wide@0.28")]
        self.assertIsNone(group_friends.extract_group_name(priv))

    def test_only_known_friends_captured_and_tagged_across_views(self):
        known = group_friends.load_known_friends(self.db)
        self.assertIn("张三", known)
        self.assertIn("李四", known)
        self.assertNotIn("王五", known)

        body_obs = [
            OCRObservation("10:30", 0.99, 0.58, 0.88, 0.06, 0.018, source="vision-right-body"),
            # Known friend 张三 speaks (2 wrapped lines)
            OCRObservation("张三", 0.99, 0.34, 0.83, 0.05, 0.018, source="vision-right-body"),
            OCRObservation("大家下午三点开个短会同步一下最新方案进度", 0.99, 0.34, 0.79, 0.38, 0.022, source="vision-right-body"),
            OCRObservation("我先把文档发群里", 0.99, 0.34, 0.76, 0.18, 0.022, source="vision-right-body"),
            # Unknown group member speaks -> must be ignored completely
            OCRObservation("陌生路人甲", 0.99, 0.34, 0.67, 0.08, 0.018, source="vision-right-body"),
            OCRObservation("好的收到，我准时参加", 0.99, 0.34, 0.63, 0.20, 0.022, source="vision-right-body"),
            # Hidden contact speaks -> must be ignored
            OCRObservation("王五", 0.99, 0.34, 0.54, 0.08, 0.018, source="vision-right-body"),
            OCRObservation("我也会来", 0.99, 0.34, 0.50, 0.12, 0.022, source="vision-right-body"),
            # Known friend 李四 speaks
            OCRObservation("李四", 0.99, 0.34, 0.41, 0.05, 0.018, source="vision-right-body"),
            OCRObservation("没问题，三点见", 0.99, 0.34, 0.37, 0.16, 0.022, source="vision-right-body"),
        ]

        msgs = group_friends.extract_group_friend_messages(body_obs, "AI蓝军", known, pane_left=0.28)
        self.assertEqual([m.person_name for m in msgs], ["张三", "李四"])
        self.assertEqual(msgs[0].group_name, "AI蓝军")
        self.assertIn("方案进度", msgs[0].body)
        self.assertIn("发群里", msgs[0].body)
        self.assertEqual(msgs[1].body, "没问题，三点见")

        # Persist and verify deduplication on re-ingest
        stamp = now_iso()
        res1 = group_friends.ingest_group_friend_messages(self.db, msgs, captured_at=stamp)
        self.assertEqual(res1["inserted"], 2)
        res2 = group_friends.ingest_group_friend_messages(self.db, msgs, captured_at=stamp)
        self.assertEqual(res2["inserted"], 0)
        self.assertEqual(res2["duplicates"], 2)

        # Group itself and unknown member are NEVER created as contacts
        with connect(self.db) as conn:
            names = {r[0] for r in conn.execute("select name from people")}
            self.assertNotIn("AI蓝军", names)
            self.assertNotIn("陌生路人甲", names)

        # Directory & detail timeline tag the group name
        directory = read_directory(self.db)
        contact_names = {c["name"] for c in directory["crm"]["contacts"]}
        self.assertEqual(contact_names, {"张三", "李四"})
        zs_card = next(c for c in directory["crm"]["contacts"] if c["name"] == "张三")
        self.assertIn("[群聊：AI蓝军]", zs_card["summary"])

        zs_detail = read_directory(self.db, name="张三")["contact"]
        grp_events = [e for e in zs_detail["timeline"] if e.get("group_name") == "AI蓝军"]
        self.assertEqual(len(grp_events), 1)
        self.assertIn("方案进度", grp_events[0]["summary"])

        # search_messages finds by text or group name and returns group_name
        hits = workbuddy.call(self.db, "search_messages", {"query": "AI蓝军"})["items"]
        self.assertTrue(any(h["name"] == "张三" and h.get("group_name") == "AI蓝军" for h in hits))

        # recent_messages returns group_name
        recent = workbuddy.call(self.db, "recent_messages", {})["items"]
        self.assertTrue(any(r["name"] == "张三" and r.get("group_name") == "AI蓝军" for r in recent))

        # Group evidence stays searchable but must not drive a private follow-up.
        digest = maintenance.daily_followup_digest(self.db, {"days": 14})
        zs_thread = next(t for t in digest["recent_active_threads"] if t["name"] == "张三")
        self.assertFalse(any(b.get("group_name") for b in zs_thread["recent_messages"]))
        self.assertNotIn("AI蓝军", str(digest["top_actions"]))

    def test_watch_service_try_ingest_group_friends_fallback(self):
        frame = Path(self.folder.name) / "group.png"
        frame.write_bytes(b"fake-png")
        default_policy = watch_service._policy(self.db)
        self.assertTrue(default_policy["capture_group_friends"])
        disabled_policy = dict(default_policy, capture_group_friends=False)
        body_obs = (
            OCRObservation("张三", 0.99, 0.34, 0.83, 0.05, 0.018, source="vision-right-body"),
            OCRObservation("群里同步一个重要进展", 0.99, 0.34, 0.79, 0.22, 0.022, source="vision-right-body"),
        )
        with patch.object(watch_service, "_allowed", return_value=True), \
                patch("wsa.ocr.ocr_group_window", return_value=("产品共创群", 0.28, body_obs)):
            self.assertIsNone(watch_service._try_ingest_group_friends(self.db, "sess", disabled_policy, frame, now_iso()))
            outcome = watch_service._try_ingest_group_friends(self.db, "sess", default_policy, frame, now_iso())
        self.assertEqual(outcome, "group:1:0")
        zs_detail = read_directory(self.db, name="张三")["contact"]
        self.assertTrue(any(e.get("group_name") == "产品共创群" for e in zs_detail["timeline"]))

    def test_tightly_spaced_unknown_member_never_merges_into_previous_friend(self):
        known = group_friends.load_known_friends(self.db)
        # Test punctuated nickname, near-equal height (0.0205 vs 0.022), and 17-char nickname.
        for label, h in (
            ("陌生路人甲", 0.018),
            ("陌生路人甲：李明", 0.018),
            ("陌生路人乙", 0.0205),
            ("十七个字的超长陌生群成员昵称测试啊", 0.018),
        ):
            body_obs = [
                OCRObservation("张三", 0.99, 0.34, 0.83, 0.05, 0.018, source="vision-right-body"),
                OCRObservation("大家下午三点开个短会", 0.99, 0.34, 0.79, 0.25, 0.022, source="vision-right-body"),
                OCRObservation(label, 0.99, 0.34, 0.762, 0.12, h, source="vision-right-body"),
                OCRObservation("好的收到，我准时参加", 0.99, 0.34, 0.73, 0.22, 0.022, source="vision-right-body"),
            ]
            msgs = group_friends.extract_group_friend_messages(body_obs, "AI蓝军", known, pane_left=0.28)
            self.assertEqual(len(msgs), 1, label)
            self.assertEqual(msgs[0].person_name, "张三")
            self.assertEqual(msgs[0].body, "大家下午三点开个短会", label)
            self.assertNotIn(label, msgs[0].body)
            self.assertNotIn("准时参加", msgs[0].body)

    def test_group_dedupe_beyond_two_minutes_multiline_and_task_group_tag(self):
        known = group_friends.load_known_friends(self.db)
        # 1. Multiline speech with 0.018 vertical gap (e.g. ~14px on 800px tall window) must NOT truncate.
        body_obs = [
            OCRObservation("10:30", 0.99, 0.58, 0.89, 0.06, 0.018, source="vision-right-body"),
            OCRObservation("张三", 0.99, 0.34, 0.85, 0.05, 0.018, source="vision-right-body"),
            OCRObservation("第一行说方案的整体框架和思路", 0.99, 0.34, 0.81, 0.36, 0.022, source="vision-right-body"),
            OCRObservation("第二行补充具体排期和里程碑", 0.99, 0.34, 0.77, 0.36, 0.022, source="vision-right-body"),
            OCRObservation("我明天上午十点把报价单发给你", 0.99, 0.34, 0.73, 0.36, 0.022, source="vision-right-body"),
        ]
        msgs = group_friends.extract_group_friend_messages(body_obs, "项目推进群", known, pane_left=0.28)
        self.assertEqual(len(msgs), 1)
        self.assertIn("第一行说方案", msgs[0].body)
        self.assertIn("第二行补充具体排期", msgs[0].body)
        self.assertIn("报价单发给你", msgs[0].body)

        # 2. Re-ingesting the same anchored group message 5 minutes later (>120s) must deduplicate.
        r1 = group_friends.ingest_group_friend_messages(self.db, msgs, captured_at="2026-12-25T10:35:00+08:00")
        self.assertEqual(r1["inserted"], 1)
        r2 = group_friends.ingest_group_friend_messages(self.db, msgs, captured_at="2026-12-25T10:40:00+08:00")
        self.assertEqual(r2["inserted"], 0)
        self.assertEqual(r2["duplicates"], 1)

        # 2b. Genuine new unanchored short reply ("收到") 5 minutes later must NOT be dropped.
        short_msg = [group_friends.GroupFriendMessage("张三", "张三", "收到", "项目推进群", None)]
        s1 = group_friends.ingest_group_friend_messages(self.db, short_msg, captured_at="2026-12-25T10:35:00+08:00")
        self.assertEqual(s1["inserted"], 1)
        s2 = group_friends.ingest_group_friend_messages(self.db, short_msg, captured_at="2026-12-25T10:40:00+08:00")
        self.assertEqual(s2["inserted"], 1)

        # 3. Any task extracted from a group message carries group_name.
        tasks = workbuddy.call(self.db, "query_crm", {"view": "tasks"})["items"]
        grp_tasks = [t for t in tasks if t.get("group_name") == "项目推进群"]
        self.assertTrue(grp_tasks)

        # 4. Policy toggle capture_group_friends=False disables group capture.
        frame = Path(self.folder.name) / "g2.png"
        frame.write_bytes(b"fake-png")
        policy = dict(watch_service._policy(self.db), capture_group_friends=False)
        with patch.object(watch_service, "_allowed", return_value=True):
            self.assertIsNone(watch_service._try_ingest_group_friends(self.db, "sess", policy, frame, now_iso()))


if __name__ == "__main__":
    unittest.main()
