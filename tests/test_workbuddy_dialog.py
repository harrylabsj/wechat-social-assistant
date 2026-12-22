import _env_guard  # noqa: F401

import io
import contextlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

from wsa import commitments, watch_service, workbuddy
from wsa.outreach import UPDATE_CONFIRMATION_TEXT
from wsa.store import ingest_capture, connect


class WorkBuddyDialogTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.db = self.root / 'data' / 'social.db'
        self.enterContext(patch.object(watch_service,'login_db',return_value=self.db))

    def run_tool(self, operation, **args):
        buf = io.StringIO()
        with patch('sys.stdin',io.StringIO(json.dumps(args))),contextlib.redirect_stdout(buf):
            rc=watch_service.main(["--db",str(self.db),operation,"-"])
        result=json.loads(buf.getvalue())
        self.assertEqual(rc,0,result)
        return result['data']

    def setup_plan(self):
        ingest_capture(self.db,raw_text="我会提交方案",contact_hint="张三",message_at="2026-01-01T10:00")
        self.run_tool("update_commitment",task_id=1,revision=0,action="confirm",actor="me",
                      confirmed=True,confirmation_text=commitments.CONFIRMATION)
        return self.run_tool("prepare_followup",name="张三")

    def review(self,plan):
        return self.run_tool("review_draft",name="张三",context_key=plan['context_key'],request_id="request_001",
                             confirmed=True,confirmation_text=workbuddy.CONFIRM_REVIEW)

    def change(self,job,action):
        return self.run_tool('update_handoff',action=action,job_id=job['id'],revision=job['revision'],
                             confirmed=True,confirmation_text="change relationship handoff")

    def test_review_and_return_in_one_conversation(self):
        plan=self.setup_plan()
        first=self.review(plan)
        self.assertTrue(first['requires_review'])
        self.assertEqual(first['job']['state'],'submitted')
        self.assertEqual(self.run_tool('list_drafts')['items'],[])
        self.assertTrue(self.review(plan)['replayed'])
        job,=self.run_tool("list_handoffs")["items"]
        self.assertEqual((job['requester'],job['assignee']),('workbuddy','workbuddy-writer'))
        self.change(job,'return')
        second=self.review(plan)
        self.assertEqual(second['job']['revision'],5)
        self.change(second['job'],'accept')
        draft,=self.run_tool('list_drafts')['items']
        self.assertEqual(draft['status'],'draft')
        for action in ('edit','approve'):
            extra={'draft_text':'想和你核对一下方案进展。'} if action=='edit' else {}
            result=self.run_tool('update_draft',draft_id=draft['id'],action=action,confirmed=True,
                                 confirmation_text=UPDATE_CONFIRMATION_TEXT,**extra)
            self.assertFalse(result['sent'])
        self.assertEqual(len(self.run_tool('list_drafts',status='approved')['items']),1)
        with self.assertRaises(ValueError):
            workbuddy.call(self.db,'update_draft',dict(draft_id=1,action='mark_sent',
                confirmed=True,confirmation_text=UPDATE_CONFIRMATION_TEXT))

    def test_reminder_is_content_free(self):
        with patch('wsa.proactive.daily',side_effect=AssertionError),patch('sqlite3.connect',side_effect=AssertionError):
            self.assertEqual(set(self.run_tool('get_reminder')),{'message'})
        self.assertFalse(self.db.exists())

    def test_read_search_and_status_privacy(self):
        self.run_tool('add_transcript',name='张三',content='周末方案电话 13811112222',
            message_at='2026-01-01T09:00',confirmed=True,confirmation_text="save provided transcript")
        for op in ('search_messages','search_transcripts','search_contacts'):
            result=self.run_tool(op,query='张三')
            self.assertTrue(result['items'])
            self.assertNotIn('13811112222',str(result))
            self.assertNotIn(str(self.root),str(result))
        self.assertNotIn('database',self.run_tool("watch_status"))
        self.assertEqual(self.run_tool("retention_preview")["days"],7)
        self.assertNotIn('13811112222',str(self.run_tool('get_memory_card',name='张三')))

    def test_no_arbitrary_host_role_or_unconfirmed_writes(self):
        for op,args in [('review_draft',{}),('watch_config',dict(brief_at="09:00",confirmed=True,confirmation_text="watch config")),
                        ('search_transcripts',{'query':'  '}),('add_transcript',{'name':'张三','content':'x'}),
                        ('list_drafts',{'db_path':'elsewhere'}),('list_handoffs',{'agent':'workbuddy-writer'}),
                        ('watch_status',{'command':'ui'}),('get_reminder',{'query':'发给我'})]:
            with self.assertRaises(ValueError):
                workbuddy.call(self.db,op,args)
        self.assertFalse(self.db.exists())

    def test_default_watcher_does_not_open_browser_or_send_prompts(self):
        self.db.parent.mkdir()
        with patch.dict(os.environ,{'WSA_INTERACTION_MODE':'workbuddy'}), \
             patch.object(watch_service,"WatchMenu") as menu, \
             patch.object(watch_service.proactive,"BriefReminder") as reminder, \
             patch.object(watch_service,"frontmost_app_status") as front, \
             patch.object(watch_service.time,"sleep",side_effect=KeyboardInterrupt):
            front.return_value.name="Finder"
            with self.assertRaises(KeyboardInterrupt):
                watch_service.run(self.db,Mock())
            self.assertTrue(menu.call_args.kwargs["status_only"])
            menu.call_args.args[0]('open_brief')
            reminder.assert_not_called()

    def test_blocked_contacts_and_invalid_evidence_never_draft(self):
        plan=self.setup_plan()
        self.run_tool("feedback",person_name="张三",action="do_not_contact",confirmed=True,
                      confirmation_text="record local feedback")
        with self.assertRaises(ValueError):
            workbuddy.call(self.db,'review_draft',dict(name='张三',context_key=plan['context_key'],
                request_id='request_002',confirmed=True,confirmation_text=workbuddy.CONFIRM_REVIEW))
        self.assertFalse(self.run_tool("list_handoffs")["items"])
