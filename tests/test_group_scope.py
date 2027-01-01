import _env_guard  # noqa: F401

import json
from pathlib import Path
import tempfile
import unittest

from wsa import commitments, crm, group_friends, store, task_extract, workbuddy


class GroupScopeUnitTests(unittest.TestCase):
    def test_group_task_scope_rules(self):
        self.assertEqual(
            task_extract.group_task_scope("＠孟子皓妈妈 @王佳音妈妈 ＠沣 各位家长请看上面是否意愿参加2027医保通知"),
            "skip",
        )
        self.assertEqual(task_extract.group_task_scope("各位家长，参加请在本群接龙"), "skip")
        self.assertEqual(task_extract.group_task_scope("@所有人 请各位家长确认"), "skip")
        self.assertEqual(task_extract.group_task_scope("我明天提交方案。"), "self_pledge")
        self.assertEqual(
            task_extract.group_task_scope("@别人 麻烦把资料发我", self_names=["东哥"]),
            "skip",
        )
        self.assertEqual(
            task_extract.group_task_scope("@东哥 麻烦把产品资料链接发我一下", self_names=["东哥"]),
            "to_user",
        )
        self.assertEqual(
            task_extract.group_task_scope("麻烦你把合同核对一下", self_names=["东哥"]),
            "to_user",
        )


class GroupScopeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "data" / "social.db"
        self.db.parent.mkdir(parents=True)
        store.init_db(self.db, upgrade=True)
        (self.db.parent / "settings.json").write_text(
            json.dumps({"self_names": ["测试本人"]}, ensure_ascii=False), encoding="utf-8"
        )
        store.ingest_capture(self.db, raw_text="张三：你好", contact_hint="张三", source="manual",
                             message_at="2026-12-28T10:00:00+08:00", distinct=True)
        # Register other group members as known local people for group ingestion.
        for other in ("翟秀娟", "孟子皓妈妈"):
            store.ingest_capture(self.db, raw_text=f"{other}：你好呀", contact_hint=other, source="manual",
                                 message_at="2026-12-28T10:01:00+08:00", distinct=True)

    def ingest_group(self, speaker, body, group="高二1班家长群1", at="2026-12-28T18:56:00+08:00"):
        res = group_friends.ingest_group_friend_messages(
            self.db, [group_friends.GroupFriendMessage(speaker, speaker, body, group, "18:56")],
            captured_at=at,
        )
        return res

    def commitments_for(self, name):
        with store.connect(self.db) as conn:
            return conn.execute(
                "select c.id, c.title, c.status from commitments c join people p on p.id=c.owner_id where p.name=? order by c.id",
                (name,),
            ).fetchall()

    def test_others_mentions_and_broadcasts_not_extracted_and_old_rows_filtered(self):
        # New extractions must all be skipped.
        self.ingest_group("翟秀娟", "@孟子皓妈妈 @王佳音妈妈 ＠沣 各位家长请看上面是否意愿参加2027医保通知，请在本群接龙", at="2026-12-28T18:56:00+08:00")
        self.ingest_group("翟秀娟", "＠孟子皓妈妈 @王佳音妈妈 ＠沣 各位家长请看上面是否意愿参加2027医保通知", at="2026-12-28T18:57:00+08:00")
        self.ingest_group("翟秀娟", "各位家长，请在本群接龙", at="2026-12-28T18:58:00+08:00")
        self.assertEqual(self.commitments_for("翟秀娟"), [])

        # Simulate pre-existing stored candidates (from before the rule) and verify read projection filters them non-destructively.
        with store.connect(self.db) as conn:
            owner = conn.execute("select id from people where name='翟秀娟'").fetchone()[0]
            old = conn.execute(
                "insert into commitments(fingerprint,owner_id,evidence,speaker,title,actor,status,revision,updated_at) values(?,?,?,'',?,'unknown','candidate',0,?)",
                ("legacy-fp-group-1", owner, "@孟子皓妈妈 各位家长请看", "@孟子皓妈妈 各位家长请看", "2026-12-28T18:56:00+08:00"),
            ).lastrowid
            cid = conn.execute("select id from captures where person_id=? order by id desc limit 1", (owner,)).fetchone()[0]
            conn.execute("insert into commitment_sources(task_id,capture_id,slot) values(?,?,0)", (old, cid))
            conn.commit()
        before = self.db.read_bytes()
        tasks = [t for t in workbuddy.call(self.db, "query_crm", {"view": "tasks"})["items"] if t["name"] == "翟秀娟"]
        self.assertFalse([t for t in tasks if t["status"] == "candidate"], tasks)
        self.assertEqual(self.db.read_bytes(), before, "projection must not write to database")

    def test_explicit_at_self_or_assignment_extracted_and_deduped(self):
        self.ingest_group("翟秀娟", "@测试本人 麻烦把产品链接发我一下", at="2026-12-28T19:00:00+08:00")
        # Fullwidth @ variant on next day with different anchor-less capture -> still one task.
        self.ingest_group("翟秀娟", "＠测试本人 麻烦把产品链接发我一下", at="2026-12-29T09:00:00+08:00")
        rows = self.commitments_for("翟秀娟")
        self.assertEqual(len(rows), 1, rows)
        self.assertNotIn("@", rows[0][1])
        self.assertIn("产品链接", rows[0][1])
        tasks = [t for t in workbuddy.call(self.db, "query_crm", {"view": "tasks"})["items"]
                 if t["name"] == "翟秀娟" and t["status"] == "candidate"]
        self.assertEqual(len(tasks), 1, tasks)
        self.assertEqual(tasks[0]["group_name"], "高二1班家长群1")

    def test_friend_self_pledge_still_tracked_as_group_task(self):
        self.ingest_group("翟秀娟", "我明天提交方案。", group="项目群", at="2026-12-28T20:00:00+08:00")
        tasks = [t for t in workbuddy.call(self.db, "query_crm", {"view": "tasks"})["items"]
                 if t["name"] == "翟秀娟" and t["status"] == "candidate"]
        self.assertEqual(len(tasks), 1, tasks)
        self.assertEqual(tasks[0]["group_name"], "项目群")


if __name__ == "__main__":
    unittest.main()
