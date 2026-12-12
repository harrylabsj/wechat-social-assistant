import _env_guard  # noqa: F401 - scrub inherited WSA_* before importing wsa

import base64
import contextlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from wsa.audit import export_local_data
from wsa.cli import main
from wsa.layout import split_window
from wsa.library import Library
from wsa.observations import OCRObservation
from wsa.ocr import CaptureError, OCRText, capture_screenshot
from wsa.reviews import record_ocr_review, REVIEW_CONFIRMATION_TEXT
from wsa.store import ingest_capture
from wsa.wechat_archive import import_wechat_archive_manifest


def frame(name="样本甲", content="收到样本了"):
    rows = tuple(OCRObservation(t, .98, x, y, .08, .018, source="vision")
                 for t, x, y in (("搜索", .05, .96), ("1", .175, .958), (name, .211, .96),
                                 ("样本乙", .077, .91), ("明天合作项目", .078, .889),
                                 (content, .32, .7)))
    return OCRText("\n".join(o.text for o in rows), rows)


class LibraryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = self.root / "data" / "social.db"
        self.lib = Library(self.db)

    def query(self, sql):
        with contextlib.closing(sqlite3.connect(self.db)) as conn:
            return conn.execute(sql).fetchall()

    def test_window_separation_keeps_raw_evidence(self):
        sample = frame()
        layout = split_window(sample.observations)
        self.assertEqual(layout.title, "样本甲")
        ingest_capture(self.db, raw_text=sample, observations=sample.observations)
        self.assertEqual(self.query("select raw_text,clean_text from captures"), [(sample, "收到样本了")])
        self.assertEqual(self.query("select kind from capture_signals"), [])
        self.assertEqual(self.query("select message_text from message_candidates"), [("收到样本了",)])
        self.assertEqual(self.lib.search({"query": "合作"})["items"][0]["zone"], "左栏")
        self.assertEqual(self.lib.search({"query": "合作", "zone": "正文"})["total"], 0)

    def test_label_search_and_original_evidence(self):
        sample = frame()
        ingest_capture(self.db, raw_text=sample, observations=sample.observations)
        labels = self.lib.search({"zone": "名称"})
        self.assertEqual({i["name"] for i in labels["items"]}, {"样本甲", "样本乙"})
        left = self.lib.search({"zone": "名称", "query": "乙"})["items"][0]
        self.assertEqual(left["body"], "左栏标题候选")
        self.assertEqual(self.lib.evidence(left)["original"], sample)
        with self.assertRaises(ValueError):
            self.lib.evidence({"source": -1, "id": 1})

    def test_history_record_window_and_other_window(self):
        rows = (OCRObservation("甲和乙的聊天记录", .9, .04, .91, .6, .02),
                OCRObservation("上月资料", .95, .15, .55, .8, .03))
        self.assertTrue(split_window(rows).history)
        self.assertIsNone(split_window(frame().observations[1:]))

    def test_paging_includes_old_records_and_short_chinese_terms(self):
        for i in range(101):
            ingest_capture(self.db, contact_hint=f"样本{i}", raw_text=f"第{i}行备注",
                           captured_at="2026-01-02T00:00:00+08:00")
        self.assertEqual(self.lib.search({})["total"], 101)
        self.assertEqual(len(self.lib.search({"page": 2})["items"]), 21)
        self.assertEqual(self.lib.search({"query": "第0行"})["total"], 1)
        self.assertEqual(self.lib.search({"month": "2026-02"})["total"], 0)
        self.lib.accept({"kind": "text", "content": "继续追加", "name": "测试"})
        self.assertEqual(self.lib.search({"query": "追加"})["total"], 1)

    def test_older_store_read_only_and_primary_not_created(self):
        old = self.root / "old.db"
        sample = frame()
        ingest_capture(old, raw_text=sample, contact_hint="微信会话列表")
        with contextlib.closing(sqlite3.connect(old)) as conn:
            conn.execute("delete from ocr_observations")
            conn.executemany("""insert into ocr_observations
                (capture_id,sequence,text,bbox_x,bbox_y,bbox_width,bbox_height,source,created_at)
                values (1,?,?,?,?,?,?,'vision','2026')""",
                [(i, r.text, *r.bbox) for i, r in enumerate(sample.observations)])
            conn.commit()
        old_bytes = old.read_bytes()
        lib = Library(self.db, [old, old])
        self.assertEqual(lib.search({"source": "1", "zone": "正文"})["items"][0]["name"], "样本甲")
        self.assertFalse(lib.search({"source": "1", "zone": "正文"})["items"][0]["can_link"])
        self.assertFalse(self.db.exists())
        lib.accept({"kind": "text", "name": "测试", "content": "新记录"})
        self.assertEqual(lib.search({"source": "0"})["total"], 1)
        self.assertEqual(old.read_bytes(), old_bytes)

    def test_review_survives_duplicate(self):
        options = dict(raw_text="收到材料\n明天合作项目", contact_hint="张三")
        ingest_capture(self.db, **options)
        oid = self.query("select id from ocr_observations where text like '明天%'")[0][0]
        record_ocr_review(self.db, observation_id=oid, action="reject", confirmed=True,
                          confirmation_text=REVIEW_CONFIRMATION_TEXT)
        ingest_capture(self.db, **options)
        self.assertEqual(self.query("select kind from capture_signals"), [])
        self.assertEqual(self.query("select * from relation_events"), [])
        self.assertEqual(self.lib.search({"query": "合作"})["total"], 0)
        self.assertEqual(self.query("select status from message_candidates where observation_id="+str(oid)),
                         [("rejected",)])

    def test_guard_rejects_focus_change_and_removes_untrusted_output(self):
        dest = self.root / "test.png"
        dest.write_bytes(b"synthetic")
        with patch("wsa.ocr.frontmost_window_id", side_effect=[1, 2]), \
                patch("wsa.connectors.capture_connector") as connector:
            connector.return_value.capture.return_value = dest
            with self.assertRaises(CaptureError):
                capture_screenshot(dest, mode="window")
            self.assertEqual(connector.return_value.capture.call_args.args[0].window_id, 1)
        self.assertFalse(dest.exists())

    def test_history_stops_on_chat_change_and_deduplicates(self):
        with patch("wsa.library.frontmost_window_id", return_value=5), \
                patch("wsa.library.capture_screenshot"), \
                patch("wsa.library.ocr_image", side_effect=[frame(), frame(), frame("其他会话")]):
            first = self.lib.accept({"kind": "history"})
            req = {"kind": "history", "session": first["session"]}
            self.assertFalse(self.lib.accept(req)["inserted"])
            with self.assertRaises(CaptureError):
                self.lib.accept(req)
        self.assertEqual(self.query("select name,last_interaction_at from people"), [("样本甲", None)])
        self.assertEqual(self.query("select image_path from captures"), [(None,)])

    def test_image_uses_same_title_and_no_original_is_retained(self):
        with patch("wsa.library.ocr_image", return_value=frame()) as recognize:
            result = self.lib.accept({"kind": "image", "content": base64.b64encode(b"test").decode()})
            self.assertEqual(result["name"], "样本甲")
            self.assertFalse(recognize.call_args.args[0].exists())

    def test_bad_image_does_not_abort_remaining_cli_files(self):
        paths = [self.root / f"p{i}.png" for i in range(3)]
        for p in paths:
            p.touch()
        with patch("wsa.cli.ocr_image", side_effect=[frame(), CaptureError("bad"), frame("样本丙")]), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            ret = main(["--db", str(self.db), "import-image", *map(str, paths)])
        self.assertEqual(ret, 2)
        self.assertEqual(self.query("select name from people order by id"), [("样本甲",), ("样本丙",)])

    def test_safe_archive_replacement_and_preview(self):
        manifest = self.root / "sample.tsv"
        manifest.write_text("filename\tarchive_path\n样本甲项目.pdf\t/tmp/private-dir/chart.pdf\n")
        args = dict(manifest_path=manifest, known_contacts=["样本甲"], min_score=0)
        import_wechat_archive_manifest(self.db, dry_run=True, **args)
        self.assertFalse(self.db.exists())
        import_wechat_archive_manifest(self.db, **args)
        before = self.query("select * from relationship_sources")
        self.assertEqual(len(before), 1)
        with patch("wsa.wechat_archive._insert_archive_source", side_effect=sqlite3.OperationalError("full")):
            with self.assertRaises(sqlite3.OperationalError):
                import_wechat_archive_manifest(self.db, replace=True, **args)
        self.assertEqual(self.query("select * from relationship_sources"), before)
        manifest.unlink()
        with self.assertRaises(ValueError):
            import_wechat_archive_manifest(self.db, replace=True, **args)
        self.assertEqual(self.query("select * from relationship_sources"), before)
        self.assertEqual(self.query("select last_interaction_at from people"), [(None,)])
        out = self.root / "test.json"
        ingest_capture(self.db, raw_text="验证码 123456", contact_hint="李四")
        export_local_data(self.db, out_path=out)
        self.assertNotIn("123456", out.read_text())
        self.assertNotIn("private-dir", out.read_text())
        self.assertEqual(json.loads(out.read_text())["db_path"], "social.db")
