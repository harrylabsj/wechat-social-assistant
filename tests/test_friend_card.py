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

    @staticmethod
    def floating(left=.14,top=.89,scale=1,wx="demo_friend_123"):
        def row(text,x,y,w=.1):
            return obs(text,left+x*scale,top-y*scale,w*scale,.026*scale)
        return [row("张三！",.23,0),row("称：错读",.23,.04),
                row("微信号："+wx,.235,.075,.33),row("地区：上海",.235,.11),
                row("朋友资料",0,.18,.175),row("备注",0,.23),row("张三",.23,.23),
                row("标签",0,.28),row("老朋友",.235,.28),row("更多信息",0,.40,.17),
                row("共同群聊",0,.45,.17),row("12个",.23,.45),
                row("添加时间",0,.55,.17),row("2021-01-02",.235,.55,.25),
                row("发消息",.05,.72),row("语音聊天",.3,.72)]

    def test_floating_positions_and_scales(self):
        for x,y,k in ((.14,.89,1),(.02,.77,.6),(.35,.71,.52),(.68,.52,.32)):
            with self.subTest(left=x,top=y,scale=k):
                rows=self.floating(x,y,k)+[obs("背景聊天内容",.95,y-.28*k,.04)]
                data=friend_card.parse_friend_profile_observations(rows)
                self.assertEqual((data["nickname"],data["remark"]),("张三","张三"))
                self.assertEqual(data["wechat_id"],"demo_friend_123")
                self.assertEqual(data["region"],"上海")
                self.assertEqual(data["tags"],["老朋友"])
                self.assertEqual(data["added_date"],"2021-01-02")
                self.assertEqual(data["common_groups_count"],12)
                self.assertAlmostEqual(data["_avatar_geom"]["gap"],.235*k)
                self.assertNotIn("背景聊天内容",str(data))
                self.assertNotIn("错读",str(data))

    def test_reject_ambiguous_cards_and_sidebar(self):
        a=self.floating(.04,.9,.42)
        b=self.floating(.55,.9,.42,"demo_second")
        for rows in (a+b,a+self.floating(.04,.48,.42,"demo_second"),
                     [obs("朋友资料",.05,.7),obs("共同群聊",.05,.6),obs("添加时间",.05,.51)]):
            with self.assertRaises(ValueError):
                friend_card.parse_friend_profile_observations(rows)

    def test_popup_over_a_chat_honours_collection_switch(self):
        from unittest.mock import patch
        from wsa import watch_service, ocr
        rows=self.floating()
        text=ocr.OCRText("\n".join(r.text for r in rows),tuple(rows))
        with patch.object(watch_service,"_try_ingest_friend_card",return_value="card_updated") as ingest:
            self.assertEqual(watch_service._profile_overlay(None,"s",{"capture_friend_cards":False},None,text),"filtered:profile_skipped")
            ingest.assert_not_called()
            self.assertEqual(watch_service._profile_overlay(None,"s",{},None,text),"card_updated")
            ingest.assert_called_once()
            self.assertIsNone(watch_service._profile_overlay(None,"s",{},None,"请告诉我微信号和朋友资料"))

    def test_clipped_profile_does_not_become_chat(self):
        from unittest.mock import patch
        from wsa import watch_service, ocr
        rows = [r for r in self.floating() if r.text not in ("朋友资料", "更多信息")]
        text = ocr.OCRText("\n".join(r.text for r in rows), tuple(rows))
        with patch.object(watch_service,"_try_ingest_friend_card",return_value="card_created") as ingest:
            self.assertTrue(watch_service._profile_overlay(None,"s",{"capture_friend_cards":False},None,text))
            ingest.assert_not_called()
            self.assertIn(watch_service._profile_overlay(None,"s",{},None,text),
                          ("card_created","filtered:profile_ambiguous"))
            chat = ocr.OCRText("这是我的微信号",tuple([obs("这是我的微信号",.25,.3)] + rows[3:]))
            self.assertIsNone(watch_service._profile_overlay(None,"s",{},None,chat))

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

    def auto(self, **kw):
        return friend_card.import_friend_card(
            self.db, image_file=str(self.img), confirmed=True,
            confirmation_text=friend_card.IMPORT_CONFIRM, ocr_runner=self.runner(**kw),
            automatic=True, still_allowed=lambda: True)

    def chat(self, name="张三"):
        store.ingest_capture(self.db, raw_text=name+"：已收到资料", contact_hint=name, source="manual")

    def test_common_group_popover_merge_and_replay(self):
        def scan(*names, count=3, title=3):
            rows = sample_obs(cg=f"{count}个")
            if names:
                rows.append(obs(f"{title}个共同群聊", .722, .66, .054))
                rows.extend(obs(name, .709, .61-.05*i, .08) for i,name in enumerate(names))
            rows.append(obs("左栏群名", .05, .61))
            return friend_card.import_friend_card(self.db, image_file=str(self.img), confirmed=True,
                confirmation_text=friend_card.IMPORT_CONFIRM, automatic=True, still_allowed=lambda:True,
                ocr_runner=lambda _: rows)
        first = scan()
        self.assertEqual(first["card"]["common_group_names"], [])
        self.assertFalse(scan("计数冲突", title=2)["updated"])
        self.assertFalse(scan("省略…")["updated"])
        self.assertEqual(scan("甲群", "乙群")["card"]["common_group_names"], ["甲群","乙群"])
        self.assertFalse(scan()["updated"])
        self.assertEqual(scan("乙群", "丙群")["card"]["common_group_names"], ["甲群","乙群","丙群"])
        self.assertFalse(scan("乙群", "丙群")["updated"])
        self.assertEqual(friend_card.list_friend_cards(self.db, query="乙群")["total"], 1)
        result = scan("新群", count=1, title=1)
        self.assertEqual(result["card"]["common_groups_count"], 1)
        self.assertEqual(result["card"]["common_group_names"], ["新群"])
        self.assertEqual(first["card_id"], result["card_id"])

    def test_separate_popup_requires_recent_same_session_and_unchanged_card(self):
        from unittest.mock import patch
        from wsa import watch_service as watch
        card = self.auto(cg="1个")["card"]
        cid = card["card_id"]
        context = ("session", "2027-01-01T12:00:00+08:00", (cid, card["source"]["updated_at"]))
        popup = [obs("1个共同群聊", .36, .75, .28, .07),
                 obs("图", .18, .54, .04, .05), obs("项目组", .28, .54, .22, .06)]
        def read(previous, seconds=5, session="session", rows=popup):
            with patch("wsa.ocr.ocr_image_observations", return_value=rows):
                return watch._try_ingest_friend_card(self.db, session, watch._policy(self.db), self.img,
                    stamp=f"2027-01-01T12:00:{seconds:02d}+08:00", previous_card=previous)
        self.assertIsNone(read(None))
        self.assertIsNone(read(context, seconds=25))
        self.assertIsNone(read(context, session="other"))
        self.assertIsNone(read(context, rows=[obs("2个共同群聊", .36, .75, .28, .07), *popup[1:]]))
        self.assertEqual(read(context), "card_updated")
        self.assertIsNone(read(context))
        self.assertEqual(friend_card.get_friend_card(self.db, card_id=cid)["card"]["common_group_names"], ["项目组"])

    def test_auto_import_links_unique_private_name_and_replays(self):
        self.chat()
        result = self.auto(nickname="张三")
        self.assertTrue(result["created"])
        self.assertFalse(self.auto(nickname="张三")["updated"])
        with store.connect(self.db) as conn:
            pid, wx = conn.execute("select id,wechat_id from people where name='张三'").fetchone()
            self.assertEqual((result["card"]["person_id"], wx), (pid, "wx_demo_1024"))
            self.assertEqual(conn.execute("select count(*) from contact_friend_card_events").fetchone()[0],1)

    def test_auto_import_links_unique_remark_without_replacing_name(self):
        self.chat()
        card = self.auto(nickname="李四",remark_val="张三")["card"]
        self.assertEqual(card["display_name"],"张三")
        self.assertIsNotNone(card["person_id"])
        self.assertEqual(read_directory(self.db,name="张三")["contact"]["wechat_id"],"wx_demo_1024")

    def test_conflicting_names_accounts_and_group_only_are_not_claimed(self):
        self.chat()
        self.chat("李四")
        with self.assertRaises(friend_card.CardConflict):
            self.auto(nickname="李四",remark_val="张三")
        with store.connect(self.db) as conn:
            conn.execute("update people set wechat_id='other_wx' where name='张三'")
        with self.assertRaises(friend_card.CardConflict):
            self.auto(nickname="张三")
        with self.assertRaises(friend_card.CardConflict):
            self.auto(nickname="李四",wx="other_wx")
        from wsa import group_friends
        group_friends.ingest_group_friend_messages(self.db,[group_friends.GroupFriendMessage(
            "王五","王五","收到通知","项目群")])
        with self.assertRaises(friend_card.CardConflict):
            self.auto(nickname="王五")

    def test_auto_import_preserves_manual_clear_and_hidden(self):
        from wsa import crm
        self.chat()
        with store.connect(self.db) as conn:
            crm.apply_profile_patch(conn,"张三",{"wechat_id":"another_id"})
            crm.apply_profile_patch(conn,"张三",{"wechat_id":""})
        with self.assertRaises(friend_card.CardConflict):
            self.auto(nickname="张三")
        self.chat("李四")
        workbuddy.call(self.db,"set_contact_visibility",dict(name="李四",visible=False,confirmed=True,
            confirmation_text=crm.VISIBILITY_CONFIRM))
        with self.assertRaises(friend_card.CardConflict):
            self.auto(nickname="李四")

    def test_independent_card_can_link_when_private_chat_arrives(self):
        self.assertIsNone(self.auto(nickname="张三")["card"]["person_id"])
        self.chat()
        result = self.auto(nickname="张三")
        self.assertTrue(result["updated"])
        self.assertIn("person_id",result["changed_fields"])
        self.assertIsNotNone(result["card"]["person_id"])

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
        from wsa.group_friends import load_known_friends
        self.assertNotIn("小林演示", load_known_friends(self.db))

    def test_watch_default_real_import_and_manual_field_protection(self):
        from unittest.mock import patch
        from wsa import watch_service as watch
        store.init_db(self.db)
        with patch.object(watch, "_allowed", return_value=True), patch(
                "wsa.ocr.ocr_image_observations", return_value=sample_obs()) as ocr, patch.object(
                friend_card, "extract_avatar_photo", return_value=None):
            policy = watch._policy(self.db)
            self.assertTrue(policy["capture_friend_cards"])
            disabled = dict(policy, capture_friend_cards=False)
            self.assertIsNone(watch._try_ingest_friend_card(self.db, "test", disabled, self.img))
            ocr.assert_not_called()
            self.assertEqual(watch._try_ingest_friend_card(self.db, "test", policy, self.img), "card_created")
            card = friend_card.get_friend_card(self.db, wechat_id="wx_demo_1024")["card"]
            friend_card.update_friend_card(self.db, card_id=card["card_id"], patch={"region": "手动地区"},
                                           confirmed=True, confirmation_text=friend_card.UPDATE_CONFIRM)
            self.assertEqual(watch._try_ingest_friend_card(self.db, "test", policy, self.img), "card_unchanged")
            self.assertEqual(friend_card.get_friend_card(self.db, card_id=card["card_id"])["card"]["region"], "手动地区")
            friend_card.update_friend_card(self.db, card_id=card["card_id"], patch={"region": ""},
                                           confirmed=True, confirmation_text=friend_card.UPDATE_CONFIRM)
            self.assertEqual(watch._try_ingest_friend_card(self.db, "test", policy, self.img), "card_unchanged")
            self.assertFalse(friend_card.get_friend_card(self.db, card_id=card["card_id"])["card"]["region"])

    def test_preview_rejects_file_ocr_and_version_changes(self):
        from unittest.mock import patch
        store.init_db(self.db)
        with patch("wsa.ocr.ocr_image_observations", return_value=sample_obs()) as ocr, patch.object(
                friend_card, "extract_avatar_photo", return_value=None):
            request = {"image_file": str(self.img)}
            prev = workbuddy.call(self.db, "preview_friend_card", request)
            args = dict(request, preview_ref=prev["preview_ref"], confirmed=True,
                        confirmation_text=friend_card.IMPORT_CONFIRM)
            token = workbuddy.SESSION_SCOPE.set("another-conversation")
            try:
                with self.assertRaises(ValueError):
                    workbuddy.call(self.db, "import_friend_card", args)
            finally:
                workbuddy.SESSION_SCOPE.reset(token)
            original = self.img.read_bytes()
            self.img.write_bytes(original + b"x")
            with self.assertRaises(ValueError):
                workbuddy.call(self.db, "import_friend_card", args)
            self.img.write_bytes(original)
            ocr.return_value = sample_obs(region="新地区")
            with self.assertRaises(ValueError):
                workbuddy.call(self.db, "import_friend_card", args)
            ocr.return_value = sample_obs()
            self.assertTrue(workbuddy.call(self.db, "import_friend_card", args)["created"])
            with self.assertRaises(ValueError):
                workbuddy.call(self.db, "import_friend_card", args)

    def test_workbuddy_ops_with_mocked_ocr(self):
        from unittest.mock import patch
        with patch("wsa.friend_card.parse_friend_profile_image") as m:
            m.side_effect = lambda path, ocr_runner=None: dict(
                friend_card.parse_friend_profile_observations(self.runner()(None)), _image_sha256=friend_card.hashlib.sha256(Path(path).read_bytes()).hexdigest(), _image_name=Path(path).name)
            prev = workbuddy.call(self.db, "preview_friend_card", {"image_file": str(self.img)})
            self.assertEqual(prev["wechat_id"], "wx_demo_1024")
            self.assertFalse(self.db.exists())
            with self.assertRaises(ValueError):
                workbuddy.call(self.db, "import_friend_card", {"image_file": str(self.img)})
            res = workbuddy.call(self.db, "import_friend_card", {
                "image_file": str(self.img), "preview_ref": prev["preview_ref"], "confirmed": True, "confirmation_text": friend_card.IMPORT_CONFIRM})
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
        # Merged contact + card layout contract
        self.assertNotIn('friend_cards:"资料卡"', page)
        self.assertIn('const views={contacts:"联系人",tags:"标签",categories:"分类",tasks:"待办",care:"维护"}', page)
        self.assertNotIn("独立资料卡", page)
        self.assertIn('["contacts","联系人",directoryRows.length', page)
        self.assertIn('for(const friend of directoryRows)', page)
        self.assertIn("friendCardTopSection", page)
        self.assertIn('friendCardTopSection({},c,personHeader())',page)
        self.assertIn('const card=friendCardTopSection(c,fc,head)',page)
        self.assertIn('sec.append(head,el("h3","朋友资料卡"))',page)
        self.assertIn('add(main,"名字",display)',page)
        self.assertIn('add(main,"添加时间",fc.added_date)',page)
        self.assertIn('展开全部 ▾',page)
        self.assertIn('收起全部 ▴',page)
        self.assertNotIn('section("联系人档案")',page)
        detail=page.split("async function detail(name,opt)",1)[1].split("function renderMetrics",1)[0]
        positions=[detail.index(k) for k in ("root.replaceChildren(backBar(),card)", "root.append(insight)", "root.append(tasks)", "root.append(conv)")]
        self.assertEqual(positions, sorted(positions))
        self.assertIn('if(initialHash==="#friend_cards")', page)

    def test_desk_preferred_port_and_conflict_fallback(self):
        import socket
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        db = root / "social.db"
        store.ingest_capture(db, raw_text="张三：你好", contact_hint="张三", source="manual")
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "desk_port", Path(__file__).resolve().parents[1] / "agent/workbuddy/haina-wechat-social-expert/skills/wsa-runtime/scripts/desk.py")
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            free_port = s.getsockname()[1]
        try:
            srv1 = m.Desk(db, port=free_port)
        except PermissionError:
            self.skipTest("sandbox loopback")
        self.addCleanup(srv1.server_close)
        self.assertEqual(srv1.server_port, free_port)
        srv2 = m.Desk(db, port=free_port)
        self.addCleanup(srv2.server_close)
        self.assertNotEqual(srv2.server_port, free_port, "occupied preferred port must fall back to an ephemeral port")


