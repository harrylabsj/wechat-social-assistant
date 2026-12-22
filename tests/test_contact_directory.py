import _env_guard  # noqa: F401

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from wsa.contact_directory import read_directory
from wsa.observations import OCRObservation
from wsa.store import ingest_capture, init_db


class ContactDirectoryTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "social.db"
        init_db(self.db)

    def window(self, name, text, *, confidence=1, source="legacy"):
        rows = [OCRObservation("搜索", 1, .05, .96, .04, .02),
                OCRObservation(name, confidence, .25, .96, .1, .02),
                OCRObservation("侧栏测试", 1, .06, .6, .08, .02),
                OCRObservation(text, 1, .31, .6, .13, .02)]
        return ingest_capture(self.db, raw_text="\n".join(r.text for r in rows),
                              observations=rows, source=source, interaction_at=None)

    def test_visible_evidence_only(self):
        self.window("张三", "明天一起吃饭")
        self.window("项目群（2）", "不应出现在页面")
        self.window("文件传输助手", "不要展示系统记录")
        self.window("李四", "标题可信度不足", confidence=.3)
        self.window("王五", "待确认不能自动通过", source="pending:workbuddy-watch")
        ingest_capture(self.db,raw_text="进入微信\n切换账号",source="reprocess",contact_hint="李四")
        before = self.db.read_bytes()
        data = read_directory(self.db)
        self.assertEqual(data["overview"]["counts"]["contacts"],1)
        self.assertEqual(data["crm"]["stats"]["contacts"],1)
        item, = data["crm"]["contacts"]
        self.assertEqual(item["name"], "张三")
        self.assertTrue(item["is_valid_contact"])
        self.assertEqual(item["contact_status"], "direct_evidence")
        self.assertIsNone(item["last_interaction_at"])
        self.assertEqual(item,read_directory(self.db,name="张三")["contact"])
        self.assertNotIn("侧栏测试",str(data))
        for name in ("项目群（2）","文件传输助手","李四","王五"):
            self.assertIsNone(read_directory(self.db,name=name)["contact"])
        self.assertEqual(self.db.read_bytes(),before)

    def test_referral_is_not_a_chat_or_preview(self):
        ingest_capture(self.db,raw_text='我是群聊“项目群”里的朋友\n明天一起开会',source="manual",contact_hint="张三")
        card, = read_directory(self.db)["crm"]["contacts"]
        self.assertEqual(card["name"], "张三")
        self.assertIn("明天一起开会",card["summary"])
        self.assertNotIn("项目群",str(card))

    def test_reserved_owner_is_not_a_person(self):
        a=self.window("张三","明天一起吃饭")
        b=self.window("李四","周末一起开会")
        with closing(sqlite3.connect(self.db)) as conn,conn:
            conn.execute("update captures set person_id=1 where id in (?,?)",(a.capture_id,b.capture_id))
            conn.execute("update people set name='微信会话列表' where id=1")
        data=read_directory(self.db)
        self.assertEqual({x["name"] for x in data["crm"]["contacts"]},{"张三","李四"})
        self.assertNotIn("开会",str(read_directory(self.db,name="张三")))
        self.assertIsNone(read_directory(self.db,name="微信会话列表")["contact"])

    def test_manual_entry_and_dirty_evidence(self):
        self.assertEqual(read_directory(self.db)["crm"]["contacts"],[])
        a=ingest_capture(self.db,raw_text="线下见面",source="manual",contact_hint="张三")
        self.assertEqual(read_directory(self.db,name="张三")["contact"]["contact_status"],"manual_entry")
        with closing(sqlite3.connect(self.db)) as conn,conn:
            conn.execute("insert into library_dirty values(?)",(a.capture_id,))
        self.assertIsNone(read_directory(self.db,name="张三")["contact"])

    def test_missing_database_not_created(self):
        missing=self.db.with_name("missing.db")
        with self.assertRaises(sqlite3.OperationalError):
            read_directory(missing)
        self.assertFalse(missing.exists())

    def test_message_timeline_is_ordered_labeled_and_deduplicated(self):
        rows = [OCRObservation(t,1,x,y,width,.018) for t,x,y,width in [
            ("搜索",.05,.96,.04),("张三",.25,.96,.06),("侧栏测试",.06,.8,.1),
            ("昨天 10:15",.6,.85,.06),("第一行",.31,.71,.08),("同一气泡换行",.31,.69,.12),
            ("好的",.88,.59,.06),("收到",.31,.45,.07)]]
        for i in (0,1):
            ingest_capture(self.db,raw_text="\n".join(r.text for r in rows),observations=rows,
                           source="workbuddy-watch",captured_at=f"2026-12-22T11:00:0{i}+08:00",
                           interaction_at=None,distinct=True)
        contact = read_directory(self.db,name="张三")["contact"]
        self.assertEqual(contact["interaction_count"],2)
        self.assertEqual(contact["message_count"],3)
        events=contact["timeline"]
        self.assertEqual([e["speaker"] for e in events],["张三","我","张三"])
        self.assertEqual([e["direction"] for e in events],["incoming","outgoing","incoming"])
        self.assertEqual([e["summary"] for e in events],["第一行\n同一气泡换行","好的","收到"])
        self.assertTrue(all(e["inferred"] for e in events))
        self.assertTrue(events[0]["time_anchor"].startswith("2026-12-21T10:15"))
        self.assertNotIn("侧栏测试",str(events))

    def test_manual_speaker_unknown_and_long_text(self):
        body="我：可以\n张三：好\n未署名记录 13811112222\n" + "长句"*120
        ingest_capture(self.db,raw_text=body,source="manual",contact_hint="张三")
        events=read_directory(self.db,name="张三")["contact"]["timeline"]
        self.assertEqual([e["speaker"] for e in events],["我","张三","发送者待确认","发送者待确认"])
        self.assertNotIn("13811112222",str(events))
        self.assertEqual(events[-1]["summary"],"长句"*120)
        self.assertTrue(all(not e["inferred"] for e in events))
