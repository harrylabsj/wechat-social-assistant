import _env_guard  # noqa: F401

import contextlib
from datetime import datetime, timedelta
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from wsa import cli, commitments, memory_cards, mcp_server, proactive, watch_service
from wsa.feedback import record_feedback
from wsa.identity import change
from wsa.library import Library
from wsa.store import connect, ingest_capture, reset_memory


class BriefTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db=self.root/"data/social.db"
        self.now=datetime.now().astimezone().replace(microsecond=0)+timedelta(seconds=3)

    def add(self,name="张三",body="你还没回复我",days=0,**kwargs):
        return ingest_capture(self.db,contact_hint=name,raw_text=body,
            captured_at=(self.now-timedelta(days=days)).isoformat(),source="manual",**kwargs)

    def task(self,name="张三",days=0,actor="me"):
        self.add(name,"我明天提交报告",days=2)
        row=commitments.list_tasks(self.db,status="candidate",query=name)["items"][0]
        commitments.update_task(self.db,task_id=row["id"],revision=0,action="confirm",actor=actor,
            due=(self.now.date()+timedelta(days=days)).isoformat(),confirmed=True,confirmation_text=commitments.CONFIRMATION)
        return row["id"]

    def brief(self):
        return proactive.daily(self.db,self.now)

    def respond(self,key,action):
        return proactive.respond(self.db,key=key,action=action,confirmed=True,
                                 confirmation_text=proactive.CONFIRM,now=self.now)

    def test_empty_read_is_nonmutating(self):
        self.assertEqual(self.brief()["items"],[])
        self.assertFalse(self.db.exists())

    def test_top_three_distinct_priorities_and_counts(self):
        self.task("张三",-2)
        self.task("李四",0)
        self.task("王五",1)
        self.add("赵六")
        self.add("钱七","我会建群")
        self.task("孙七",4,"other")
        result=self.brief()
        self.assertEqual([r["name"] for r in result["items"]],["张三","李四","赵六"])
        self.assertEqual(result["remaining"],1)
        self.assertEqual(result["counts"],dict(overdue=1,due_today=1,waiting=1,replies=1,review=1))
        self.assertIn("报告",result["items"][0]["draft"])

    def test_snooze_never_changes_or_dismisses_a_task(self):
        self.task()
        item=self.brief()["items"][0]
        with self.assertRaises(ValueError):
            self.respond(item["key"],"dismiss")
        self.respond(item["key"],"tomorrow")
        self.assertFalse(self.brief()["items"])
        self.assertEqual(commitments.list_tasks(self.db,status="open")["total"],1)
        self.assertEqual(proactive.daily(self.db,self.now+timedelta(days=1))["items"][0]["key"],item["key"])
        with self.assertRaises(ValueError):
            self.respond(item["key"],"week")

    def test_task_revision_invalidates_old_actions(self):
        tid=self.task(days=-1)
        item=self.brief()["items"][0]
        commitments.update_task(self.db,task_id=tid,revision=1,action="postpone",
            due=self.now.date().isoformat(),confirmed=True,confirmation_text=commitments.CONFIRMATION)
        with self.assertRaises(ValueError):
            self.respond(item["key"],"tomorrow")
        self.assertNotEqual(self.brief()["items"][0]["key"],item["key"])

    def test_late_confirmation_hint_has_no_draft(self):
        self.task()
        self.add(body="报告已经发给你了",days=1,message_at=(self.now-timedelta(days=1)).isoformat())
        item=self.brief()["items"][0]
        self.assertEqual(item["action"],"核对完成线索")
        self.assertEqual(item["draft"],"")
        with self.assertRaises(ValueError):
            self.respond(item["key"],"useful")

    def test_suppress_groups_passive_stale_future_and_resolved_messages(self):
        self.add("张三",days=8)
        self.add("李四",interaction_at=None)
        self.add("项目群（2）")
        self.add("钱七",days=-1)
        self.add("孙七",days=1)
        self.add("孙七","已经处理完毕")
        self.assertEqual(self.brief()["items"],[])

    def test_alias_safety_and_do_not_contact(self):
        self.add("张三",days=1)
        self.add("李四")
        row=Library(self.db).search(dict(zone="正文",query="李四"))["items"][0]
        change(self.db,dict(row,action="link",name="张三",confirmed=True))
        item,=self.brief()["items"]
        self.assertEqual((item["owner"],item["name"]),("李四","张三"))
        record_feedback(self.db,person_name="李四",action="do_not_contact")
        self.assertFalse(self.brief()["items"])

    def test_feedback_revises_tone_and_is_limited_to_its_evidence(self):
        self.add(days=1)
        key=self.brief()["items"][0]["key"]
        self.respond(key,"gentler")
        self.assertIn("不急",self.brief()["items"][0]["draft"])
        self.respond(key,"useful")
        self.assertNotIn("不急",self.brief()["items"][0]["draft"])
        self.respond(key,"dismiss")
        self.assertEqual(self.brief()["items"],[])
        self.add(body="你还没回复我，电话 13811112222")
        self.assertNotIn("13811112222",str(self.brief()))
        self.assertNotEqual(self.brief()["items"][0]["key"],key)
        reset_memory(self.db)
        with connect(self.db) as c:
            self.assertEqual(c.execute("select count(*) from brief_feedback").fetchone()[0],0)

    def test_only_confirmed_current_next_memories(self):
        self.add(body="收到了")
        for cat,expiry in [("preference",None),("next","2000-01-01"),("next",None)]:
            memory_cards.update(self.db,name="张三",action="add",category=cat,content="讨论样品",
                expires_on=expiry,confirmed=True,confirmation_text=memory_cards.CONFIRM)
        self.assertEqual(self.brief()["items"][0]["ref"],3)
        self.respond(self.brief()["items"][0]["key"],"dismiss")
        self.assertFalse(self.brief()["items"])

    def test_cli_and_mcp_only_allow_confirmed_writes(self):
        self.add(days=1)
        output=io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["--db",str(self.db),"today"]),0)
        with patch.object(mcp_server,"_db_path",return_value=self.db):
            call=mcp_server._handle_tool_call
            report=call(dict(name="get_daily_brief",arguments={}))["structuredContent"]
            self.assertEqual(report["items"],json.loads(output.getvalue())["items"])
            args=dict(key=report["items"][0]["key"],action="tomorrow",confirmed=True,confirmation_text=proactive.CONFIRM)
            for name,params in [("get_daily_brief",args),("record_brief_feedback",{}),
                    ("record_brief_feedback",dict(args,confirmed=False)),
                    ("record_brief_feedback",dict(args,db_path="/tmp/other.db"))]:
                with self.assertRaises(ValueError):
                    call(dict(name=name,arguments=params))
            self.assertTrue(call(dict(name="record_brief_feedback",arguments=args))["structuredContent"]["resume_on"])

    def test_reminder_clock_privacy_and_pause(self):
        menu=Mock()
        reminder=proactive.BriefReminder(self.db,Mock())
        self.addCleanup(reminder.close)
        now=self.now.replace(hour=9,minute=0)
        received=threading.Event()
        menu.badge.side_effect=lambda n: received.set() if n==1 else None
        with patch.object(proactive,"daily",return_value={"items":[{"evidence":"private"}]}) as generate:
            reminder.tick(menu,"09:00",now=now-timedelta(minutes=1))
            reminder.tick(menu,"off",now=now)
            reminder.tick(menu,"09:00",now=now,paused=True)
            generate.assert_not_called()
            reminder.tick(menu,"09:00",now=now)
            self.assertTrue(received.wait(3))
            reminder.tick(menu,"09:00",now=now)
            generate.assert_called_once()
            menu.badge.assert_called_with(1)
            self.assertNotIn("private",str(menu.badge.call_args_list))
            reminder.read_date=now.date()
            reminder.tick(menu,"09:00",now=now+timedelta(hours=1))
            menu.badge.assert_called_with(0)
            generate.assert_called_once()

    def test_third_party_reports_and_resolved_questions_are_not_calls_to_reply(self):
        for text in ("客户还没回复我，先等一等", "供应商还没回复我，怎么办？",
                     "你之前还没回复我，现在已经回复了", "项目如何推进？不用再回复"):
            self.assertFalse(proactive._reply_signals(text))
        for text in ("你还没回我","你还没回邮件","您上次还没回复我","我还没回复你","你一直未回复我"):
            self.assertIn("needs_reply",proactive._reply_signals(text))

    def test_empty_brief_has_a_distinct_ready_indicator_at_nine(self):
        menu=Mock()
        reminder=proactive.BriefReminder(self.db,Mock())
        self.addCleanup(reminder.close)
        now=self.now.replace(hour=9,minute=0,second=0)
        received=threading.Event()
        menu.badge.side_effect=lambda n: received.set() if n == proactive.EMPTY_READY else None
        reminder.tick(menu,"09:00",now=now-timedelta(seconds=1))
        menu.badge.assert_called_with(0)
        reminder.tick(menu,"09:00",now=now)
        self.assertTrue(received.wait(3))
        menu.badge.assert_called_with(-1)
        reminder.tick(menu,"off",now=now)
        menu.badge.assert_called_with(0)

    def test_policy_config_does_not_start_capture(self):
        with patch.object(watch_service,"_start") as start,patch.object(watch_service,"login_db",return_value=None):
            for value in ["25:30","8:00",True,"09:70"]:
                with self.assertRaises(ValueError):
                    watch_service.control(self.db,"watch_config",dict(confirmed=True,confirmation_text="watch config",brief_at=value))
            data=watch_service.control(self.db,"watch_config",dict(confirmed=True,confirmation_text="watch config",brief_at="off"))
            self.assertEqual(data["brief_at"],"off")
            self.assertEqual(data["state"],"stopped")
            start.assert_not_called()
