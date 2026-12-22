import _env_guard  # noqa: F401

import contextlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from wsa import cli, mcp_server, messages
from wsa.audit import delete_contact_data
from wsa.identity import change
from wsa.library import Library, search_messages
from wsa.observations import OCRObservation
from wsa.reviews import record_ocr_review, REVIEW_CONFIRMATION_TEXT
from wsa.store import connect, DatabaseMigrationError, ingest_capture, init_db, reset_memory, upgrade_copy


class MessageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.db = self.root / "主库" / "social.db"
        self.lib = Library(self.db)

    def add(self, text, at="2026-01-01T08:00:00+08:00", **kwargs):
        return ingest_capture(self.db, raw_text=text, contact_hint="张三", message_at=at, **kwargs)

    def history(self, stamp="2026年9月10日 10:00", extra=()):
        frame = [("演示聊天记录", .04, .91), ("李四", .13, .83), (stamp, .72, .83),
                 ("已收到材料", .13, .79), *extra]
        rows = tuple(OCRObservation(t,.99,x,y,.08,.02) for t,x,y in frame)
        return ingest_capture(self.db, raw_text="\n".join(r.text for r in rows), observations=rows,
                              interaction_at=None, distinct=True)

    def rows(self, sql):
        with connect(self.db) as conn:
            return [tuple(r) for r in conn.execute(sql)]

    def test_time_order_separate_from_capture_order_and_month(self):
        self.add("较新消息", "2026-02-01T09:00:00+08:00", captured_at="2026-10-01T12:00:00+08:00")
        self.add("补采旧消息", captured_at="2026-11-01T12:00:00+08:00")
        self.assertEqual(search_messages(self.db)["items"][0]["body"], "较新消息")
        self.assertEqual(search_messages(self.db, sort="capture")["items"][0]["body"], "补采旧消息")
        self.assertEqual(search_messages(self.db, month="2026-11")["total"], 1)
        self.assertEqual(search_messages(self.db, month="2026-01")["total"], 0)

    def test_normalized_overlap_retains_occurrences_and_raw_evidence(self):
        self.history()
        self.history("2026/09/10 10:00", [("李四",.13,.6),("2026/09/10 10:00",.72,.6),("已收到材料",.13,.55)])
        self.history("2026年2月30日 10:00")
        self.assertEqual(self.rows("select count(*) from message_records"), [(3,)])
        page = search_messages(self.db, "收到材料")
        self.assertEqual(page["total"], 2)
        self.assertEqual(len({r["slot"] for r in page["items"]}), 2)
        for row in page["items"]:
            self.assertEqual(row["speaker"], "李四")
            self.assertTrue(row["message_at"].startswith("2026-09-10T10:00"))
            self.assertIn("已收到材料", self.lib.evidence({"id":row["id"],"source":0})["original"])
        self.assertEqual(self.lib.search({"zone":"正文"})["total"], 3)

    def test_review_correct_speaker_reject_and_incremental_writes(self):
        self.history()
        self.add("无关记录")
        stable = self.rows("select id from library_documents where capture_id=2")
        oid = self.rows("select id from ocr_observations where text='已收到材料'")[0][0]
        kwargs = dict(observation_id=oid, confirmed=True, confirmation_text=REVIEW_CONFIRMATION_TEXT)
        with patch.object(messages, "rebuild", side_effect=AssertionError("full rebuild")):
            record_ocr_review(self.db, action="correct", corrected_text="合同已签收", corrected_speaker="王五", **kwargs)
            self.assertEqual(search_messages(self.db, "已收到材料")["total"], 0)
            self.assertEqual(search_messages(self.db, "合同已签收")["items"][0]["speaker"], "王五")
            record_ocr_review(self.db, action="reject", **kwargs)
            self.assertEqual(search_messages(self.db, "合同已签收")["total"], 0)
            self.assertEqual(stable, self.rows("select id from library_documents where capture_id=2"))

    def test_virtual_links_and_assignment(self):
        self.add("项目蓝色资料")
        ingest_capture(self.db, raw_text="另一条", contact_hint="李四")
        row = self.lib.search({"zone":"正文","query":"蓝色"})["items"][0]
        change(self.db, dict(row, action="link", name="李四", confirmed=True))
        item = search_messages(self.db, "李四")["items"][0]
        self.assertEqual((item["name"], item["owner"]), ("李四", "张三"))
        self.assertEqual(self.rows("select owner_id,contact_id from message_records"), [(1,2)])
        linked = self.lib.search({"zone":"正文","query":"蓝色"})["items"][0]
        change(self.db, dict(linked, action="unlink", confirmed=True))
        self.assertEqual(search_messages(self.db, "李四")["total"], 0)
        change(self.db, dict(row, action="assign", name="王五", confirmed=True))
        self.assertEqual(search_messages(self.db, "王五")["total"], 1)
        self.assertEqual(search_messages(self.db, "张三")["total"], 0)

    def test_fts_literal_and_short_terms_no_full_projection(self):
        self.add('全角ＡＢＣ 项 目 "报价" OR *')
        with patch("wsa.library._read", side_effect=AssertionError("full scan")):
            for q in ("项目", "目", "abc项", '"报价"', "OR *", "ＡＢＣ"):
                self.assertEqual(search_messages(self.db, q)["total"], 1, q)
            self.assertEqual(search_messages(self.db, "NOT OR")["total"], 0)

    def test_no_fts_falls_back_to_normalized_substring(self):
        with patch("wsa.messages._install_fts", return_value=None):
            self.add("ＡＢＣ项目测试")
        data = search_messages(self.db, "abc项目")
        self.assertEqual((data["engine"],data["total"]), ("sqlite",1))

    def test_pending_mixed_text_never_in_index(self):
        rows = [OCRObservation("搜索", .9,.05,.97,.05,.02), OCRObservation("混合私密信息",.9,.33,.4,.1,.02)]
        self.assertTrue(ingest_capture(self.db, raw_text="搜索\n混合私密信息", observations=rows).pending)
        self.assertEqual(self.rows("select body,terms from library_documents"), [("","")])
        self.assertEqual(self.lib.search({"query":"混合私密信息"})["total"], 0)
        self.assertEqual(self.lib.search({"zone":"待确认"})["total"], 1)

    def test_delete_and_reset_remove_search_hits(self):
        self.add("删除测试内容")
        delete_contact_data(self.db,"张三")
        self.assertEqual(self.rows("select count(*) from library_documents"), [(0,)])
        self.add("全新正文内容")
        self.assertEqual(search_messages(self.db,"删除测试")["total"],0)
        reset_memory(self.db)
        self.assertEqual(self.rows("select count(*) from message_records"),[(0,)])
        if self.rows("select name from sqlite_master where name='library_fts'"):
            self.assertEqual(self.rows("select count(*) from library_fts"),[(0,)])

    def test_cross_library_order_paging_export_and_distinct(self):
        history = self.root/"history.db"
        for n in range(23):
            self.add(f"当天第{n}条", distinct=True)
            ingest_capture(history,contact_hint="张三",raw_text="相同内容",distinct=True,
                           message_at="2026-04-01T00:00:00+08:00")
        library = Library(self.db,[history])
        request = dict(zone="消息",sort="message",export=True)
        first = library.search(request)
        self.assertEqual(first["total"],46)
        self.assertEqual(first["items"][0]["source"],1)
        second = library.search(dict(request,page=1,snapshot=first["snapshot"]))
        self.assertEqual(len({(r["source"],r["id"]) for r in first["items"]+second["items"]}),46)
        self.assertFalse(second["more"])
        self.assertEqual(library.search({"zone":"消息","source":"0"})["total"],23)

    def test_read_only_cli_and_mcp_redact_and_agree(self):
        self.add("测试单据 电话 13811112222")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["--db",str(self.db),"messages","--query","测试单据"]),0)
        payload = mcp_server._handle_tool_call({"name":"search_messages",
                  "arguments":{"db_path":str(self.db),"query":"测试单据"}})
        self.assertEqual(payload["structuredContent"],json.loads(out.getvalue()))
        self.assertNotIn("13811112222", str(payload))
        with self.assertRaises(ValueError):
            mcp_server._handle_tool_call({"name":"search_messages","arguments":{"query":""}})

    def test_v5_copy_upgrade_preserves_source_and_image_ownership(self):
        image = self.root/"evidence.png"
        image.write_bytes(b"demo")
        self.add("旧版示例",image_path=str(image),image_managed=True)
        with connect(self.db) as conn:
            for action in ("insert","update","delete"):
                conn.execute(f"drop trigger library_observation_{action}")
            conn.executescript("""drop view message_records; drop table library_documents;
               drop table if exists library_fts; drop table library_dirty;
               drop index library_month; delete from schema_migrations where version>=6;""")
        before = self.db.read_bytes()
        self.assertEqual(search_messages(self.db,"示例")["engine"],"legacy")
        with self.assertRaises(DatabaseMigrationError):
            init_db(self.db)
        copy = upgrade_copy(self.db, self.root/"copy")
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(search_messages(copy,"示例")["total"],1)
        self.assertEqual(self.rows("select image_managed from captures"),[(1,)])
        with connect(copy) as conn:
            self.assertEqual(conn.execute("select image_managed from captures").fetchone()[0],0)
            self.assertEqual(conn.execute("select max(version) from schema_migrations").fetchone()[0],9)
        with self.assertRaises(FileExistsError):
            upgrade_copy(self.db,copy.parent)

    def test_candidate_event_preserves_message_time_after_correction(self):
        self.add("明天讨论项目", captured_at="2026-12-12T10:00:00+08:00")
        timestamp = self.rows("select message_at from message_times")
        self.assertEqual(self.rows("select distinct occurred_at from relation_events"), timestamp)
        record_ocr_review(self.db, observation_id=self.rows("select id from ocr_observations")[0][0],
                          action="correct", corrected_text="明天合作项目", confirmed=True,
                          confirmation_text=REVIEW_CONFIRMATION_TEXT)
        self.assertEqual(self.rows("select distinct occurred_at from relation_events"), timestamp)

    def test_abort_capture_if_index_update_fails(self):
        init_db(self.db)
        with patch.object(messages, "refresh", side_effect=sqlite3.OperationalError("disk full")):
            with self.assertRaises(sqlite3.OperationalError):
                self.add("不得部分写入")
        self.assertEqual(self.rows("select count(*) from captures"), [(0,)])
