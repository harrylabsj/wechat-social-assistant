import _env_guard  # noqa: F401

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from wsa import cli, mcp_server
from wsa.audit import delete_contact_data, export_local_data
from wsa.commitments import list_tasks, update_task, promises, due_date, CONFIRMATION
from wsa.dashboard import build_relationship_dashboard
from wsa.identity import change
from wsa.library import Library
from wsa.observations import OCRObservation
from wsa.reviews import record_ocr_review, REVIEW_CONFIRMATION_TEXT
from wsa.store import connect, ingest_capture, reset_memory

MON = "2026-12-21T10:00:00"
FRI = "2026-12-25"
TASK = "我周五把方案发给你"


class CommitmentsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = self.root / "data" / "social.db"

    def add(self, body=TASK, when=MON, **opts):
        return ingest_capture(self.db,raw_text=body,contact_hint="张三",message_at=when,**opts)

    def act(self, action, revision=0, **opts):
        return update_task(self.db, task_id=1, action=action, revision=revision,
                           confirmed=True, confirmation_text=CONFIRMATION, **opts)

    def test_candidate_dates_and_no_automatic_owner(self):
        self.add(captured_at="2027-04-01T10:00:00")
        item, = list_tasks(self.db)["items"]
        self.assertEqual((item["status"],item["actor"],item["due"]),("candidate","unknown",FRI))
        self.assertEqual(due_date("我明天发",MON),"2026-12-22")
        self.assertEqual(due_date("我下周五交付",MON),"2027-01-01")
        self.assertEqual(due_date("我1月2日交付",MON),"2027-01-02")
        self.assertIsNone(due_date("我2月30日交付",MON))
        self.assertIsNone(due_date("我明天提交文件",None))
        self.assertFalse(build_relationship_dashboard(self.db).open_commitments)

    def test_passive_capture_never_dates_from_screenshot(self):
        self.add(when=None,interaction_at=None,source="workbuddy-watch")
        task, = list_tasks(self.db)["items"]
        self.assertIsNone(task["event_at"])
        self.assertIsNone(task["due"])

    def test_questions_negations_quotes_and_completed_are_not_promises(self):
        for line in ("你周五发给我", "我能明天回复吗？","我不能提交文件","如果有时间我会提交方案",
                     "我已经发给你了","“我周五把方案发给你”","我可能明天提交文件","我的材料已发给你","我没有收到回复","我希望你明天提交材料","我们的小组安排"):
            self.assertEqual(list(promises(line)),[],line)

    def test_adjacent_intent_not_product_description_or_nominal_phrase(self):
        for text in ("我给你的出行建议", "我很喜欢这个工具，它能发送文件", "我可以提供折扣", "我们提供服务", "项目，大家确认，我们安排妥当",
                     "我觉得这个软件能帮你整理资料", "我发给你的文件有问题", "假如有空我会提交文件"):
            self.assertEqual(list(promises(text)), [], text)
        self.assertEqual(list(promises("收到 好的 我会安排见面")), ["我会安排见面"])
        self.assertEqual(list(promises("文件还在打包，稍后我发您")), ["稍后我发您"])
        self.assertEqual(list(promises("我会建群\n附注\n我会建群")), ["我会建群"])
        self.add("好的 我会建群")
        self.assertEqual(list_tasks(self.db)["items"][0]["actor"],"unknown")

    def test_lifecycle_revision_checks_and_audit(self):
        self.add()
        with self.assertRaises(ValueError):
            self.act("complete")
        with self.assertRaises(ValueError):
            self.act("confirm")
        self.act("confirm",actor="me",title="发送方案")
        with self.assertRaises(ValueError):
            self.act("ignore",0)
        report=build_relationship_dashboard(self.db,as_of="2026-12-26T12:00")
        self.assertEqual(report.stats["commitments_overdue"],1)
        self.assertIn("发送方案", report.open_commitments[0].reason)
        with self.assertRaises(ValueError):
            self.act("postpone",1,due="2026-12-20")
        self.act("postpone",1,due="2026-12-31")
        self.assertEqual(list_tasks(self.db,as_of="2026-12-26")["overdue"],0)
        self.act("complete",2)
        self.assertEqual(list_tasks(self.db,status="done")["total"],1)
        self.act("reopen",3)
        self.assertEqual(list_tasks(self.db)["items"][0]["actor"],"unknown")
        self.act("ignore",4)
        with connect(self.db) as c:
            self.assertEqual([r[0] for r in c.execute("select action from commitment_events order by id")],
                             ["confirm","postpone","complete","reopen","ignore"])

    def test_matching_followup_is_only_a_hint(self):
        self.add()
        self.act("confirm",actor="other")
        self.add("方案已发送","2026-12-18T09:00")
        self.add("合同已发送","2026-12-23T10:00")
        self.add("方案已发送吗？","2026-12-23T11:00")
        ingest_capture(self.db,raw_text="方案已发送",contact_hint="李四",message_at="2026-12-24T10:00")
        self.assertIsNone(list_tasks(self.db)["items"][0]["hint"])
        result=self.add("方案已经发给你了","2026-12-24T12:00")
        item,=list_tasks(self.db)["items"]
        self.assertEqual(item["hint"]["capture_id"],result.capture_id)
        self.assertEqual(item["status"],"open")

    def test_no_pending_or_sidebar_candidates(self):
        for fields in [[("搜索",.05,.95),(TASK,.3,.5)],
                       [("搜索",.05,.96),("张三",.23,.96),(TASK,.06,.8),("仅供测试",.35,.8)]]:
            rows=tuple(OCRObservation(t,.99,x,y,.08,.02) for t,x,y in fields)
            ingest_capture(self.db,raw_text="\n".join(o.text for o in rows),observations=rows)
        self.assertEqual(list_tasks(self.db)["total"],0)

    def test_overlapping_screens_share_decision_and_source_deletion(self):
        fields=[("演示聊天记录",.04,.91),("李四",.13,.83),("2026年12月21日 10:00",.72,.83),(TASK,.13,.79)]
        rows=tuple(OCRObservation(t,.99,x,y,.08,.02) for t,x,y in fields)
        for _ in range(2):
            ingest_capture(self.db,raw_text="\n".join(o.text for o in rows),observations=rows,distinct=True)
        task,=list_tasks(self.db)["items"]
        self.assertEqual(task["source_count"],2)
        self.assertEqual(task["speaker"],"李四")
        self.act("confirm",actor="other")
        with connect(self.db) as c:
            c.execute("delete from captures where id=1")
        self.assertEqual(list_tasks(self.db,status="open")["total"],1)
        reset_memory(self.db)
        with connect(self.db) as c:
            for t in ("commitments","commitment_sources","commitment_events"):
                self.assertEqual(c.execute("select count(*) from "+t).fetchone()[0],0)

    def test_review_reconciles_candidates_and_protects_open_evidence(self):
        self.add()
        with connect(self.db) as c:
            oid=c.execute("select id from ocr_observations where text=?",(TASK,)).fetchone()[0]
        self.act("confirm",actor="me")
        params=dict(observation_id=oid,action="reject",confirmed=True,confirmation_text=REVIEW_CONFIRMATION_TEXT)
        with self.assertRaises(ValueError):
            record_ocr_review(self.db,**params)
        self.assertEqual(list_tasks(self.db,status="open")["total"],1)
        self.act("ignore",1)
        record_ocr_review(self.db,**params)
        self.assertEqual(list_tasks(self.db)["total"],0)

    def test_move_candidate_follows_capture_but_cannot_transfer_confirmed_owner(self):
        self.add()
        row=Library(self.db).search({"zone":"正文"})["items"][0]
        change(self.db,dict(row,action="assign",confirmed=True,name="李四"))
        item,=list_tasks(self.db)["items"]
        self.assertEqual(item["name"],"李四")
        update_task(self.db, task_id=item["id"],revision=0,action="confirm",actor="other",
                    confirmed=True,confirmation_text=CONFIRMATION)
        row=Library(self.db).search({"zone":"正文"})["items"][0]
        with self.assertRaises(ValueError):
            change(self.db,dict(row,action="assign",confirmed=True,name="张三"))
        self.assertEqual(list_tasks(self.db)["items"][0]["owner"],"李四")

    def test_cli_mcp_agree_and_reject_wrong_confirmation(self):
        self.assertFalse(list_tasks(self.db)["items"])
        self.assertFalse(self.db.exists())
        self.add()
        with patch("wsa.mcp_server._db_path",return_value=self.db):
            result=mcp_server._handle_tool_call(dict(name="list_commitments",arguments={}))
            out=io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["--db",str(self.db),"tasks"]),0)
            self.assertEqual(result["structuredContent"],json.loads(out.getvalue()))
            args=dict(task_id=1,revision=0,action="confirm",actor="me",confirmed=True)
            for extra in (dict(confirmation_text="wrong"),dict(confirmation_text=CONFIRMATION,db_path="other")):
                with self.assertRaises(ValueError):
                    mcp_server._handle_tool_call(dict(name="update_commitment",arguments={**args,**extra}))
            result=mcp_server._handle_tool_call(dict(name="update_commitment",
                arguments=dict(args,confirmation_text=CONFIRMATION)))
            self.assertEqual(result["structuredContent"]["status"],"open")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["--db",str(self.db),"task","1","complete","--revision","1","--yes"]),0)
        self.assertEqual(list_tasks(self.db,status="done")["total"],1)

    def test_redaction_and_delete(self):
        self.add("我明天发给你方案，电话 13811112222")
        self.act("confirm",actor="me")
        self.assertNotIn("13811112222",str(list_tasks(self.db)))
        path = self.root / "export.json"
        export_local_data(self.db,out_path=path)
        self.assertNotIn("13811112222",path.read_text())
        self.assertNotIn("fingerprint",path.read_text())
        delete_contact_data(self.db,"张三")
        self.assertEqual(list_tasks(self.db)["total"],0)
