import _env_guard  # noqa: F401

import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from wsa import friend_card, store, workbuddy
from wsa.contact_directory import read_directory
from wsa.observations import OCRObservation


def obs(text, x, y, w=.08, h=.018):
    return OCRObservation(text, .99, x, y, w, h)


def sample_obs(*, nickname="小林演示", wx="wx_demo_1024", region="示例地区", remark_val="添加备注名",
               cg="3个", added="2019-05-06", remark_inline=False, gender_ocr=False):
    rows = [
        obs("•微信 文件 编辑 显示 窗口 帮助", .013, .975, .167, .016),
        obs("9Q0 12月23日周三13:33", .801, .975, .196, .016),
        obs("搜索", .052, .931, .06, .014),
        obs("联系人", .049, .884, .044, .018),
        obs("侧栏联系人甲", .087, .816, .044, .018),
        obs("侧栏联系人乙", .089, .705, .05, .018),
        obs(nickname + ("上" if gender_ocr else ""), .567, .875, .064, .018),
        obs(f"微信号：{wx}", .568, .850, .089, .016),
        obs(f"地区：{region}", .568, .832, .064, .014),
        obs("朋友资料", .517, .776, .038, .018),
        obs("朋友圈", .517, .696, .029, .018),
        obs("更多信息", .516, .624, .039, .018),
        obs("发消息", .545, .465, .025, .016),
        obs("语音聊天", .605, .467, .033, .014),
        obs("视频聊天", .663, .465, .039, .018),
    ]
    if remark_inline:
        rows.append(obs(f"备注：{remark_val}", .517, .745, .10, .018))
    else:
        rows.append(obs("备注", .517, .745, .02, .018))
        rows.append(obs(remark_val, .567, .747, .048, .018))
    rows += [obs("共同群聊", .517, .593, .038, .018), obs(cg, .567, .595, .02, .016),
             obs("添加时间", .516, .565, .04, .019), obs(added, .567, .568, .054, .013)]
    return rows


class ParserTests(unittest.TestCase):
    def test_right_panel_only_fields_and_placeholders(self):
        d = friend_card.parse_friend_profile_observations(sample_obs())
        self.assertEqual(d["nickname"], "小林演示")
        self.assertEqual(d["wechat_id"], "wx_demo_1024")
        self.assertEqual(d["region"], "示例地区")
        self.assertEqual(d["remark"], "")
        self.assertEqual(d["display_name"], "小林演示")
        self.assertEqual(d["common_groups_count"], 3)
        self.assertEqual(d["added_date"], "2019-05-06")
        self.assertTrue(d["moments_section"])
        dumped = json.dumps(d, ensure_ascii=False)
        self.assertNotIn("侧栏联系人", dumped)
        self.assertNotIn("6734", dumped)
        self.assertNotIn("微信 文件", dumped)
        self.assertNotIn("语音聊天", json.dumps({k: d[k] for k in ("nickname", "wechat_id", "region", "remark", "extra")}, ensure_ascii=False))
        # Structured evidence {label, value} avoids colon-redaction side effects.
        self.assertEqual(d["field_evidence"]["wechat_id"]["value"], "wx_demo_1024")

    def test_gender_icon_suffix_only_stripped_for_mixed_latin(self):
        d1 = friend_card.parse_friend_profile_observations(sample_obs(nickname="小林Demo", gender_ocr=True))
        self.assertEqual(d1["nickname"], "小林Demo")
        d2 = friend_card.parse_friend_profile_observations(sample_obs(nickname="奋斗向上"))
        self.assertEqual(d2["nickname"], "奋斗向上")

    def test_popup_card_layout_multiline_nickname_and_signature(self):
        rows = [
            obs("•微信 文件 编辑", .013, .975, .1),
            obs("聊天标题-某人", .254, .928, .12),  # background chat header, outside card x
            obs("我通过了你的朋友验证请求", .298, .796, .22, .02),  # chat bubble above card
            obs("葛示例-行业研究⋯", .353, .624, .10, .02),
            obs("网络专版上", .353, .597, .067, .02),
            obs("微信号：demo_pop_778", .355, .575, .08, .014),
            obs("地区：测试大陆", .355, .557, .06, .013),
            obs("朋友资料", .302, .499, .04), obs("备注", .302, .470, .02), obs("添加备注名", .355, .474, .045),
            obs("朋友圈", .302, .418, .03), obs("更多信息", .302, .347, .04),
            obs("共同群聊", .302, .318, .04), obs("1个", .349, .318, .02),
            obs("个性签名", .302, .290, .04), obs("充电网络超充，万桩", .353, .286, .094),
            obs("畅通无阻覆盖", .353, .266, .065), obs("来源", .302, .242, .02),
            obs("通过群聊添加", .352, .242, .06), obs("添加时间", .302, .215, .04), obs("2026-12-07", .353, .217, .055),
            obs("发消息", .315, .116, .025), obs("语音聊天", .366, .116, .034),
            obs("远处的聊天回复内容", .882, .300, .08, .018),
        ]
        d = friend_card.parse_friend_profile_observations(rows)
        self.assertEqual(d["nickname"], "葛示例-行业研究网络专版")
        self.assertEqual(d["wechat_id"], "demo_pop_778")
        self.assertEqual(d["signature"], "充电网络超充，万桩畅通无阻覆盖")
        self.assertEqual(d["common_groups_count"], 1)
        self.assertEqual(d["added_date"], "2026-12-07")
        self.assertEqual(d["source_info"], "通过群聊添加")
        dumped = json.dumps(d, ensure_ascii=False)
        self.assertNotIn("我通过了你的朋友验证请求", dumped)
        self.assertNotIn("远处的聊天回复", dumped)
        self.assertNotIn("聊天标题", dumped)

    def test_inline_remark_and_separate_row_pairing(self):
        d = friend_card.parse_friend_profile_observations(sample_obs(remark_inline=True, remark_val="老张·合作"))
        self.assertEqual(d["remark"], "老张·合作")
        self.assertEqual(d["display_name"], "老张·合作")

    def test_invalid_non_profile_image_rejected(self):
        rows = [obs("普通聊天窗口", .05, .9), obs("你好呀", .3, .6)]
        with self.assertRaises(ValueError):
            friend_card.parse_friend_profile_observations(rows)

    def test_common_groups_multi_digit_and_extra_fields(self):
        rows = sample_obs(cg="128 个")
        rows.append(obs("标签", .517, .53, .03, .018))
        rows.append(obs("投资圈 老朋友", .567, .532, .08, .016))
        d = friend_card.parse_friend_profile_observations(rows)
        self.assertEqual(d["common_groups_count"], 128)
        self.assertEqual(d["tags"], ["投资圈", "老朋友"])


class ImportStorageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.db = self.root / "social.db"
        self.img = self.root / "card.png"
        self.img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 200)

    def runner(self, **kw):
        return lambda p: sample_obs(**kw)

    def import_card(self, confirmed=True, runner=None, phrase=friend_card.IMPORT_CONFIRM):
        return friend_card.import_friend_card(
            self.db, image_file=str(self.img), confirmed=confirmed,
            confirmation_text=phrase, ocr_runner=runner or self.runner())

    def test_confirm_required_and_create_update_history(self):
        with self.assertRaises(ValueError):
            self.import_card(confirmed=False)
        self.assertFalse(self.db.exists(), "unconfirmed import must not create DB")

        r1 = self.import_card()
        self.assertTrue(r1["created"])
        self.assertEqual(r1["card"]["wechat_id"], "wx_demo_1024")
        self.assertEqual(friend_card.list_friend_cards(self.db)["total"], 1)

        # Idempotent re-import of identical data records no new change event.
        r2 = self.import_card()
        self.assertFalse(r2["updated"])
        self.assertEqual(r2["changed_fields"], [])
        g = friend_card.get_friend_card(self.db, wechat_id="wx_demo_1024")
        self.assertEqual(len(g["history"]), 1)
        self.assertEqual(len(g["card"]["tags"]), 0)

        # Field update keeps audit trail.
        r3 = self.import_card(runner=self.runner(remark_val="合作朋友", region="新地区"))
        self.assertTrue(r3["updated"])
        self.assertIn("remark", r3["changed_fields"])
        g2 = friend_card.get_friend_card(self.db, query="合作朋友")
        self.assertEqual(g2["card"]["display_name"], "合作朋友")
        self.assertEqual(len(g2["history"]), 2)
        self.assertEqual(g2["history"][0]["action"], "update")

    def test_person_link_and_directory_display_and_no_read_ddl(self):
        # Contact exists in chat directory with exact nickname; friend card links to it.
        store.ingest_capture(self.db, raw_text="张三：你好", contact_hint="张三", source="manual")
        with sqlite3.connect(self.db) as c0:
            before_tables = set(r[0] for r in c0.execute("select name from sqlite_master where type='table'"))
        data = read_directory(self.db)
        self.assertEqual(data["crm"]["friend_cards"], [])
        with sqlite3.connect(self.db) as c1:
            after_tables = set(r[0] for r in c1.execute("select name from sqlite_master where type='table'"))
        self.assertEqual(before_tables, after_tables, "read_directory must not create card tables")

        self.import_card(runner=self.runner(nickname="张三"))
        d2 = read_directory(self.db, name="张三")
        self.assertEqual(d2["contact"]["friend_card"]["wechat_id"], "wx_demo_1024")
        self.assertEqual(len(read_directory(self.db)["friend_cards"]), 1)
        self.assertEqual(len(read_directory(self.db)["crm"]["friend_cards"]), 1)

    def test_schema8_db_keeps_version8_and_old_rows_untouched(self):
        store.init_db(self.db)
        store.ingest_capture(self.db, raw_text="张三：你好", contact_hint="张三", source="manual")
        with store.connect(self.db) as conn:
            for t in ("crm22_evidence", "crm22_suggestions", "crm22_task_meta", "crm22_sources", "crm22_messages", "crm22_receipts"):
                conn.execute(f"drop table {t}")
            conn.execute("delete from schema_migrations where version >= 9")
        with sqlite3.connect(self.db) as c:
            cap_cnt = c.execute("select count(*) from captures").fetchone()[0]
        r = self.import_card()
        self.assertTrue(r["created"])
        with sqlite3.connect(self.db) as c:
            self.assertEqual(c.execute("select max(version) from schema_migrations").fetchone()[0], 8)
            self.assertEqual(c.execute("select count(*) from captures").fetchone()[0], cap_cnt)
            self.assertEqual(c.execute("pragma foreign_key_check").fetchall(), [])
            self.assertEqual(c.execute("pragma integrity_check").fetchone()[0], "ok")
        # Old-style explicit schema protection still intact on schema_migrations version.
        with self.assertRaises(store.DatabaseMigrationError):
            store.init_db(self.db)
        self.assertEqual(friend_card.list_friend_cards(self.db)["total"], 1)

    def test_ambiguous_same_nickname_not_guessed(self):
        self.import_card()
        img2 = self.root / "card2.png"
        img2.write_bytes(b"\x89PNG\r\n\x1a\n" + b"1" * 200)
        friend_card.import_friend_card(self.db, image_file=str(img2), confirmed=True,
                                       confirmation_text=friend_card.IMPORT_CONFIRM,
                                       ocr_runner=self.runner(wx="wx_other_999"))
        out = friend_card.get_friend_card(self.db, query="小林演示")
        self.assertIsNone(out["card"])
        self.assertTrue(out["ambiguous"])
        self.assertEqual(len(out["candidates"]), 2)

    def test_workbuddy_ops_with_mocked_ocr(self):
        from unittest.mock import patch
        with patch("wsa.friend_card.parse_friend_profile_image") as m:
            m.side_effect = lambda path, ocr_runner=None: dict(
                friend_card.parse_friend_profile_observations(self.runner()(None)), _image_sha256="a" * 64, _image_name=Path(path).name)
            prev = workbuddy.call(self.db, "preview_friend_card", {"image_file": str(self.img)})
            self.assertEqual(prev["wechat_id"], "wx_demo_1024")
            self.assertFalse(self.db.exists())
            with self.assertRaises(ValueError):
                workbuddy.call(self.db, "import_friend_card", {"image_file": str(self.img)})
            res = workbuddy.call(self.db, "import_friend_card", {
                "image_file": str(self.img), "confirmed": True, "confirmation_text": friend_card.IMPORT_CONFIRM})
            self.assertTrue(res["created"])
            self.assertEqual(workbuddy.call(self.db, "list_friend_cards", {})["total"], 1)
            got = workbuddy.call(self.db, "get_friend_card", {"query": "小林演示"})
            self.assertEqual(got["card"]["wechat_id"], "wx_demo_1024")
            # Friend not in private chat captures still works via query (guard-compatible param).
            self.assertIsNotNone(got["card"])


