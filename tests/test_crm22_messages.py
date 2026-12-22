import _env_guard  # noqa: F401

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

from wsa import direct, structuring, task_extract, timeline, watch_service
from wsa.contact_directory import read_directory
from wsa.store import ingest_capture
import wsa.retention as retention

REF = "2026-12-22T10:00:00+08:00"
AT = datetime.fromisoformat(REF)


class StructuringTests(unittest.TestCase):
    def test_media_quote_kinds_and_no_inner_body(self):
        cases = {
            "[语音 19秒]": ("voice", "", False),
            "[图片中出现“请付款”]": ("image", "", False),
            "[文件 目录.pdf]": ("file", "", False),
            "[贴图文字 好的]": ("sticker", "", False),
            "[引用：请发入口] 已发": ("quote", "已发", True),
            "以上是打招呼的内容": ("system", "", False),
            "普通文字": ("text", "普通文字", True),
        }
        for raw, (kind, body, ext) in cases.items():
            with self.subTest(raw=raw):
                info = structuring.classify(raw)
                self.assertEqual(info["kind"], kind)
                self.assertEqual(info["body"], body)
                self.assertEqual(info["extractable"], ext)

    def test_time_quality_clock_only_and_cross_year_and_relative(self):
        d1 = structuring.anchor_details("昨天 09:32", AT)
        self.assertEqual(d1["time_anchor"], "2026-12-21T09:32:00+08:00")
        self.assertIsNone(d1["message_at"])
        self.assertEqual(d1["time_quality"], "relative")

        d2 = structuring.anchor_details("08:40", AT, historical_view=True)
        self.assertIsNone(d2["message_at"])
        self.assertEqual(d2["time_quality"], "clock_only")
        self.assertEqual(d2["anchor_raw"], "08:40")

        new_year = datetime.fromisoformat("2027-01-02T10:00:00+08:00")
        d3 = structuring.anchor_details("12月31日 18:00", new_year)
        self.assertTrue(d3["time_anchor"].startswith("2026-12-31T18:00"))
        self.assertEqual(d3["time_basis"], "inferred_year")
        self.assertIsNone(d3["message_at"])

    def test_media_and_quote_reply_never_create_tasks_from_quoted_or_image_text(self):
        db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "social.db"
        ingest_capture(db, raw_text="张三：[图片中出现“请付款”]\n张三：[引用：请提交报价单] 收到\n[贴图文字 好的]",
                       contact_hint="张三", source="manual", message_at=REF)
        tasks = read_directory(db)["crm"]["tasks"]
        self.assertEqual(tasks, [])

        ingest_capture(db, raw_text="张三：资料收到了，麻烦你提交样品清单。", contact_hint="张三",
                       source="manual", message_at=REF, distinct=True)
        t = read_directory(db)["crm"]["tasks"]
        self.assertEqual(len(t), 1)
        self.assertIn("提交样品清单", t[0]["title"])

    def test_directory_timeline_summary_consistency_and_unknown_interaction_stats(self):
        db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "social.db"
        ingest_capture(db, raw_text="我：好的\n张三：好\n张三：[语音 19秒]\n张三：[图片]\n张三：最终报价已发",
                       contact_hint="张三", source="manual", captured_at="2026-12-22T11:00:00+08:00",
                       interaction_at=None)
        ingest_capture(db, raw_text="张三：好", contact_hint="张三", source="manual",
                       captured_at="2026-12-23T11:00:00+08:00", interaction_at=None, distinct=True)
        data = read_directory(db)
        card = data["crm"]["contacts"][0]
        kinds = [e["kind"] for e in card["timeline"]]
        self.assertIn("voice", kinds)
        self.assertIn("image", kinds)
        self.assertNotIn("贴图文字", str(card["timeline"]))
        # Cross-day identical short reply kept twice
        self.assertEqual(sum(1 for e in card["timeline"] if e["summary"] == "好"), 2)
        # List summary comes from same filtered text stream, never media inner text
        self.assertIn("最终报价已发", card["summary"])
        self.assertIsNone(card["last_interaction_at"])
        self.assertEqual(data["crm"]["stats"]["interaction_unknown_count"], 1)
        self.assertEqual(data["crm"]["stats"]["active_7d"], 0)
        self.assertIn("crm22.messages", data["capabilities"])


