import _env_guard  # noqa: F401
import contextlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from wsa.identity import change
from wsa.library import Library
from wsa.observations import OCRObservation
from wsa.ocr import OCRText
from wsa.privacy import redact_payload
from wsa.status import stop_watch_processes, watch_registration
from wsa.store import ingest_capture
from wsa.web import build_crm_view, save_contact_meta


def screen(*rows):
    return tuple(OCRObservation(t, .99, x, y, .08, .018, source="vision") for t, x, y in rows)


class RepairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "data" / "social.db"
        self.lib = Library(self.db)

    def rows(self, sql):
        with contextlib.closing(sqlite3.connect(self.db)) as conn:
            return conn.execute(sql).fetchall()

    def crm(self, **kw):
        with patch("wsa.web._watch_payload", return_value={}):
            return build_crm_view(self.db, **kw)

    def test_same_text_on_different_days_and_after_new_context(self):
        def add(when, body="收到，谢谢", **options):
            return ingest_capture(self.db, contact_hint="张三", raw_text=body, captured_at=when, **options)
        one = add("2026-09-01T23:59:58+08:00", source="manual")
        two = add("2026-09-02T00:00:02+08:00", image_path="image.png")
        self.assertNotEqual(one.capture_id, two.capture_id)
        self.assertFalse(add("2026-09-02T00:00:03+08:00").inserted)
        add("2026-09-02T00:00:05+08:00", "第二份资料到了")
        self.assertTrue(add("2026-09-02T00:00:07+08:00").inserted)
        self.assertTrue(add("2026-09-02T00:00:08+08:00", distinct=True).inserted)
        self.assertTrue(add("2026-09-02T08:00:08+08:00").inserted)

    def test_message_clock_and_capture_clock_do_not_mix(self):
        info = dict(kind="text", name="张三", content="收到，谢谢", message_at="2025-10-01T10:23:10")
        self.assertTrue(self.lib.accept(info)["inserted"])
        self.assertTrue(self.lib.accept(dict(info, message_at="2025-10-01T10:23:36"))["inserted"])
        self.assertFalse(self.lib.accept(info)["inserted"])
        self.assertEqual(self.lib.search({"zone": "消息"})["total"], 2)
        self.assertEqual(self.rows("select last_interaction_at from people"), [(None,)])

    def test_history_overlap_preserves_repeated_and_different_senders(self):
        base = [("演示聊天记录",.04,.91), ("张三",.13,.83), ("2026年9月10日 10:00",.72,.83),
                ("已收到",.13,.79), ("李四",.13,.68), ("2026年9月10日 10:00",.72,.68), ("已收到",.13,.63)]
        for frame in [base,base+[("张三",.13,.49), ("2026年9月11日 10:00",.72,.49), ("已收到",.13,.44)]]:
            ingest_capture(self.db,raw_text="\n".join(r[0] for r in frame),observations=screen(*frame))
        self.assertEqual(3,self.lib.search({"zone":"消息"})["total"])
        self.assertEqual(2,self.lib.search({"zone":"消息","query":"张三"})["total"])

    def test_missing_anchor_is_held_without_signals_and_can_be_corrected(self):
        rows = screen(("张三",.21,.96),("李四",.078,.85),("明天合作项目",.078,.82),("已收到材料",.28,.65))
        raw = OCRText("\n".join(r.text for r in rows),rows)
        with patch("wsa.library.ocr_image",return_value=raw):
            self.assertTrue(self.lib.accept(dict(kind="image",content="dGVzdA==",name="张三"))["pending"])
        for table in ["capture_signals","message_candidates","relation_events","participant_mentions"]:
            self.assertFalse(self.rows(f"select * from {table}"))
        self.assertFalse(self.crm()["contacts"])
        self.assertEqual(0, self.lib.search({"query":"项目"})["total"])
        pending = self.lib.search({"zone":"待确认"})["items"][0]
        req = dict(pending,action="assign",confirmed=True,pending=True,name="张三",body="已收到材料")
        with self.assertRaises(ValueError):
            change(self.db,dict(req,body=""))
        change(self.db,req)
        self.assertEqual(self.lib.search({})["waiting"],0)
        self.assertEqual(self.lib.search({})["items"][0]["body"],"已收到材料")
        self.assertEqual(self.lib.evidence(pending)["original"],raw)
        self.assertFalse(self.rows("select * from capture_signals"))
        with self.assertRaises(ValueError):
            change(self.db,req)

    def test_distinguish_then_link_and_unlink_without_losing_notes(self):
        for name, msg in [("张三","学习安排"),("张 三","蓝色资料")]:
            self.lib.accept(dict(kind="text",name=name,content=msg))
            save_contact_meta(self.db,person_name=name,updates={"notes":msg})
        self.lib.accept(dict(kind="text",name="张三",label="客户",content="另一个同名联系人"))
        self.assertEqual({r["name"]:r["notes"] for r in self.crm()["contacts"]},
                         {"张三":"学习安排","张 三":"蓝色资料","张三〔客户〕":""})
        item = self.lib.search({"query":"蓝色"})["items"][0]
        action = dict(item,action="link",name="张三",confirmed=True)
        for bad in (dict(action,confirmed=False),dict(action,source=1)):
            with self.assertRaises(ValueError):
                change(self.db,bad)
        change(self.db,action)
        self.assertEqual(2,len(self.crm()["contacts"]))
        linked = self.lib.search({"query":"蓝色"})["items"][0]
        self.assertEqual((linked["name"],linked["owner"]),("张三","张 三"))
        change(self.db,dict(linked,action="unlink",confirmed=True))
        self.assertEqual({r["name"]:r["notes"] for r in self.crm()["contacts"]}["张 三"],"蓝色资料")
        change(self.db,dict(linked,action="assign",name="张三",label="同学",confirmed=True))
        self.assertEqual("张三〔同学〕",self.lib.search({"query":"蓝色"})["items"][0]["name"])

    def test_mixed_legacy_label_cannot_be_linked_wholesale(self):
        ingest_capture(self.db, raw_text="旧记录甲", contact_hint="微信会话列表")
        ingest_capture(self.db, raw_text="旧记录乙", contact_hint="微信会话列表")
        ingest_capture(self.db, raw_text="已核对", contact_hint="张三")
        item = self.lib.search({"zone":"左栏", "query":"旧记录甲"})["items"][0]
        self.assertFalse(item["can_link"])
        with self.assertRaises(ValueError):
            change(self.db, dict(item, action="link", name="张三", confirmed=True))
        self.assertEqual(self.lib.search({"zone":"左栏"})["total"], 2)

    def test_live_label_only_applies_to_selected_session(self):
        rows = screen(("搜索",.05,.96), ("张三",.21,.96), ("合同已收到",.26,.65))
        raw = OCRText("\n".join(o.text for o in rows), rows)
        with patch("wsa.library.frontmost_window_id", return_value=10), \
                patch("wsa.library.capture_screenshot"), patch("wsa.library.ocr_image", return_value=raw):
            self.lib.accept({"kind":"once","label":"同学"})
            self.lib.accept({"kind":"once","label":"客户"})
        self.assertEqual({e["name"] for e in self.lib.search({})["items"]},
                         {"张三〔同学〕", "张三〔客户〕"})

    def test_watcher_scope_and_multiple_pid_selection(self):
        rows = ["310 python3 -m wsa.cli watch", "311 python3 -m wsa.cli --db /tmp/unrelated.db watch"]
        with patch("wsa.status.os.getpid", return_value=310),watch_registration(self.db):
            self.assertEqual((310,),stop_watch_processes(process_rows=rows,current_pid=500,db_path=self.db,dry_run=True))
        self.assertFalse(stop_watch_processes(process_rows=rows,db_path=self.db,dry_run=True))
        rows += [f"{n} python3 -m wsa.cli --db {self.db} watch" for n in [312,313]]
        stopped=[]
        opts=dict(process_rows=rows,db_path=self.db,kill_fn=lambda pid,sig:stopped.append(pid))
        with self.assertRaises(ValueError):
            stop_watch_processes(**opts)
        self.assertEqual([],stopped)
        self.assertEqual((312,),stop_watch_processes(**opts,target_pid=312))
        self.assertEqual([312],stopped)

    def test_export_and_directory_fields(self):
        self.lib.accept(dict(kind="text",name="张三",content="电话 13811112222，验证码 123456\n微信号: abcdefgh\nOTP: 888888"))
        result=self.lib.search({"export":True})["items"][0]
        for value in ("13811112222","123456","abcdefgh","888888"):
            self.assertNotIn(value,result["body"])
        payload=redact_payload({"fields_json":json.dumps({"archive_path":"/Users/demo/secret/sample.txt","token":"hidden"})})
        self.assertNotIn("hidden", str(payload))
        self.assertNotIn("/Users/demo", str(payload))

    def test_group_nickname_does_not_refresh_or_supply_direct_followup(self):
        ingest_capture(self.db, contact_hint="张三", raw_text="资料已收齐", source="manual",
                       captured_at="2026-09-01T10:00:00+08:00")
        ingest_capture(self.db, contact_hint="项目群（2）", raw_text="张三\n明天合作项目还没回复我。",
                       source="manual", captured_at="2026-09-05T10:00:00+08:00")
        direct = next(c for c in self.crm()["contacts"] if c["name"] == "张三")
        self.assertEqual(direct["last_interaction_at"], "2026-09-01T10:00:00+08:00")
        self.assertNotIn("项目", str(direct["timeline"]))
        self.assertNotIn("明天合作", str(direct["next_action"]))

    def test_counts_before_pagination(self):
        for i in range(14):
            ingest_capture(self.db,raw_text=f"工作安排第{i}次",contact_hint="张三",interaction_at=None)
        ingest_capture(self.db,raw_text="另一组申请",contact_hint="王五",source="manual")
        first=self.crm(limit=1)
        second=self.crm(limit=1,offset=1)
        self.assertEqual(first["stats"]["contacts"],2)
        self.assertEqual(first["stats"]["interactions"],15)
        self.assertEqual(first["stats"]["active_7d"],1)
        self.assertNotEqual(first["contacts"][0]["name"],second["contacts"][0]["name"])
