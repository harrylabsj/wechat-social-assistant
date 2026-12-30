import _env_guard  # noqa: F401
import unittest
from wsa.ocr import _chat_text_rows
from wsa.observations import OCRObservation


class EvidenceTests(unittest.TestCase):
    def test_image_text_and_chat_are_separate(self):
        def row(text, x, y, h):
            return OCRObservation(text, .8, x/1600, 1-(y+h)/1200, .12, h/1200)
        tiny = [row("缩小后的图中正文", 550, 420+i*22, 12) for i in range(6)]
        chat = [row("明天见", 510, 300, 30), row("好", 1410, 500, 30)]
        self.assertEqual(_chat_text_rows(chat[:1]+tiny+chat[1:], .25, 1600, 1200, 100), tuple(chat))
        self.assertEqual(_chat_text_rows(tiny[:1], .25, 1600, 1200, 100), tuple(tiny[:1]))
        self.assertEqual(_chat_text_rows(chat * 3, .25, 1600, 1200, 100), tuple(chat * 3))

    def test_app_card_does_not_remove_neighbor_messages(self):
        def row(text, y, h=.02):
            return OCRObservation(text, .9, .8, y, .07, h)
        chat = [row("晚安", .98), row("收到", .61)]
        card = [row("产品", .85), row("详情", .82, .014), row("说明", .79), row("小程序", .75)]
        self.assertEqual(_chat_text_rows([chat[0], *card, chat[1]], .25, 1600, 1200, 100), tuple(chat))
        self.assertEqual(_chat_text_rows(card[-1:], .25, 1600, 1200, 100), tuple(card[-1:]))

    def test_single_tiny_paper_label_not_message(self):
        w, h = 800, 600
        buf = bytearray([250, 250, 250, 255]) * (w*h)
        for y in range(250, 350):
            for x in range(250, 450):
                i = 4*(y*w+x)
                buf[i:i+3] = bytes([255] * 3)
        logo = OCRObservation("报价单", .8, .35, .49, .08, .02)
        actual = OCRObservation("报价单", .8, .35, .8, .08, .02)
        self.assertEqual(_chat_text_rows([logo, actual], .25, w, h, 60, rgba=buf), (actual,))

    def test_private_list_not_sender_labels(self):
        from wsa.direct import body_looks_like_group
        rows = [OCRObservation(text, 1, .31, y, .12, height) for text, y, height in [
            ("好的", .85, .016), ("服务介绍", .75, .018), ("1：说明", .73, .021),
            ("我现在给您打", .32, .016), ("核对信息", .26, .017)]]
        self.assertFalse(body_looks_like_group("张三", rows, pane_left=.25))
        rows = [OCRObservation(text, 1, x, y, .08, h) for text, x, y, h in [
            ("王五", .3, .85, .015), ("早", .31, .815, .019),
            ("李四", .3, .68, .015), ("好的", .31, .645, .020)]]
        self.assertTrue(body_looks_like_group("同学", rows, pane_left=.25))