class WatchPolicyTests(unittest.TestCase):
    def test_frame_decision_matches_window_cases(self):
        self.assertEqual(watch_service.frame_decision(app_name="WeChat", header_kind="group")["label"], "save_frame:no_body_ocr")
        self.assertEqual(watch_service.frame_decision(app_name="WeChat", header_kind="group")["body_ocr"], False)
        self.assertTrue(watch_service.frame_decision(app_name="WeChat", header_kind="group")["save_frame"])
        d = watch_service.frame_decision(app_name="WeChat", header_kind="private", sidebar_group=True)
        self.assertEqual(d["label"], "save_frame:right_pane_only")
        self.assertTrue(d["body_ocr"])
        self.assertEqual(watch_service.frame_decision(app_name="Finder")["label"], "no_frame")
        self.assertFalse(watch_service.frame_decision(app_name="WeChat", is_locked=True)["save_frame"])

    def test_run_records_background_and_locked_skip_reasons_without_db_write(self):
        for app in ("Finder", "loginwindow"):
            db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "social.db"
            captured_info = {}
            real_write = watch_service._write

            def spy_write(d, key, data):
                if key == "service":
                    captured_info.update(data)
                return real_write(d, key, data)

            ticks = {"n": 0}

            def fake_sleep(_):
                ticks["n"] += 1
                if ticks["n"] >= 2:
                    raise KeyboardInterrupt

            with patch.dict("os.environ", {"WSA_INTERACTION_MODE": "workbuddy"}), \
                    patch.object(watch_service, "frontmost_app_status", return_value=Mock(name=app)) as fa, \
                    patch.object(watch_service.time, "sleep", side_effect=fake_sleep), \
                    patch.object(watch_service, "WatchMenu", return_value=Mock()), \
                    patch.object(watch_service.proactive, "BriefReminder") as brief_cls, \
                    patch.object(watch_service, "_write", side_effect=spy_write):
                fa.return_value.name = app
                with self.assertRaises(KeyboardInterrupt):
                    watch_service.run(db, Mock())
            brief_cls.assert_not_called()
            reason = "screen_locked" if app == "loginwindow" else "background_app"
            self.assertGreaterEqual(captured_info.get("skip_reasons", {}).get(reason, 0), 1)
            self.assertFalse(db.exists())


class RetentionSafetyTests(unittest.TestCase):
    def test_a03_only_expired_managed_files_removed_and_symlinks_untouched(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        db = root / "social.db"
        photos = root / "captures"
        photos.mkdir()
        now = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)

        def add(name, age, managed):
            p = photos / name
            p.write_bytes(b"png-bytes")
            ingest_capture(db, raw_text=f"我明天提交报告{age}份内容", contact_hint="张三",
                           image_path=str(p), image_managed=managed, captured_at=(now - timedelta(days=age)).isoformat(),
                           interaction_at=None, source="manual", distinct=True)
            return p

        expired = add("wechat-20261210-090000-000001.png", 12, True)
        fresh = add("wechat-20261221-090000-000002.png", 1, True)
        unmanaged = add("wechat-20261201-090000-000003.png", 30, False)
        other_file = photos / "keep-notes.png"
        other_file.write_bytes(b"notes")
        link = photos / "link-to-old.png"
        link.symlink_to(fresh)

        preview = retention.sweep(db, 7, apply=False, now=now)
        self.assertEqual(preview["removed"], 0)
        self.assertTrue(expired.exists())
        result = retention.sweep(db, 7, apply=True, now=now)
        self.assertEqual(result["removed"], 1)
        self.assertFalse(expired.exists())
        self.assertTrue(fresh.exists() and unmanaged.exists() and other_file.exists() and link.is_symlink())


if __name__ == "__main__":
    unittest.main()
