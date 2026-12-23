import _env_guard  # noqa: F401

from pathlib import Path
import tempfile
import unittest

from wsa import structuring, timeline, workbuddy
from wsa.contact_directory import read_directory
from wsa.observations import OCRObservation
from wsa.store import ingest_capture


class FileFragmentFilterTests(unittest.TestCase):
    def test_realistic_docx_card_fragments_removed_keeping_text(self):
        text = "\n".join([
            "你好，正文参考已经整理好了。",
            "196.6K",
            "季度报告汇总.docx",
            "W",
            "22.2K",
            "调研笔记合集.docx",
            "W",
            "42.5K",
            "那我们明天下午再对一下结论。",
        ])
        out = timeline.filter_file_fragment_lines(text)
        self.assertEqual(out, "你好，正文参考已经整理好了。\n那我们明天下午再对一下结论。")
        # Idempotent
        self.assertEqual(timeline.filter_file_fragment_lines(out), out)

    def test_wrapped_pdf_filename_with_badge_and_size_removed(self):
        lines = [
            "这篇文献你先看看，重点看结论部分",
            "《版本目录学研究》（哲学社会",
            "科学版）来稿合订本.pdf",
            "PDF",
            "406.7K",
            "收到后跟我说一声",
        ]
        self.assertEqual(timeline.filter_file_fragment_lines("\n".join(lines)),
                         "这篇文献你先看看，重点看结论部分\n收到后跟我说一声")

    def test_orphan_size_and_badge_dropped_but_prose_kept(self):
        lines = [
            "文件大小是 12M 的压缩包我放在网盘了",
            "27.1K",
            "PDF",
            "我发你一个PDF格式的说明，注意查收。",
        ]
        out = timeline.filter_file_fragment_lines("\n".join(lines))
        self.assertEqual(out, "文件大小是 12M 的压缩包我放在网盘了\n我发你一个PDF格式的说明，注意查收。")
        # Lone W without nearby file cue stays untouched.
        self.assertEqual(timeline.filter_file_fragment_lines("今天天气不错\nW\n明天见"), "今天天气不错\nW\n明天见")

    def test_classify_size_only_as_non_extractable_file(self):
        c = structuring.classify("196.6K")
        self.assertEqual(c["kind"], "file")
        self.assertFalse(c["extractable"])
        c2 = structuring.classify("[文件 目录.pdf]")
        self.assertEqual(c2["kind"], "file")
        self.assertFalse(c2["extractable"])

    def test_geometry_bubbles_consume_offset_file_card_parts(self):
        def row(text, x, y, w=.06, h=.02, source="vision-right-body"):
            return OCRObservation(text, .99, x, y, w, h, source=source)
        from wsa.layout import Layout
        body = (
            row("参考文档如下，请查收。", .434, .62, .20),
            row("绪论.docx", .432, .328, .075, .025),
            row("W", .657, .306, .02, .022),
            row("27.1K", .431, .294, .036, .019),
            row("：微信电脑版", .433, .247, .091, .02),
            row("另一行普通文字回复", .434, .16, .16, .022),
        )
        layout = Layout("张三", body)
        bs = timeline.bubbles(layout, __import__("datetime").datetime(2026, 12, 23, 16, 0))
        file_bubbles = [b for b in bs if b.kind == "file"]
        self.assertEqual(len(file_bubbles), 1)
        self.assertEqual(file_bubbles[0].body, "[文件 绪论.docx]")
        texts = [b.body for b in bs if b.kind == "text"]
        for leaked in ("27.1K", "W", "绪论.docx"):
            self.assertFalse(any(leaked in t for t in texts), f"{leaked} leaked in {texts}")

    def test_directory_timeline_summary_and_tasks_skip_files(self):
        db = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "social.db"
        raw = "\n".join([
            "张三：你好，麻烦发一下会议记录",
            "季度会议记录整理.docx",
            "PDF",
            "18.5K",
            "我：好的，下午整理后回复你",
        ])
        ingest_capture(db, raw_text=raw, contact_hint="张三", source="manual",
                       message_at="2026-12-23T10:00:00+08:00")
        c = read_directory(db, name="张三")["contact"]
        self.assertIsNotNone(c)
        sums = [m["summary"] for m in c["timeline"]]
        self.assertFalse(any("季度会议记录整理.docx" in s or s == "18.5K" or s == "PDF" for s in sums), sums)
        self.assertNotIn(".docx", c["summary"])
        self.assertNotIn("18.5K", c["summary"])
        self.assertTrue(any("会议记录" in s for s in sums))
        # Timeline read path never mutates DB.
        before = db.read_bytes()
        read_directory(db, name="张三")
        self.assertEqual(db.read_bytes(), before)

    def test_size_with_transfer_status_and_wrapped_filename_bubble(self):
        text = "样例文档.docx\n90.7K 对方上传中"
        self.assertEqual(timeline.filter_file_fragment_lines(text), "")
        for fn_only in ("某主题资料汇总.docx", "第一章资料\n第二章资料定稿，docx", "样本备注v2.pdf"):
            self.assertEqual(structuring.classify(fn_only)["kind"], "file")
        # Normal prose with a file mention is not a pure filename bubble.
        self.assertNotEqual(structuring.classify("方案.pdf已经发你邮箱了，请查收。")["kind"], "file")
        self.assertNotEqual(structuring.classify("文件叫 方案.pdf 请查收一下")["kind"], "file")

    def test_reconstruct_and_search_skip_file_bubbles(self):
        from wsa import workbuddy, direct, timeline
        from wsa.store import ingest_capture
        db = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "social.db"
        # Window-like OCR observations with a file card followed by real text
        rows = [
            OCRObservation("搜索", .99, .05, .96, .09, .02, source="vision-right-body"),
            OCRObservation("张三", .99, .36, .96, .06, .02, source="vision-right-validated"),
            OCRObservation("季度复盘材料.docx", .99, .43, .80, .12, .02, source="vision-right-body"),
            OCRObservation("W", .99, .65, .79, .02, .02, source="vision-right-body"),
            OCRObservation("18.2K", .99, .43, .76, .04, .02, source="vision-right-body"),
            OCRObservation("这部分才是正文文字内容", .99, .43, .65, .20, .02, source="vision-right-body"),
        ]
        ingest_capture(db, raw_text="\n".join(r.text for r in rows), source="workbuddy-watch",
                       observations=rows, interaction_at=None)
        # Search for filename token must not surface the file bubble.
        res = workbuddy.call(db, "search_messages", {"query": "季度复盘材料"})
        self.assertEqual(res["total"], 0, res)
        res2 = workbuddy.call(db, "search_messages", {"query": "正文文字内容"})
        self.assertGreaterEqual(res2["total"], 1)


if __name__ == "__main__":
    unittest.main()
