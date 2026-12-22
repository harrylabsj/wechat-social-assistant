import _env_guard  # noqa: F401

import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from wsa import task_extract, workbuddy
from wsa.contact_directory import read_directory
from wsa.store import connect, ingest_capture

REF = "2026-12-22T10:00:00+08:00"


class TaskExtractUnitTests(unittest.TestCase):
    def test_c01_to_c15_labels(self):
        fixture = json.loads((Path(__file__).parent / "fixtures/crm22_cases.json").read_text(encoding="utf-8"))
        for case in fixture["cases"]:
            if case["kind"] != "task":
                continue
            with self.subTest(case=case["id"]):
                result = task_extract.analyze_sequence(case["input"], case["direction"], REF)
                self.assertEqual(task_extract.case_label(result), case["expected"])

    def test_unknown_direction_and_no_date_kept_unknown(self):
        r = task_extract.analyze_sequence("请提交样稿。", "unknown", None)
        self.assertIsNone(r["due"])
        self.assertEqual(r["executor"], "unknown")


class TaskPipelineTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.db = self.root / "social.db"

    def call(self, op, **args):
        return workbuddy.call(self.db, op, args)

    def scan(self):
        return self.call("scan_crm_tasks", confirmed=True, confirmation_text="extract private tasks")

    def test_comma_question_promise_and_joint_land_in_candidates(self):
        ingest_capture(self.db, raw_text="张三：资料收到了，麻烦你提交样品清单。", source="manual",
                       contact_hint="张三", message_at=REF)
        ingest_capture(self.db, raw_text="我：能请你周五前校对说明书吗？", source="manual",
                       contact_hint="李四", message_at=REF)
        ingest_capture(self.db, raw_text="王五：我下周一寄出样册。", source="manual",
                       contact_hint="王五", message_at=REF)
        ingest_capture(self.db, raw_text="我：明天九点在展馆见面。", source="manual",
                       contact_hint="赵六", message_at=REF)
        ingest_capture(self.db, raw_text="我：如果获批，我再联系场地。", source="manual",
                       contact_hint="孙七", message_at=REF)
        ingest_capture(self.db, raw_text="李四：你觉得这套配色好看吗？", source="manual",
                       contact_hint="李四", message_at=REF)

        first = self.scan()
        self.assertGreaterEqual(first["scanned"], 4)
        tasks = self.call("query_crm", view="tasks")["items"]
        self.assertEqual(len(tasks), 4, tasks)
        by_name = {}
        for t in tasks:
            by_name.setdefault(t["name"], []).append(t)
        self.assertEqual(len(tasks), 4)
        self.assertEqual(by_name["张三"][0]["followup_actor"], "me")
        self.assertIsNone(by_name["张三"][0]["due"])
        self.assertEqual(by_name["李四"][0]["followup_actor"], "other")
        self.assertEqual(by_name["李四"][0]["due"], "2026-12-25")
        self.assertEqual(by_name["王五"][0]["followup_actor"], "other")
        self.assertEqual(by_name["王五"][0]["due"], "2026-12-28")
        joint = by_name["赵六"][0]
        self.assertTrue(joint["joint"])
        self.assertEqual(joint["due"], "2026-12-23")

        second = self.scan()
        self.assertEqual(second["added"], 0)
        self.assertEqual(self.call("query_crm", view="tasks")["total"], 4)

        assignee_filter = self.call("query_crm", view="tasks", assignee="me")["items"]
        self.assertEqual({t["name"] for t in assignee_filter}, {"张三"})
        joint_filter = self.call("query_crm", view="tasks", joint=True)["items"]
        self.assertEqual({t["name"] for t in joint_filter}, {"赵六"})

    def test_historical_meeting_not_counted_overdue_and_ignored_not_reopened(self):
        ingest_capture(self.db, raw_text="我：上周一上午九点碰面。", source="manual",
                       contact_hint="张三", message_at=REF)
        self.scan()
        items = self.call("query_crm", view="tasks")["items"]
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0]["historical_review"])
        self.assertNotEqual(items[0]["stage"], "overdue")

        item = items[0]
        self.call("update_commitment", task_id=item["task_id"], revision=item["revision"], action="ignore",
                  confirmed=True, confirmation_text="update local commitment")
        self.scan()
        tasks = self.call("query_crm", view="tasks", status="candidate")["items"]
        self.assertFalse(any(t["task_id"] == item["task_id"] and t["status"] == "candidate" for t in tasks))
        with connect(self.db) as conn:
            state = conn.execute("select status from commitments where id=?", (item["task_id"],)).fetchone()[0]
            self.assertEqual(state, "ignored")

    def test_source_delete_cleans_meta_and_evidence_index(self):
        cap = ingest_capture(self.db, raw_text="张三：材料收到了，麻烦你提交样品清单。", source="manual",
                             contact_hint="张三", message_at=REF)
        self.scan()
        self.assertEqual(self.call("query_crm", view="tasks")["total"], 1)
        with connect(self.db) as conn:
            self.assertGreater(conn.execute("select count(*) from crm22_messages").fetchone()[0], 0)
            self.assertGreater(conn.execute("select count(*) from crm22_task_meta").fetchone()[0], 0)
        with connect(self.db) as conn:
            conn.execute("delete from captures where id=?", (cap.capture_id,))
        self.assertEqual(self.call("query_crm", view="tasks")["total"], 0)
        self.assertIsNone(read_directory(self.db, name="张三")["contact"])
        self.scan()
        with connect(self.db) as conn:
            self.assertEqual(conn.execute("select count(*) from crm22_sources").fetchone()[0], 0)
            self.assertEqual(conn.execute("select count(*) from crm22_messages").fetchone()[0], 0)
            self.assertEqual(conn.execute("pragma foreign_key_check").fetchall(), [])


if __name__ == "__main__":
    unittest.main()
