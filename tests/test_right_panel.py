import _env_guard  # noqa: F401

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from wsa import direct, layout, ocr, timeline, store, workbuddy
from wsa.observations import OCRObservation


def title(text, label="wide", x=.251, confidence=.5):
    return OCRObservation(text, confidence, x, .961, .07, .019, "right-"+label+"@0.245")


class RightPanelTests(TestCase):
    def test_sidebar_cannot_veto_or_supply_a_title(self):
        top=[title("张 三"),title("张三","focus",confidence=.3)]
        for junk in ("④", "）", "搜索", "侧栏群 (36)"):
            sidebar=replace(title(junk),bbox_x=.221,source="vision")
            self.assertEqual(direct.resolve_header(top+[sidebar])[1],"consensus")
            self.assertIsNone(direct.header([sidebar]))
        self.assertIsNone(direct.header([title("张三",x=.21),title("张三","focus")]))
        self.assertIsNone(direct.header([title("张三","focus"),title("张三","zoom")]))

    def test_veto_complete_split_truncated_and_system(self):
        for name in ("项目组 (32)","项目组（ １８ ）","项目群","文件传输助手","服务通知","搜索结果","微信"):
            self.assertIsNone(direct.header([title(name),title(name,"focus")]))
        for suffix in (["（","１２","）"],["("],["(30)"]):
            rows=[title("项目组"),title("项目组","zoom")]
            rows += [title(t,x=.325+i*.012) for i,t in enumerate(suffix)]
            self.assertIsNone(direct.header(rows))
        self.assertIsNone(direct.header([title("张三"),title("张三","focus"),title("李四","title",confidence=1)]))

    def test_short_title_consensus_and_body_not_title(self):
        top=[title("张三",confidence=.3),title("张三","focus",confidence=.3),title("张四","zoom",confidence=.3)]
        body=[OCRObservation("会议（12）",1,.3,.72,.2,.02),OCRObservation("明天联系",1,.80,.6,.14,.02)]
        with patch.object(ocr,"ensure_ocr_helper",return_value="vision"),patch.object(ocr,"_run") as run, \
                patch.object(ocr,"_parse_ocr_output",side_effect=[top,body]):
            run.return_value.returncode=0
            text=ocr.direct_ocr("memory")
            self.assertEqual(run.call_args.args[0][3],"0.245")
        win=layout.split_window(text.observations)
        self.assertEqual(win.title,"张三")
        self.assertEqual(len(win.body),2)
        self.assertFalse(win.sidebar)
        with TemporaryDirectory() as tmp:
            db=Path(tmp)/"data/social.db"
            store.ingest_capture(db,raw_text=str(text),source="workbuddy-watch",observations=text.observations,
                                 captured_at="2026-12-22T12:00:00+08:00",interaction_at=None)
            self.assertTrue(timeline.repeated_capture(db,text,"2026-12-22T12:00:05+08:00"))
            self.assertFalse(timeline.repeated_capture(db,text,"2026-12-22T12:15:05+08:00"))
            self.assertEqual(workbuddy.call(db,"search_messages",dict(query="明天联系"))["total"],1)

    def test_new_message_or_repeated_acknowledgement_not_dropped(self):
        make=lambda s:timeline.Bubble(s,"incoming","",None,(0,))
        old=[make("明天见"),make("时间已确定"),make("收到")]
        self.assertTrue(timeline.repeated_view(old,old[:2]))
        self.assertFalse(timeline.repeated_view(old,old+[make("收到")]))
        self.assertFalse(timeline.repeated_view(old,old[-1:]))
        self.assertFalse(timeline.repeated_view(old,[old[0],make("改时间了")]))
