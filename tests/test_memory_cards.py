import _env_guard  # noqa: F401

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from wsa import cli, memory_cards as mem, mcp_server
from wsa.audit import delete_contact_data, export_local_data
from wsa.commitments import update_task, CONFIRMATION
from wsa.enrichment import record_contact_enrichment
from wsa.feedback import record_feedback
from wsa.identity import change
from wsa.library import Library
from wsa.reviews import record_ocr_review, REVIEW_CONFIRMATION_TEXT
from wsa.store import connect, ingest_capture


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.db = self.root / "data/social.db"
        self.one = ingest_capture(self.db, raw_text="我明天提交报告",contact_hint="张三",message_at="2026-12-10T09:00")
        self.two = ingest_capture(self.db,raw_text="另一个会话的记录",contact_hint="李四",interaction_at=None)
        self.lib = Library(self.db)

    def save(self, name="张三", action="add", **kw):
        if action=="add":
            kw.setdefault("category","preference")
            kw.setdefault("content","先发文字再约时间")
        return mem.update(self.db,name=name,action=action,confirmed=True,confirmation_text=mem.CONFIRM,**kw)

    def test_only_explicit_facts_and_confirmed_tasks(self):
        record_contact_enrichment(self.db,person_name="张三",fields={"company":"示例公司","role":"测试"})
        data = mem.card(self.db,"张三")
        self.assertEqual(data["confirmed"],[])
        self.assertEqual(data["open_tasks"],[])
        self.assertIn("提交报告",data["recent"][0]["excerpt"])
        self.assertEqual(data["profile"][0]["fields"]["role"],"测试")
        self.save(category="next",content="核对时间",capture_id=self.one.capture_id)
        self.assertEqual(mem.card(self.db,"张三")["suggestion"],"核对时间")
        update_task(self.db,task_id=1,revision=0,action="confirm",actor="me",confirmed=True,confirmation_text=CONFIRMATION)
        data=mem.card(self.db,"张三")
        self.assertTrue(data["last_interaction_at"].startswith("2026-12-10"))
        self.assertEqual(data["open_tasks"][0]["actor"],"me")
        self.assertIn("报告",data["suggestion"])
        record_feedback(self.db,person_name="张三",action="do_not_contact")
        self.assertIsNone(mem.card(self.db,"张三")["suggestion"])

    def test_manual_expire_edit_archive_restore_and_delete(self):
        mid=self.save(expires_on="2020-01-01")["id"]
        self.assertEqual(mem.card(self.db,"张三")["inactive"][0]["state"],"expired")
        self.save(action="edit",memory_id=mid,revision=0,category="progress",content="一阶段完成")
        with self.assertRaises(ValueError):
            self.save(action="remove",memory_id=mid,revision=0)
        self.save(action="archive",memory_id=mid,revision=1)
        self.assertEqual(mem.card(self.db,"张三")["inactive"][0]["state"],"archived")
        self.save(action="restore",memory_id=mid,revision=2)
        self.assertEqual(mem.card(self.db,"张三")["confirmed"][0]["content"],"一阶段完成")
        self.save(action="remove",memory_id=mid,revision=3)
        self.assertEqual(mem.card(self.db,"张三")["confirmed"],[])

    def test_evidence_owner_and_group_separation(self):
        with self.assertRaises(ValueError):
            self.save(capture_id=self.two.capture_id)
        ingest_capture(self.db,contact_hint="项目群（2）",raw_text="张三\n群内独立消息")
        with self.assertRaises(ValueError):
            mem.card(self.db,"项目群（2）")
        self.assertNotIn("群内独立消息",str(mem.card(self.db,"张三")))
        self.assertIsNone(mem.card(self.db,"李四")["last_interaction_at"])

    def test_alias_unlink_and_source_scope(self):
        self.save()
        self.save(name="李四",content="独立内容")
        row=self.lib.search({"query":"另一个"})["items"][0]
        change(self.db,dict(row,action="link",confirmed=True,name="张三"))
        self.assertEqual(len(mem.card(self.db,"张三")["confirmed"]),2)
        row=self.lib.search({"query":"另一个"})["items"][0]
        change(self.db,dict(row,action="unlink",confirmed=True))
        self.assertNotIn("独立内容",str(mem.card(self.db,"张三")))

    def test_review_and_reassignment_invalidate_evidence(self):
        self.save(capture_id=self.one.capture_id)
        with connect(self.db) as c:
            oid=c.execute("select id from ocr_observations where capture_id=1 order by id limit 1").fetchone()[0]
        record_ocr_review(self.db,observation_id=oid,action="correct",corrected_text="更正记录",
                          confirmed=True,confirmation_text=REVIEW_CONFIRMATION_TEXT)
        data=mem.card(self.db,"张三")
        self.assertFalse(data["confirmed"])
        self.assertEqual(data["inactive"][0]["state"],"changed")
        self.save(capture_id=self.one.capture_id,content="本次已确认")
        row=self.lib.search({"zone":"正文","query":"更正记录"})["items"][0]
        change(self.db,dict(row,action="assign",confirmed=True,name="李四"))
        self.assertFalse(mem.card(self.db,"张三")["confirmed"])
        self.assertNotIn("本次已确认",str(mem.card(self.db,"李四")))

    def test_confirmation_and_redaction(self):
        with self.assertRaises(ValueError):
            mem.update(self.db,name="张三",action="add",content="测试",category="next")
        self.save(content="电话 13811112222")
        data=mem.card(self.db,"张三")
        self.assertNotIn("13811112222",str(data))
        out=self.root/"export.json"
        export_local_data(self.db,out_path=out)
        self.assertNotIn("13811112222",out.read_text())
        delete_contact_data(self.db,"张三")
        with connect(self.db) as conn:
            self.assertEqual(conn.execute("select count(*) from contact_memories").fetchone()[0],0)

    def test_cli_and_mcp(self):
        out=io.StringIO()
        with patch("wsa.mcp_server._db_path",return_value=self.db):
            args=dict(name="张三",action="add",category="next",content="确认计划",confirmed=True,confirmation_text=mem.CONFIRM)
            with self.assertRaises(ValueError):
                mcp_server._handle_tool_call(dict(name="get_memory_card",arguments=args))
            with self.assertRaises(ValueError):
                mcp_server._handle_tool_call(dict(name="update_memory_card",arguments=dict(args,db_path="other.db")))
            mcp_server._handle_tool_call(dict(name="update_memory_card",arguments=args))
            result=mcp_server._handle_tool_call(dict(name="get_memory_card",arguments={"name":"张三"}))
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["--db",str(self.db),"memory-card","张三"]),0)
        self.assertEqual(json.loads(out.getvalue()),result["structuredContent"])
