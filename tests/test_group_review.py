import _env_guard  # noqa: F401

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from wsa import group_friends as gf, timeline, store, workbuddy
from wsa.contact_directory import read_directory
from wsa.observations import OCRObservation
from datetime import datetime


class GroupReviewTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())).resolve() / 'social.db'
        store.ingest_capture(self.db, raw_text='张三：请保留私聊', contact_hint='张三', source='manual')

    def test_image_caption_and_uncertain_body_are_not_speech(self):
        label = OCRObservation('张三', 1, .243, .80, .018, .015)
        normal = OCRObservation('收到', 1, .251, .55, .038, .019)
        for body in (
            OCRObservation('示例图片中的一行小字和坐标说明', .3, .261, .789, .101, .0038),
            OCRObservation('看不清楚', .3, .251, .76, .1, .019),
            OCRObservation('图片说明', .99, .251, .76, .1, .019, role='AXImage'),
            OCRObservation('图片内嵌的教学文字不是消息', .99, .251, .76, .04, .019),
        ):
            rows = [label, body, OCRObservation('张三', 1, .243, .59, .018, .015), normal]
            result = gf.extract_group_friend_messages(rows,'项目群',{'张三':'张三'},pane_left=.2)
            self.assertEqual([m.body for m in result], ['收到'])
            self.assertEqual(gf.ingest_group_friend_messages(self.db,[
                gf.GroupFriendMessage('张三','张三',body.text,'项目群',observations=(body,))])['inserted'],0)

    def test_image_line_never_becomes_a_private_text_bubble(self):
        row = OCRObservation('图片中难以辨认的正文片段示例',.3,.30,.76,.1,.0125)
        layout = SimpleNamespace(body=[row], history=False)
        for boxes in (None,[dict(x0=.26,x1=.5,y0=.7,y1=.8,side='incoming')]):
            items = timeline.bubbles(layout,datetime.now().astimezone(),bboxes=boxes)
            self.assertFalse(any(row.text in item.body for item in items))

    def call(self, op, **kwargs):
        return workbuddy.call(self.db,op,kwargs)

    def submit(self,item):
        p=self.call('preview_workspace',items=[item])
        self.assertEqual(p['written'],0)
        request=dict(items=[item],preview_ref=p['preview_ref'],confirmed=True,
                     confirmation_text='apply reviewed workspace changes')
        result=self.call('apply_workspace',**request)
        self.assertTrue(self.call('apply_workspace',**request)['duplicate'])
        return result

    def test_group_exclusion_scoped_and_reversible(self):
        body='我明天上午十点把报价单发给你'
        gf.ingest_group_friend_messages(self.db,[gf.GroupFriendMessage('张三','张三',body,'项目群'),
                                               gf.GroupFriendMessage('张三','张三','可以正常显示','项目群')])
        def card():return read_directory(self.db,name='张三')['contact']
        def review():return self.call('secretary',view='group_review',name='张三')['items']
        before=review()
        self.assertEqual(len(before),2)
        item=next(m for m in before if m['excerpt']==body)
        change=dict(name='张三',kind='group_exclude',evidence_id=item['evidence_id'],value=True)
        private=next(m for m in card()['timeline'] if not m['group_name'])
        for invalid in (dict(change,value=False),dict(change,kind='exclude'),dict(change,name='李四'),
                        dict(change,evidence_id=private['evidence_id'])):
            with self.assertRaises(ValueError):
                self.call('preview_workspace',items=[invalid])
        self.assertTrue(self.call('search_messages',query='报价单')['items'])
        self.assertTrue(self.call('query_crm',view='tasks')['items'])
        self.assertFalse(self.call('search_messages',query='报价单',until='2000-01-01')['items'])
        self.assertTrue(self.call('search_messages',query='报价单',since='2000-01-01')['items'])
        with self.assertRaises(ValueError):
            self.call('search_messages',query='报价单',since='2026-01-02',until='2026-01-01')
        receipt=self.submit(change)
        with store.connect(self.db) as conn:
            self.assertEqual([r[2] for r in conn.execute("pragma index_info(idx_workspace_kind_capture)")],
                             ["kind","capture_id"])
        self.assertEqual(review(),[m for m in before if m!=item])
        self.assertNotIn('报价单',str(card()))
        self.assertFalse(self.call('search_messages',query='报价单')['items'])
        self.assertFalse(self.call('query_crm',view='tasks')['items'])
        self.assertIn('请保留私聊',str(card()))
        self.assertIn(receipt['batch'],str(self.call('secretary',view='history')))
        with store.connect(self.db) as c:
            self.assertEqual(c.execute("select count(*) from captures where raw_text like '%报价单%'").fetchone()[0],1)
        self.submit(dict(kind='undo',batch=receipt['batch']))
        self.assertEqual(review(),before)
        self.assertTrue(self.call('search_messages',query='报价单')['items'])
