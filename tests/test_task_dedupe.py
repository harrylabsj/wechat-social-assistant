import _env_guard  # noqa: F401

from pathlib import Path
import sqlite3
import tempfile
import unittest

from wsa import crm, store, workbuddy
from wsa.contact_directory import read_directory


TITLE = "请安排人提供脱敏资料清单"


class CandidateTaskDedupeTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "social.db"
        store.ingest_capture(self.db, raw_text="张三：你好\n我：你好", contact_hint="张三",
                             source="manual", message_at="2026-12-21T16:30:00+08:00")
        store.ingest_capture(self.db, raw_text="张三：再发一次你好\n我：收到", contact_hint="张三",
                             source="manual", message_at="2026-12-21T18:45:00+08:00")
        with store.connect(self.db) as conn:
            person_id = conn.execute("select id from people where name='张三'").fetchone()[0]
            caps = [r[0] for r in conn.execute("select id from captures where person_id=? order by id", (person_id,))]
            self.assertEqual(len(caps), 2)
            self.cap1, self.cap2 = caps
            cur1 = conn.execute("""insert into commitments(fingerprint,owner_id,evidence,speaker,title,actor,status,revision,updated_at)
                values(?,?,?,'',?,'unknown','candidate',0,?)""",
                ("fp-dup-a", person_id, TITLE, TITLE, "2026-12-21T17:00:00+08:00"))
            self.tid1 = cur1.lastrowid
            cur2 = conn.execute("""insert into commitments(fingerprint,owner_id,evidence,speaker,title,actor,status,revision,updated_at)
                values(?,?,?,'',?,'unknown','candidate',0,?)""",
                ("fp-dup-b", person_id, TITLE + " ", TITLE + " ", "2026-12-21T18:00:00+08:00"))
            self.tid2 = cur2.lastrowid
            conn.execute("insert into commitment_sources(task_id,capture_id,slot) values(?,?,0)", (self.tid1, self.cap1))
            conn.execute("insert into commitment_sources(task_id,capture_id,slot) values(?,?,0)", (self.tid2, self.cap2))
            conn.commit()

    def test_read_side_dedupe_non_destructive_and_keeps_open_separate(self):
        before = self.db.read_bytes()
        matched = [t for t in read_directory(self.db)["crm"]["tasks"] if t["title"].strip() == TITLE]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["task_id"], self.tid1)

        q = workbuddy.call(self.db, "query_crm", {"view": "tasks"})
        qmatched = [t for t in q["items"] if t["title"].strip() == TITLE]
        self.assertEqual(len(qmatched), 1)
        self.assertEqual(self.db.read_bytes(), before, "read dedupe must not write to database")

        # A confirmed/open task with the same title is not silently merged with a candidate.
        with store.connect(self.db) as conn:
            conn.execute("update commitments set status='open' where id=?", (self.tid2,))
            conn.commit()
        both = [t for t in read_directory(self.db)["crm"]["tasks"] if t["title"].strip() == TITLE]
        self.assertEqual(len(both), 2)

    def test_scan_merges_candidates_on_schema8_without_crm22(self):
        with sqlite3.connect(self.db) as c:
            for t in ("crm22_evidence", "crm22_suggestions", "crm22_task_meta", "crm22_sources", "crm22_messages", "crm22_receipts"):
                c.execute(f"drop table {t}")
            c.execute("delete from schema_migrations where version >= 9")

        out = workbuddy.call(self.db, "scan_crm_tasks", {"confirmed": True, "confirmation_text": "extract private tasks"})
        self.assertIsInstance(out, dict)
        with sqlite3.connect(self.db) as c:
            self.assertEqual(c.execute("select max(version) from schema_migrations").fetchone()[0], 8)
            rows = c.execute("select id from commitments where trim(title)=? order by id", (TITLE,)).fetchall()
            self.assertEqual(len(rows), 1, "schema 8 scan must merge duplicate candidates")
            keep_id = rows[0][0]
            cids = {r[0] for r in c.execute("select capture_id from commitment_sources where task_id=?", (keep_id,))}
            self.assertTrue({self.cap1, self.cap2}.issubset(cids), "merged task keeps sources from both captures")
            self.assertEqual(c.execute("pragma foreign_key_check").fetchall(), [])
            self.assertEqual(c.execute("pragma integrity_check").fetchone()[0], "ok")

        matched = [t for t in read_directory(self.db)["crm"]["tasks"] if t["title"].strip() == TITLE]
        self.assertEqual(len(matched), 1)



    def test_repeated_screen_capture_does_not_reextract_settled_request(self):
        from wsa import commitments
        long_text = "张三：你那个链接发我一下呗 我研究一下看看适合我的产品销售不"
        cids = []
        for day in (20, 28):
            cid = store.ingest_capture(
                self.db, raw_text=long_text, contact_hint="张三", source="manual",
                captured_at=f"2026-12-{day:02d}T10:00:00+08:00", message_at=None, distinct=True,
            ).capture_id
            with store.connect(self.db) as conn:
                commitments.sync(conn, cid)
            cids.append(cid)
        with store.connect(self.db) as conn:
            rows = conn.execute("select id,status from commitments where title like '你那个链接%'").fetchall()
            self.assertEqual(len(rows), 1)
            tid = rows[0][0]
            linked = {r[0] for r in conn.execute("select capture_id from commitment_sources where task_id=?", (tid,))}
            self.assertTrue(set(cids).issubset(linked))
            conn.execute("update commitments set status='done' where id=?", (tid,))
            conn.commit()

        cid3 = store.ingest_capture(
            self.db, raw_text=long_text, contact_hint="张三", source="manual",
            captured_at="2026-12-30T10:00:00+08:00", message_at=None, distinct=True,
        ).capture_id
        with store.connect(self.db) as conn:
            commitments.sync(conn, cid3)
            rows = conn.execute("select id,status from commitments where title like '你那个链接%'").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][1], "done")

        cid4 = store.ingest_capture(
            self.db, raw_text="张三：另外把报价明细表格发我一份", contact_hint="张三", source="manual",
            captured_at="2026-12-30T11:00:00+08:00", message_at=None, distinct=True,
        ).capture_id
        with store.connect(self.db) as conn:
            commitments.sync(conn, cid4)
            total = conn.execute("select count(*) from commitments where owner_id=(select id from people where name='张三') and title like '你那个链接%'").fetchone()[0]
            self.assertEqual(total, 1)
            other = conn.execute("select count(*) from commitments where title like '%报价明细表格%'").fetchone()[0]
            self.assertEqual(other, 1)


if __name__ == "__main__":
    unittest.main()