if __name__ == "__main__":
    unittest.main()


class ExtendedFieldStorageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.db = self.root / "social.db"
        self.img = self.root / "card.png"
        self.img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 200)
        self.fake_jpeg = b"\xff\xd8\xff\xe0" + b"jpeg-demo-bytes" * 30 + b"\xff\xd9"

    def runner(self, **kw):
        return lambda p: sample_obs(**kw)

    def import_card(self, photo=None, **kw):
        return friend_card.import_friend_card(
            self.db, image_file=str(self.img), confirmed=True,
            confirmation_text=friend_card.IMPORT_CONFIRM,
            ocr_runner=self.runner(**kw), photo_provider=(lambda: (photo, "image/jpeg")) if photo else None)

    def test_legacy_26col_table_read_no_ddl_and_idempotent_alter(self):
        store.init_db(self.db)
        with sqlite3.connect(self.db) as cm:
            cm.execute("delete from schema_migrations where version >= 9")
        # Simulate a legacy database where contact_friend_cards only has the original columns.
        legacy_cols = [
            ("card_id", "text primary key"), ("dedupe_key", "text not null unique"), ("person_id", "integer"),
            ("nickname", "text not null"), ("display_name", "text not null"), ("wechat_id", "text"),
            ("remark", "text"), ("region", "text"), ("phone", "text"), ("signature", "text"),
            ("tags_json", "text not null default '[]'"), ("common_groups_count", "integer"),
            ("common_groups_text", "text"), ("added_date", "text"), ("moments_section", "integer not null default 0"),
            ("source_info", "text"), ("description", "text"), ("extra_json", "text not null default '{}'"),
            ("evidence_json", "text not null default '{}'"), ("confidence_json", "text not null default '{}'"),
            ("source_image_sha256", "text not null"), ("source_image_name", "text not null"),
            ("source_kind", "text not null default 'wechat_friend_profile_screenshot'"), ("format_version", "integer not null default 1"),
            ("imported_at", "text not null"), ("updated_at", "text not null"),
        ]
        self.assertEqual(len(legacy_cols), 26)
        with sqlite3.connect(self.db) as c:
            c.execute("create table contact_friend_cards(" + ",".join(f"{k} {t}" for k, t in legacy_cols) + ")")
            c.execute("insert into contact_friend_cards(card_id,dedupe_key,nickname,display_name,wechat_id,tags_json,source_image_sha256,source_image_name,imported_at,updated_at) values('fc_legacy1','wx:wx_demo_1024','张三','张三','wx_demo_1024','[]','abc','legacy.png','2026-01-01','2026-01-01')")
        lst = friend_card.list_friend_cards(self.db)
        self.assertEqual(lst["total"], 1)
        self.assertEqual(lst["items"][0]["relationship"], "")
        self.assertEqual(lst["items"][0]["ai_summary"], "")
        self.assertFalse(lst["items"][0]["has_photo"])
        self.assertIsNone(lst["items"][0]["photo_data_url"])
        with sqlite3.connect(self.db) as c:
            cols_after_read = [r[1] for r in c.execute("pragma table_info(contact_friend_cards)")]
            self.assertEqual(len(cols_after_read), 26, "read path must not add columns")
            self.assertEqual(c.execute("select max(version) from schema_migrations").fetchone()[0], 8)

        r1 = self.import_card(nickname="张三")
        self.assertFalse(r1["created"])
        self.assertEqual(r1["card"]["card_id"], "fc_legacy1")
        with sqlite3.connect(self.db) as c:
            cols1 = [r[1] for r in c.execute("pragma table_info(contact_friend_cards)")]
            self.assertEqual(c.execute("select max(version) from schema_migrations").fetchone()[0], 8)
        self.assertEqual(len(cols1), 36)
        self.assertEqual(set(cols1) - {k for k, _ in legacy_cols}, {n for n, _ in friend_card.COLUMN_ADDITIONS})
        self.import_card(nickname="张三")
        with sqlite3.connect(self.db) as c:
            cols2 = [r[1] for r in c.execute("pragma table_info(contact_friend_cards)")]
            self.assertEqual(cols1, cols2, "second import must be idempotent")
    
    def test_photo_blob_roundtrip_and_audit_excludes_base64(self):
        r = self.import_card(photo=self.fake_jpeg, nickname="张三")
        card = r["card"]
        self.assertTrue(card["has_photo"])
        self.assertEqual(card["photo_mime"], "image/jpeg")
        import base64
        self.assertEqual(card["photo_data_url"], "data:image/jpeg;base64," + base64.b64encode(self.fake_jpeg).decode("ascii"))
        g = friend_card.get_friend_card(self.db, card_id=card["card_id"])
        self.assertEqual(g["card"]["photo_sha256"], card["photo_sha256"])
        hist_raw = json.dumps(g["history"], ensure_ascii=False)
        self.assertNotIn("data:image", hist_raw)
        self.assertNotIn("base64", hist_raw)
        self.assertEqual(g["history"][0]["after"].get("has_photo"), True)

        # Re-import with identical screenshot text and a new photo updates photo_sha256 and audits it.
        r2 = self.import_card(photo=b"\xff\xd8\xff\xe1" + b"second-photo" * 20, nickname="张三")
        self.assertTrue(r2["updated"])
        self.assertIn("photo_sha256", r2["changed_fields"])

    def test_update_friend_card_14_fields_confirmation_optimistic_and_preserve(self):
        r = self.import_card(photo=self.fake_jpeg, nickname="张三")
        cid = r["card"]["card_id"]
        ver = r["card"]["source"]["updated_at"]

        with self.assertRaises(ValueError):
            friend_card.update_friend_card(self.db, card_id=cid, patch={"memo": "未确认"})
        with self.assertRaises(ValueError):
            friend_card.update_friend_card(self.db, card_id=cid, patch={"photo_blob": "xx"}, confirmed=True, confirmation_text=friend_card.UPDATE_CONFIRM)

        patch14 = {
            "name": "张三（设备）", "remark": "张三备注", "phone": "13800000000",
            "relationship": "合作伙伴", "tags": ["充电网络", "老朋友"], "memo": "年底回访",
            "permission": "仅聊天", "signature": "签名更新", "source_info": "线下活动",
            "region": "广东 深圳", "ai_summary": "张三主要从事充电设备网络合作，近期关注年底回访与渠道对接。",
        }
        u = friend_card.update_friend_card(
            self.db, card_id=cid, patch=patch14, expected_updated_at=ver,
            summary_source="workbuddy_ai", summary_basis={"message_count": 12, "capture_ids": [3, 1, 3], "note": "本地私聊"},
            confirmed=True, confirmation_text=friend_card.UPDATE_CONFIRM)
        self.assertTrue(u["updated"])
        c = u["card"]
        self.assertEqual(c["name"], "张三（设备）")
        self.assertEqual(c["nickname"], "张三（设备）")
        self.assertEqual(c["display_name"], "张三备注")
        self.assertEqual(c["remark"], "张三备注")
        self.assertEqual(c["phone"], "13800000000")
        self.assertEqual(c["relationship"], "合作伙伴")
        self.assertEqual(c["tags"], ["充电网络", "老朋友"])
        self.assertEqual(c["memo"], "年底回访")
        self.assertEqual(c["permission"], "仅聊天")
        self.assertEqual(c["signature"], "签名更新")
        self.assertEqual(c["source_info"], "线下活动")
        self.assertEqual(c["region"], "广东 深圳")
        self.assertEqual(c["ai_summary"], patch14["ai_summary"])
        self.assertEqual(c["summary"], patch14["ai_summary"])
        self.assertEqual(c["summary_meta"]["source"], "workbuddy_ai")
        self.assertEqual(c["summary_meta"]["basis"]["capture_ids"], [1, 3])

        # Stale optimistic version rejected.
        with self.assertRaises(ValueError):
            friend_card.update_friend_card(self.db, card_id=cid, patch={"memo": "过期写入"},
                                           expected_updated_at=ver, confirmed=True,
                                           confirmation_text=friend_card.UPDATE_CONFIRM)
        self.assertEqual(friend_card.get_friend_card(self.db, card_id=cid)["card"]["memo"], "年底回访")

        # OCR re-import with no phone/tags/memo/relationship/ai_summary must preserve manual & AI fields.
        r2 = friend_card.import_friend_card(
            self.db, image_file=str(self.img), confirmed=True,
            confirmation_text=friend_card.IMPORT_CONFIRM,
            ocr_runner=lambda p: sample_obs(nickname="张三", region="上海", remark_val="添加备注名"))
        c2 = r2["card"]
        self.assertEqual(c2["relationship"], "合作伙伴")
        self.assertEqual(c2["memo"], "年底回访")
        self.assertEqual(c2["ai_summary"], patch14["ai_summary"])
        self.assertEqual(c2["phone"], "13800000000")
        self.assertEqual(c2["tags"], ["充电网络", "老朋友"])
        self.assertEqual(c2["permission"], "仅聊天")
        self.assertEqual(c2["region"], "上海")
        self.assertEqual(c2["remark"], "")
        self.assertTrue(c2["has_photo"], "avatar retained when crop unavailable")
        hist = friend_card.get_friend_card(self.db, card_id=cid)["history"]
        for h in hist:
            self.assertIn(h["action"], ("create", "update"))
            self.assertNotIn("photo_data_url", json.dumps(h, ensure_ascii=False))

    def test_workbuddy_update_op_and_preview_sha(self):
        from unittest.mock import patch
        with patch("wsa.friend_card.parse_friend_profile_image") as m:
            m.side_effect = lambda path, ocr_runner=None: dict(
                friend_card.parse_friend_profile_observations(self.runner()(None)), _image_sha256="b" * 64, _image_name=Path(path).name)
            prev = workbuddy.call(self.db, "preview_friend_card", {"image_file": str(self.img)})
            self.assertEqual(prev["image_sha256"], "b" * 64)
            self.assertNotIn("_avatar_geom", prev)

        r = self.import_card(nickname="张三")
        cid = r["card"]["card_id"]
        with self.assertRaises(ValueError):
            workbuddy.call(self.db, "update_friend_card", {"card_id": cid, "patch": {"memo": "x"}, "confirmed": True, "confirmation_text": "wrong"})
        with self.assertRaises(ValueError):
            workbuddy.call(self.db, "update_friend_card", {"card_id": cid, "patch": {"memo": "x", "confirmed": True, "confirmation_text": friend_card.UPDATE_CONFIRM, "db_path": "/tmp/x"}})
        out = workbuddy.call(self.db, "update_friend_card", {
            "expected_updated_at": r["card"]["source"]["updated_at"],
            "card_id": cid, "patch": {"relationship": "供应商", "ai_summary": "张三为供应商对接人。"},
            "summary_source": "workbuddy_ai", "summary_basis": {"message_count": 0, "note": "仅资料卡"},
            "confirmed": True, "confirmation_text": friend_card.UPDATE_CONFIRM})
        self.assertTrue(out["updated"])
        self.assertEqual(out["card"]["relationship"], "供应商")
        self.assertEqual(out["card"]["ai_summary"], "张三为供应商对接人。")

        from pathlib import Path as _P
        import importlib.util
        bspec = importlib.util.spec_from_file_location("bridge_fc", _P(__file__).resolve().parents[1] / "agent/workbuddy/haina-wechat-social-expert/skills/wsa-runtime/scripts/bridge.py")
        bmod = importlib.util.module_from_spec(bspec)
        bspec.loader.exec_module(bmod)
        self.assertIn("update_friend_card", bmod.WRITE)

    def test_wechat_id_variants_and_people_table_column_sync(self):
        from wsa.contact_directory import read_directory
        from wsa.observations import OCRObservation
        # 1. Space-separated inline WeChat ID (missing colon)
        obs_space = [
            OCRObservation("王五", 0.99, 0.45, 0.82, 0.10, 0.03),
            OCRObservation("微信号 wxid_wangwu01", 0.99, 0.45, 0.78, 0.18, 0.025),
            OCRObservation("朋友资料", 0.99, 0.40, 0.70, 0.08, 0.025),
            OCRObservation("备注", 0.99, 0.40, 0.65, 0.05, 0.025),
            OCRObservation("添加时间", 0.99, 0.40, 0.55, 0.08, 0.025),
            OCRObservation("2026-12-20", 0.99, 0.50, 0.55, 0.10, 0.025),
        ]
        parsed_space = friend_card.parse_friend_profile_observations(obs_space)
        self.assertEqual(parsed_space["wechat_id"], "wxid_wangwu01")

        # 2. Split label & value boxes on the header line
        obs_split = [
            OCRObservation("赵六", 0.99, 0.45, 0.82, 0.10, 0.03),
            OCRObservation("微信号", 0.99, 0.45, 0.78, 0.06, 0.025),
            OCRObservation("zhaoliu_88", 0.99, 0.52, 0.78, 0.12, 0.025),
            OCRObservation("朋友资料", 0.99, 0.40, 0.70, 0.08, 0.025),
            OCRObservation("备注", 0.99, 0.40, 0.65, 0.05, 0.025),
            OCRObservation("添加时间", 0.99, 0.40, 0.55, 0.08, 0.025),
            OCRObservation("2026-12-20", 0.99, 0.50, 0.55, 0.10, 0.025),
        ]
        parsed_split = friend_card.parse_friend_profile_observations(obs_split)
        self.assertEqual(parsed_split["wechat_id"], "zhaoliu_88")

        # 3. Import syncs wechat_id into people.wechat_id and exposes it in contact directory.
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "social.db"
            img = Path(tmp) / "card.png"
            img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 128)
            store.ingest_capture(db, raw_text="王五：你好，明天见", contact_hint="王五", source="manual")
            res = friend_card.import_friend_card(
                db, image_file=str(img), confirmed=True, confirmation_text=friend_card.IMPORT_CONFIRM,
                ocr_runner=lambda _p: obs_space,
            )
            with store.connect(db) as conn:
                cols = {r[1] for r in conn.execute("pragma table_info(people)")}
                self.assertIn("wechat_id", cols)
                row = conn.execute("select wechat_id from people where name='王五'").fetchone()
                self.assertEqual(row[0], "wxid_wangwu01")

            directory = read_directory(db, name="王五")
            self.assertEqual(directory["contact"]["wechat_id"], "wxid_wangwu01")

            # 4. update_friend_card can correct wechat_id and re-syncs people.wechat_id.
            friend_card.update_friend_card(
                db, card_id=res["card_id"], patch={"wechat_id": "wxid_wangwu02"},
                confirmed=True, confirmation_text=friend_card.UPDATE_CONFIRM,
            )
            with store.connect(db) as conn:
                row2 = conn.execute("select wechat_id from people where name='王五'").fetchone()
                self.assertEqual(row2[0], "wxid_wangwu02")
