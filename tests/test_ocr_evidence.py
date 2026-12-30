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