class DeskFriendCardHttpTests(unittest.TestCase):
    def test_expert_desk_http_shows_friend_cards(self):
        from contextlib import closing
        import http.client, threading, importlib.util
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        db = root / "social.db"
        store.ingest_capture(db, raw_text="张三：你好", contact_hint="张三", source="manual")
        img = root / "card.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 200)
        friend_card.import_friend_card(db, image_file=str(img), confirmed=True,
                                       confirmation_text=friend_card.IMPORT_CONFIRM,
                                       ocr_runner=lambda p: sample_obs(nickname="张三"))
        spec = importlib.util.spec_from_file_location(
            "desk_fc", Path(__file__).resolve().parents[1] / "agent/workbuddy/haina-wechat-social-expert/skills/wsa-runtime/scripts/desk.py")
        desk_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(desk_mod)
        try:
            srv = desk_mod.Desk(db)
        except PermissionError:
            self.skipTest("sandbox loopback")
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        before = db.read_bytes()

        def get(path, headers=None):
            with closing(http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=4)) as c:
                c.request("GET", path, headers=headers or {})
                r = c.getresponse()
                return r.status, r.read().decode()

        st, page = get("/contacts")
        self.assertEqual(st, 200)
        self.assertIn("资料卡", page)
        self.assertNotIn("wx_demo_1024", page)
        token = __import__("re").search(r'<script nonce="([^"]+)">', page).group(1)
        st, body = get("/directory", {"X-WSA-Desk": token})
        self.assertEqual(st, 200)
        data = json.loads(body)
        self.assertEqual(len(data["crm"]["friend_cards"]), 1)
        self.assertEqual(data["crm"]["friend_cards"][0]["wechat_id"], "wx_demo_1024")
        self.assertEqual(db.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
