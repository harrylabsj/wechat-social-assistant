import _env_guard  # noqa: F401

from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from wsa import direct, timeline, workbuddy, ocr
from wsa.layout import split_window
from wsa.observations import OCRObservation
from wsa.store import EmptyCaptureError, ingest_capture


def box(text, x, y, width=.09, confidence=.99):
    return OCRObservation(text, confidence, x, y, width, .018)


def screen(title="张三"):
    return [box("搜索",.05,.96), box(title,.25,.96),box("侧栏测试",.1,.6),
            box("昨天 21:15",.58,.81),box("第一行",.3,.76),box("第二行",.3,.74),
            box("收到（12）",.85,.64),box("输入区",.3,.04)]


class DirectTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "social.db"
        self.now = datetime.fromisoformat("2026-12-22T12:00:00+08:00")

    def add(self, rows, **kw):
        return ingest_capture(self.db, raw_text="\n".join(r.text for r in rows),
                              observations=rows, source="workbuddy-watch", distinct=True, **kw)

    def test_dianping_share_keeps_only_the_shop_and_surrounding_chat(self):
        def bubble(text, slot, side="outgoing"):
            return timeline.Bubble(text,side,"",("2026-12-27","dated"),(slot,))
        before=bubble("好，那就下周二上午10点，老地方星巴克。",0)
        after=bubble("好的",7,"incoming")
        card=[bubble("丫 大众点评美食电影运动旅游门票\n星巴克｜咖啡",1),
              bubble("星巴克（北京主\n语国际中心店）",2),bubble("廊节日礼赠",3,"unknown"),
              bubble("收录12年",4,"unknown"),bubble("&大众点评・热门榜\n紫竹桥咖啡销量榜第3名",5),
              bubble("♪小程序",6,"unknown")]
        result=timeline._shop_cards([before,*card,after])
        self.assertEqual(result,[before,bubble("星巴克（北京主语国际中心店）",2),after])
        for rows in (card[:-1], [before,bubble("我在大众点评看到了",1),after],
                     [*card[:-1],bubble("我明天把合同给你",9),card[-1]],
                     [card[0],after,*card[1:]]):
            self.assertEqual(timeline._shop_cards(rows),rows)

    def test_rating_and_drawer_do_not_leave_unknown_card_fragments(self):
        from types import SimpleNamespace
        share=[timeline.Bubble(text,side,"",None,(i,)) for i,(side,text) in enumerate([
            ("outgoing","丫 大众点评美食电影运动旅游门票\n示例茶馆｜茶饮"),
            ("outgoing","示例茶馆（南\n门店）\n★★★因★4.0\n收录12年"),
            ("unknown","液节日礼赠"),("outgoing","8大众点评・热门徬\n销量榜第3名"),
            ("unknown","J小程序")])]
        self.assertEqual([b.body for b in timeline._shop_cards(share)],["示例茶馆（南门店）"])
        layout=SimpleNamespace(body=[box("查找聊天内容",.84,.81),box("消息免打扰",.84,.76),
            box("置顶聊天",.84,.72),box("（大众点",.79,.52,.05),box("好旳",.25,.17,.03)])
        batch=[timeline.Bubble("（大众点","unknown","",None,(3,)),
               timeline.Bubble("好旳","incoming","",None,(4,))]
        self.assertEqual(timeline._visible_bubbles(layout,batch),batch[1:])
        layout.body[0]=box("普通消息",.84,.81)
        self.assertEqual(timeline._visible_bubbles(layout,batch),batch)

    def test_dianping_single_bubble_and_split_branch(self):
        def incoming(text):
            return timeline.Bubble(text,"incoming","",None,(1,))
        card=["大众点评","示例茶馆 | 茶馆","示例茶馆（南","门店）","小程序"]
        for rows in ([incoming(s) for s in card],[incoming("\n".join(card))]):
            self.assertEqual(timeline._shop_cards(rows),[incoming("示例茶馆（南门店）")])

    def test_clock_replies_stay_in_bubbles_and_do_not_change_anchor(self):
        from wsa.contact_directory import _message_text
        from types import SimpleNamespace
        for token in ("15:30", "12月31日"):
            rows = [box("昨天 21:15", .58, .85), box("明天几点？", .85, .76),
                    box(token, .30, .65), box("好的", .85, .54)]
            layout = SimpleNamespace(body=rows, history=False)
            for geom in (None, (.30, .94, .625)):
                batch = timeline.bubbles(layout, self.now, geom=geom)
                self.assertEqual([b.body for b in batch], ["明天几点？", token, "好的"])
                self.assertEqual(batch[-1].anchor_raw, "昨天 21:15")
                self.assertEqual(_message_text(batch[1].body, "张三"), token)

    def test_header_gate(self):
        for name in ["班级（１２）", "同事( 13 )", "开发群", "公众号", "文件传输助手",
                     "设置", "切换账号", "搜索结果", "朋友 (5", "服务通知"]:
            with self.subTest(name=name):
                self.assertIsNone(direct.header(screen(name)))
        for extra in [[box("（",.33,.96),box("12",.35,.96),box("）",.39,.96)],
                      [box("( ８ )",.4,.95)], [box("群聊",.8,.97)]]:
            self.assertIsNone(direct.header(screen()+extra))
        self.assertEqual(direct.header(screen()).text,"张三")
        self.assertIsNone(direct.header(screen()[1:]))
        self.assertIsNone(direct.header([screen()[0], box("张三",.25,.96,confidence=.3)]))

    def test_group_rejected_before_body_ocr(self):
        with patch.object(ocr,"ensure_ocr_helper",return_value="ocr"), patch.object(ocr,"_run") as run, \
                patch.object(ocr,"_parse_ocr_output",return_value=screen("同事（18）")[:2]):
            run.return_value.returncode = 0
            self.assertIsNone(ocr.direct_ocr("mock.png",retain=True))
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0][-1],"header")
        with self.assertRaises(EmptyCaptureError):
            self.add(screen("同事（18）"))
        with self.assertRaises(EmptyCaptureError):
            ingest_capture(self.db,raw_text="进入微信\n切换账号",source="watch")

    def test_regions(self):
        with patch.object(ocr,"ensure_ocr_helper",return_value="ocr"), patch.object(ocr,"_run") as run, \
                patch.object(ocr,"_parse_ocr_output",side_effect=[screen()[:2],screen()]):
            run.return_value.returncode = 0
            text = ocr.direct_ocr("mock.png",retain=True)
            self.assertNotIn("侧栏测试",text)
            self.assertNotIn("输入区",text)
            self.assertIn("收到（12）",text)
            self.assertEqual(run.call_args.args[0][-1],"retain")

    def test_boundary_direction_anchor(self):
        rows = timeline.bubbles(split_window(screen()),self.now)
        self.assertEqual([m.body for m in rows], ["第一行\n第二行","收到（12）"])
        self.assertEqual([m.direction for m in rows],["incoming","outgoing"])
        self.assertEqual(rows[0].anchor, ("2026-12-21T21:15:00+08:00","relative"))

    def test_calendar(self):
        for raw, expected in [("昨天 晚上9：03","2026-12-21T21:03"),("星期一 08:00","2026-12-21T08:00"),
                              ("2024年2月29日 18:20","2024-02-29T18:20"),("12月31日 23:59","2025-12-31T23:59"),
                              ("上午12:01","2026-12-22T00:01"),("11:25","2026-12-22T11:25")]:
            self.assertEqual(timeline.separator(raw,self.now)[0][:16],expected)
        for raw in ("13:00", "2026年2月30日 09:10", "10:60", "明天 07:00", "方案11:00"):
            self.assertIsNone(timeline.separator(raw,self.now))

    def test_overlap_and_identity(self):
        batch = timeline.bubbles(split_window(screen()),self.now)
        stream = timeline.Stream()
        self.assertFalse(stream.add(1,self.now,batch))
        self.assertFalse(stream.add(2,self.now,batch))
        self.assertEqual(len(stream.add(1,self.now,batch+[batch[1]])), 2)
        self.assertFalse(stream.add(1,self.now+timedelta(days=1),batch))
        self.assertFalse(timeline.overlap([batch[0]], [batch[0]]))
        self.assertFalse(timeline.overlap([batch[0]]*2, [batch[0]]*3))
        other = timeline.bubbles(split_window(screen()),self.now)
        other[0].body = "第一行\n第二行 123"
        self.assertFalse(timeline.overlap(batch, other))

    def test_next_day_requires_strong_overlap(self):
        msgs = [timeline.Bubble(f"这是第{i}条不同的正文", "incoming", "", None, (i,)) for i in range(6)]
        stream = timeline.Stream()
        stream.add("A", self.now, msgs)
        self.assertEqual(len(stream.add("A", self.now + timedelta(days=1), msgs[1:])), 5)
        self.assertFalse(stream.add("A", self.now + timedelta(days=4), msgs[1:]))

    def test_search_index_reuses_unchanged_frames_and_invalidates_ocr(self):
        from wsa import store, frame_index
        def add(name):
            self.add(screen(name))
            with store.connect(self.db) as c:
                c.execute("insert into capture_bubble_layouts(capture_id,boxes) values((select max(id) from captures),'[]')")
        def search():
            return workbuddy.call(self.db,"search_messages",{"query":"第一行"})
        add("张三")
        before=search()
        self.assertTrue(before["items"])
        self.assertEqual(frame_index.refresh(self.db)["changed"],1)
        with patch.object(timeline,"bubbles",side_effect=AssertionError):
            self.assertEqual(search(),before)
            self.assertEqual(frame_index.refresh(self.db)["changed"],0)
        add("李四")
        self.assertEqual(frame_index.refresh(self.db)["changed"],1)
        self.assertEqual(search()["total"],2)
        with store.connect(self.db) as c:
            c.execute("update ocr_observations set text='新内容' where text='第一行'")
        self.assertEqual(search()["total"],0)
        from wsa import messages
        with store.connect(self.db) as c:
            for (cid,) in c.execute("select capture_id from library_dirty").fetchall():
                messages.refresh(c,cid)
        self.assertEqual(frame_index.refresh(self.db)["changed"],2)
        self.assertEqual(search()["total"],0)
        with store.connect(self.db) as c:
            c.execute("delete from captures")
            self.assertEqual(c.execute("select count(*) from frame_terms").fetchone()[0],0)

    def test_workbuddy_read_only_isolation(self):
        import sqlite3
        from contextlib import closing
        self.add(screen())
        ingest_capture(self.db,raw_text="我会提交方案",contact_hint="项目群（2）",source="manual")
        # Simulate a pre-upgrade capture misattributed to the same person.
        old = screen("同事(8)")
        old[4] = box("不应展示",.3,.76)
        ingest_capture(self.db,raw_text="不应展示",contact_hint="张三",observations=old,source="legacy")
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute("update captures set source='workbuddy-watch' where source='legacy'")
        before=self.db.read_bytes()
        call=lambda op,**kw: workbuddy.call(self.db,op,kw)
        self.assertEqual(call("recent_captures")["total"],1)
        res=call("recent_messages")
        self.assertEqual(res["total"],2)
        self.assertIsNone(res["items"][0]["message_at"])
        self.assertNotIn("items",call("recent_messages",summary_only=True))
        for op in ("search_messages","search_transcripts","search_contacts"):
            for q in ("不应展示","侧栏测试","项目群（2）"):
                self.assertEqual(call(op,query=q)["total"],0)
        self.assertEqual(call("search_messages",query="第一行")["total"],1)
        self.assertNotIn("不应展示",str(call("get_memory_card",name="张三")))
        self.assertEqual(call("list_commitments")["items"],[])
        self.assertEqual(call("get_daily_brief")["counts"]["review"],0)
        for op,args in [("get_memory_card",{"name":"项目群（2）"}),("recent_messages",{"page":True}),
                        ("add_transcript",dict(name="新群（4）",content="不能录入",confirmed=True,
                                               confirmation_text="save provided transcript"))]:
            with self.assertRaises(ValueError):
                call(op,**args)
        self.assertEqual(before,self.db.read_bytes())

    def test_multi_region_title_and_overlay(self):
        from dataclasses import replace
        def detect(text, x, src, confidence=1, y=.96):
            return replace(box(text,x,y,.02,confidence),source="vision-"+src+"-layout")
        search = detect("搜索",.12,"search",.3)
        title = detect("张三",.25,"wide",.5)
        focus = detect("张三",.252,"focus",.5)
        tooltip = [detect("（123",.46,"strip",.3),detect("Preview",.46,"focus",1,.978),
                   detect("Preview",.461,"wide",1,.978)]
        for rows in ([title,focus], [search,title,focus,*tooltip]):
            chosen, reason = direct.resolve_header(rows)
            self.assertEqual(reason,"consensus")
            self.assertEqual(chosen.text,"张三")
            self.assertEqual(direct.header([search,chosen]), chosen)
        self.assertIsNone(direct.header([title]))
        self.assertIsNone(direct.header([search,focus]))
        self.assertIsNone(direct.header([search,title,focus,tooltip[0]]))
        self.assertIsNone(direct.header([search,title,focus,detect("李四",.251,"strip")]))
        self.assertIsNone(direct.header([search,title,focus,detect("(16)",.65,"strip",.3)]))
        self.assertIsNone(direct.header([search,title,focus,detect("（",.29,"strip",.3),
                                          detect("１６",.31,"strip",.3),detect("）",.36,"strip",.3)]))

    def test_no_search_requires_layout_and_persists(self):
        from dataclasses import replace
        hdr = [replace(screen()[1],source="vision-"+k) for k in ("wide","focus")]
        self.assertEqual(direct.resolve_header(hdr)[1],"missing_search")
        title = direct.header([replace(r,source=r.source+"-layout") for r in hdr])
        self.assertIsNotNone(title)
        self.add([title,*screen()[3:-1]])
        self.assertEqual(workbuddy.call(self.db,"recent_messages",{})["total"],2)
        self.assertEqual(workbuddy.call(self.db,"search_messages",{"query":"第一行"})["total"],1)
