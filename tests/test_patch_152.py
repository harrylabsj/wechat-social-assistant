import _env_guard  # noqa: F401

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from wsa.cli import _evidence_for_suggestion
from wsa.feedback import record_feedback
from wsa.identity import change
from wsa.library import Library
from wsa.observations import OCRObservation
from wsa.reviews import REVIEW_CONFIRMATION_TEXT, record_ocr_review
from wsa.store import connect, ingest_capture
from wsa.suggestions import build_suggestions
from wsa.web import capture_detail


EARLY = "2026-12-19T10:00:00+08:00"
RECENT = "2026-12-21T10:00:00+08:00"
NOW = "2026-12-22T10:00:00+08:00"
OLD = "2020-01-01T10:00:00+08:00"


class PatchTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "social.db"
        self.lib = Library(self.db)

    def add(self, text, at=NOW, **kwargs):
        return ingest_capture(self.db, raw_text=text, contact_hint="张三", captured_at=at, **kwargs)

    def review(self, text, action, **kwargs):
        with connect(self.db) as conn:
            oid = conn.execute("select id from ocr_observations where text=?", (text,)).fetchone()[0]
        record_ocr_review(self.db, observation_id=oid, action=action, confirmed=True,
                          confirmation_text=REVIEW_CONFIRMATION_TEXT, **kwargs)

    def assign(self, query):
        row = self.lib.search({"query": query})["items"][0]
        change(self.db, dict(row, action="assign", confirmed=True, name="李四"))
        with connect(self.db) as conn:
            return dict(conn.execute("select name,last_interaction_at from people"))

    def test_backfill_cannot_supply_or_displace_recent_evidence(self):
        self.add("项目进度已经确认", RECENT)
        before = build_suggestions(self.db, as_of=NOW)
        self.assertTrue(before)
        for i in range(6):
            self.add(f"我还没回复你，明天开会第{i}次", message_at=OLD, source="manual")
        self.lib.accept(dict(kind="text", name="张三", content="我还没回复你，明天讨论项目", message_at=OLD))
        self.assertEqual(build_suggestions(self.db, as_of=NOW), before)

    def test_only_old_message_is_not_a_new_task(self):
        self.add("我还没回复你，明天见面", message_at=OLD, source="manual")
        self.assertFalse(build_suggestions(self.db, as_of=NOW))

    def test_recent_explicit_message_uses_message_clock(self):
        self.add("你还没回复我", message_at=RECENT)
        suggestion, = build_suggestions(self.db, as_of=NOW)
        self.assertEqual(suggestion.action, "补回复")
        self.assertEqual(suggestion.evidence_event_at, RECENT)
        self.assertEqual(suggestion.evidence_captured_at, NOW)
        self.add("另一次补录", "2026-12-22T10:01:00+08:00", interaction_at=None)
        self.assertEqual(_evidence_for_suggestion(self.db, suggestion).captured_at, NOW)
        record_feedback(self.db, person_name="张三", action="mark_done",
                        created_at="2026-12-21T12:00:00+08:00")
        self.assertFalse(build_suggestions(self.db, as_of=NOW))

    def test_group_backfill_does_not_fall_back_to_unfiltered_profile(self):
        ingest_capture(self.db, contact_hint="项目群（2）", raw_text="群成员A\n你还没回复我，明天聊项目",
                       message_at=OLD, captured_at=NOW)
        self.assertFalse(build_suggestions(self.db, as_of=NOW))

    def test_move_rebuilds_both_clocks_and_ignores_passive_captures(self):
        self.add("前次沟通", EARLY)
        self.add("最近沟通", NOW, message_at=RECENT)
        self.add("仅截图", NOW, interaction_at=None)
        self.assertEqual(self.assign("最近沟通"), {"张三": EARLY, "李四": RECENT})
        self.assertEqual(self.assign("仅截图"), {"张三": EARLY, "李四": RECENT})
        self.assertEqual(self.assign("前次沟通"), {"张三": None, "李四": RECENT})

    def test_reassign_legacy_manual_preserves_external_source(self):
        self.add("手动记录", RECENT, source="manual")
        with connect(self.db) as conn:
            conn.execute("drop table if exists capture_interactions")
            conn.execute("""insert into relationship_sources
                (person_name,source_type,title,occurred_at,text_hash,imported_at,created_at,updated_at)
                values ('张三','note','test',?,'test',?,?,?)""", (EARLY,NOW,NOW,NOW))
        self.assertEqual(self.assign("手动记录"), {"张三": EARLY, "李四": RECENT})

    def test_ax_controls_never_reenter_export(self):
        rows = tuple(OCRObservation(text, .99, x, y, .1, .02, source="accessibility", role=role)
                     for text,x,y,role in [("搜索",.05,.96,"AXTextField"),("张三",.23,.96,"AXStaticText"),
                                           ("聊天内容",.3,.8,"AXStaticText"),("草稿内容",.4,.1,"AXTextField"),
                                           ("按钮文字",.5,.1,"AXButton")])
        self.add("\n".join(o.text for o in rows), observations=rows)
        self.assertEqual(self.lib.search({"export": True})["items"][0]["body"], "聊天内容")
        self.assertEqual(self.lib.search({"query": "草稿"})["total"], 0)

    def test_reject_all_keeps_empty_effective_text(self):
        saved = self.add("需要排除的内容")
        self.review("需要排除的内容", "reject")
        detail = capture_detail(self.db, saved.capture_id)
        self.assertEqual(detail["effective_text"], "")
        self.assertEqual(detail["raw_text"], "需要排除的内容")
        self.assertFalse(self.lib.search({"export": True})["items"])

    def test_reviewed_history_preserves_boundaries_and_corrected_text(self):
        rows = tuple(OCRObservation(t,.99,x,y,.08,.02) for t,x,y in [
            ("演示聊天记录",.04,.91), ("张三",.13,.83), ("2026年9月10日 10:00",.72,.83),
            ("第一段",.13,.79), ("李四",.13,.68), ("2026年9月10日 10:01",.72,.68), ("第二段",.13,.63)])
        self.add("\n".join(o.text for o in rows), observations=rows)
        def messages():
            return [i["body"] for i in self.lib.search({"zone":"消息","export":True})["items"]]
        before = messages()
        self.assertEqual(len(before), 2)
        self.review("第一段", "accept")
        self.assertEqual(messages(), before)
        self.review("第一段", "correct", corrected_text="修订内容")
        self.assertEqual(messages()[0], before[0].replace("第一段", "修订内容"))
        self.review("2026年9月10日 10:01", "reject")
        self.assertEqual(messages(), [before[0].replace("第一段", "修订内容")])
        self.review("第一段", "reject")
        self.assertEqual(messages(), [])

    def test_export_requires_unchanged_snapshot_across_pages(self):
        for i in range(41):
            self.add(f"正文编号{i}")
        first = self.lib.search({"export": True})
        request = dict(export=True, page=1, snapshot=first["snapshot"])
        last = self.lib.search(request)
        self.assertEqual(len({i["id"] for i in first["items"] + last["items"]}), 41)
        self.assign("正文编号40")
        with self.assertRaises(ValueError):
            self.lib.search(request)
        request["snapshot"] = self.lib.search({"export": True})["snapshot"]
        self.add("新增正文")
        with self.assertRaises(ValueError):
            self.lib.search(request)
        with self.assertRaises(ValueError):
            self.lib.search(dict(export=True, page=1))
