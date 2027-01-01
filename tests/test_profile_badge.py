import _env_guard  # noqa: F401
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_friend_card import sample_obs
from wsa import friend_card as fc, profile_badge as badge, store


def scene(color, shape=True):
    rows=[]
    for y in range(80):
        planes=[bytearray([250]*150) for _ in range(3)]
        if 12<=y<36:
            size=(10 if y<25 else 4 if y<30 else 22) if shape else 22
            for channel,v in zip(planes,color):
                for i in range(98-size//2,98+size//2):
                    channel[i]=v
        rows.append(planes)
    return 150,80,rows


class BadgeTests(unittest.TestCase):
    box=(.1,.5,.6,.4)

    def test_two_colors_and_unrelated_symbols(self):
        for rgb,label in [((250,113,115),"red"),((10,170,255),"blue")]:
            self.assertEqual(badge.locate(scene(rgb),self.box),(label,87))
            self.assertIsNone(badge.locate(scene(rgb,False),self.box))
            self.assertIsNone(badge.locate(scene(rgb),(.1,.5,.15,.4)))
        self.assertIsNone(badge.locate(scene((70,70,70)),self.box))

    def test_second_read_preserves_real_punctuation(self):
        with patch.object(fc,"_image_size",return_value=(150,80)), patch.object(
                badge.bubble_pixels,"_bmp_planes",return_value=scene((10,170,255))):
            for raw,text,expected in [("Test.","Test","Test"),("Test.","Test.","Test."),
                                      ("Test!！","Test!","Test!"),("Test!","Other","Test!"),
                                      ("昵称2","昵称","昵称"),("昵称2","昵称2","昵称2"),
                                      ("昵称22","昵称2","昵称2"),("名字上","名字","名字"),("名字上","名字上","名字上")]:
                with patch.object(badge,"_read_line",return_value=text):
                    self.assertEqual(badge.read(Path("sample.png"),self.box,raw)["clean"],expected)

    def test_only_one_ink_run_for_short_name(self):
        image=scene((251,115,115))
        for channel in image[2][20]:
            channel[20:35]=bytes(15)
        self.assertTrue(badge._single_letter(image,self.box,87,"A！"))
        for channel in image[2][20]:
            channel[42]=0
        self.assertFalse(badge._single_letter(image,self.box,87,"A！"))

    def test_reimport_corrects_once_and_links_without_replacing_manual_name(self):
        root=Path(self.enterContext(TemporaryDirectory())).resolve()
        db=root/"social.db"
        image=root/"test.png"
        image.write_bytes(b"demo"*80)
        store.ingest_capture(db,raw_text="陈明 DANIEL：收到",contact_hint="陈明 DANIEL",source="manual")
        def scan():
            return fc.import_friend_card(db,image_file=str(image),confirmed=True,
                confirmation_text=fc.IMPORT_CONFIRM,automatic=True,still_allowed=lambda:True,
                ocr_runner=lambda _:sample_obs(nickname="陈明DANIEL！"))
        before=scan()["card"]
        self.assertIsNone(before["person_id"])
        evidence=dict(raw="陈明DANIEL！",clean="陈明DANIEL",color="red")
        with patch.object(badge,"read",return_value=evidence):
            after=scan()["card"]
            self.assertEqual(after["nickname"],"陈明DANIEL")
            self.assertIsNotNone(after["person_id"])
            self.assertEqual(after["card_id"],before["card_id"])
            self.assertFalse(scan()["updated"])
            fc.update_friend_card(db,card_id=after["card_id"],patch={"nickname":"陈明DANIEL！"},
                                  confirmed=True,confirmation_text=fc.UPDATE_CONFIRM)
            self.assertFalse(scan()["updated"])

    def test_ambiguous_spacing_blocks_link(self):
        root=Path(self.enterContext(TemporaryDirectory())).resolve()
        db=root/"social.db"
        for name in ("陈明DANIEL","陈明 DANIEL"):
            store.ingest_capture(db,raw_text=name+"：收到",contact_hint=name,source="manual")
        with store.connect(db) as c:
            with self.assertRaises(fc.CardConflict):
                fc._automatic_owner(c,dict(nickname="陈明ＤＡＮＩＥＬ",wechat_id="sample_972"))
