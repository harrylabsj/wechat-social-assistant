import _env_guard  # noqa: F401

from pathlib import Path
import sqlite3
import tempfile
import unittest

from wsa import identity, store
from wsa.contact_directory import read_directory
from wsa.observations import OCRObservation
from test_friend_card import sample_obs
from wsa import friend_card


class CardAssignmentAndBubbleTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "social.db"

    def _import(self, nickname, remark=""):
        img = self.db.with_suffix(".png")
        img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 120)
        return friend_card.import_friend_card(
            self.db, image_file=str(img), confirmed=True,
            confirmation_text=friend_card.IMPORT_CONFIRM,
            ocr_runner=lambda p: sample_obs(nickname=nickname, remark_val=remark or "添加备注名"),
            photo_provider=lambda: None)

    def test_ambiguous_card_never_shown_in_list_or_detail(self):
        for n in ("张三", "李四"):
            store.ingest_capture(self.db, raw_text=n + "：你好", contact_hint=n, source="manual")
        imp = self._import("张三", "李四")
        card_id = imp["card_id"]
        d = read_directory(self.db)["crm"]
        self.assertEqual(sum(bool(c.get("friend_card")) for c in d["contacts"]), 0)
        self.assertEqual(len(d["friend_cards"]), 1)
        # Individual detail views also must not show the ambiguous card.
        self.assertNotIn("friend_card", read_directory(self.db, name="张三")["contact"])
        self.assertNotIn("friend_card", read_directory(self.db, name="李四")["contact"])

    def test_unambiguous_and_confirmed_person_card_still_attaches(self):
        store.ingest_capture(self.db, raw_text="张三：你好", contact_hint="张三", source="manual")
        store.ingest_capture(self.db, raw_text="李四：在吗", contact_hint="李四", source="manual")
        # Card bound to 李四 person_id while nickname equals 张三: person_id binding takes priority and is unique.
        p_lisi = None
        with sqlite3.connect(self.db) as c:
            p_lisi = c.execute("select id from people where name='李四'").fetchone()[0]
        imp = self._import("张三")
        from wsa.store import connect
        with connect(self.db) as conn:
            conn.execute("update contact_friend_cards set person_id=? where card_id=?", (p_lisi, imp["card_id"]))
            conn.commit()
        d = read_directory(self.db)["crm"]
        by_name = {c["name"]: c.get("friend_card") for c in d["contacts"]}
        self.assertIsNotNone(by_name["李四"])
        self.assertIsNone(by_name["张三"])

    def _window_rows(self, left_lines, right_lines, clock_cx=.67):
        rows = [OCRObservation("搜索", .99, .05, .96, .09, .02, source="vision-right-body"),
                OCRObservation("张三", .99, .36, .96, .06, .02, source="vision-right-validated")]
        y = .88
        for i in range(max(len(left_lines), len(right_lines))):
            if i < len(right_lines):
                t = right_lines[i]
                w = .36 if i < len(right_lines) - 1 else .12
                rows.append(OCRObservation(t, .99, .89 - w, y, w, .025, source="vision-right-body"))
            if i < len(left_lines):
                t = left_lines[i]
                w = .40 if i < len(left_lines) - 1 else .10
                rows.append(OCRObservation(t, .99, .434, y - .012, w, .025, source="vision-right-body"))
            y -= .11
        rows.append(OCRObservation(f"{int(clock_cx*100):02d}:30", .99, clock_cx - .02, .93, .04, .018, source="vision-right-body"))
        return rows

    def test_multi_width_long_bubbles_group_into_turns_and_dedupe_scroll(self):
        # Left long bubble (4 lines at x=.434, right edge .834) and right long bubble (5 lines right-aligned to .89)
        rows = [OCRObservation("搜索", .99, .05, .96, .09, .02, source="vision-right-body"),
                OCRObservation("张三", .99, .36, .96, .06, .02, source="vision-right-validated"),
                OCRObservation("20:00", .99, .65, .93, .04, .018, source="vision-right-body")]
        for i in range(4):
            w = .40 if i < 3 else .12
            rows.append(OCRObservation(f"左侧长消息第{i+1}行内容文字", .99, .434, .85 - .028*i, w, .025, source="vision-right-body"))
        for i in range(5):
            w = .40 if i < 4 else .12
            rows.append(OCRObservation(f"右侧长消息第{i+1}行内容文字", .99, .49, .62 - .028*i, w, .025, source="vision-right-body"))
        img = self.db.with_suffix(".png")
        img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 200)
        store.ingest_capture(self.db, raw_text="\n".join(r.text for r in rows), source="workbuddy-watch",
                             observations=rows, interaction_at=None)
        c = read_directory(self.db, name="张三")["contact"]
        kinds = [m for m in c["timeline"] if m["kind"] == "text"]
        self.assertEqual(len(kinds), 2, f"expected 2 grouped bubbles, got {[(m['summary'], m['direction']) for m in kinds]}")
        dirs = {m["direction"] for m in kinds}
        self.assertNotIn("unknown", dirs)
        self.assertEqual(dirs, {"incoming", "outgoing"})


if __name__ == "__main__":
    unittest.main()
