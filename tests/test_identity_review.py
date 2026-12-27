import _env_guard  # noqa: F401

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from test_friend_card import sample_obs
from wsa import crm, friend_card, group_friends, identity, identity_review, store, workbuddy
from wsa.contact_directory import read_directory


class IdentityReviewTests(unittest.TestCase):
    def setUp(self):
        self.db=Path(self.enterContext(TemporaryDirectory())).resolve()/"social.db"
        for name in ("张三","李四"):
            self.add(name)
        self.args=dict(action="link",member_name="张三",primary_name="李四")

    def add(self,name):
        store.ingest_capture(self.db,raw_text=name+"：约下周确认方案",contact_hint=name,source="manual")

    def assign(self,name,wx):
        with store.connect(self.db) as conn:
            conn.execute("update people set wechat_id=? where name=?",(wx,name))

    def view(self,**args):
        return workbuddy.call(self.db,"secretary",dict(view="identity",**args))

    def preview(self,**args):
        return workbuddy.call(self.db,"preview_contact_link",self.args|args)

    def apply(self,preview,**args):
        return workbuddy.call(self.db,"link_contacts",self.args|args|dict(
            preview_ref=preview["preview_ref"],confirmed=True,confirmation_text=identity.LINK_CONFIRM))

    def card(self,name,wx,automatic=False):
        img=self.db.with_suffix(".png")
        img.write_bytes(b"test"*80)
        return friend_card.import_friend_card(self.db,image_file=str(img),confirmed=True,
            confirmation_text=friend_card.IMPORT_CONFIRM,automatic=automatic,still_allowed=lambda:True,
            ocr_runner=lambda _:sample_obs(nickname=name,wx=wx))

    def test_verified_aliases_preview_then_restore_without_copying_data(self):
        for n in ("张三","李四"):
            self.assign(n,"demo_alpha")
        stats=self.view()
        self.assertEqual(stats["counts"]["review"],1)
        self.assertNotIn("张三",str(stats))
        self.assertNotIn("demo_alpha",str(self.view(state="review")))
        p=self.preview()
        self.assertEqual(p["identity"],"same_account")
        self.assertEqual(p["written"],0)
        self.assertEqual(self.view()["counts"]["contacts"],2)
        self.assertTrue(self.apply(p)["changed"])
        self.assertEqual(self.view()["counts"]["contacts"],1)
        self.assertEqual(self.view(state="linked")["items"],[dict(name="李四",other="张三")])
        undo=self.preview(action="unlink")
        self.assertTrue(self.apply(undo,action="unlink")["changed"])
        self.assertEqual(self.view()["counts"]["contacts"],2)
        with self.assertRaises(ValueError):
            self.apply(p)
        with store.connect(self.db) as conn:
            self.assertEqual(conn.execute("select count(*) from captures").fetchone()[0],2)

    def test_preview_bound_to_session_direction_and_evidence(self):
        p=self.preview()
        self.assertEqual(p["identity"],"unverified")
        with self.assertRaises(ValueError):
            self.apply(p,member_name="李四",primary_name="张三")
        token=workbuddy.SESSION_SCOPE.set("another")
        try:
            with self.assertRaises(ValueError):
                self.apply(p)
        finally:
            workbuddy.SESSION_SCOPE.reset(token)
        self.assign("张三","abc_demo")
        with self.assertRaises(ValueError):
            self.apply(p)
        self.assertEqual(identity.list_contact_links(self.db)["total"],0)

    def test_card_rename_history_is_suggestion_only(self):
        self.card("张三","wx_demo456")
        self.card("李四","wx_demo456")
        result=self.view(state="review")
        self.assertEqual(result["total"],1)
        self.assertIn("曾用",result["items"][0]["reason"])
        self.assertNotIn("wx_demo456",str(result))
        self.assertEqual(identity.list_contact_links(self.db)["total"],0)
        self.assertEqual(self.view()["counts"]["contacts"],2)

    def test_conflict_even_when_people_field_was_cleared(self):
        self.card("张三","wx_demo456")
        self.assign("张三",None)
        self.assign("李四","wx_demo789")
        with self.assertRaisesRegex(ValueError,"微信号冲突"):
            self.preview()
        with self.assertRaisesRegex(ValueError,"微信号冲突"):
            identity.link_contacts(self.db,self.args|dict(confirmed=True,confirmation_text=identity.LINK_CONFIRM))

    def test_history_name_and_confirmed_alias_protection(self):
        self.card("王五","wx_demo456",True)
        self.card("张三","wx_demo456")
        with self.assertRaises(friend_card.CardConflict):
            self.card("王五","wx_demo789",True)

    def test_three_accounts_do_not_offer_a_pair(self):
        self.add("王五")
        for n in ("张三","李四","王五"):
            self.assign(n,"wx_demo789")
        self.assertEqual(self.view()["counts"]["review"],0)
        self.assertEqual(self.view(state="conflict")["total"],3)
        with self.assertRaises(friend_card.CardConflict):
            self.card("张三","wx_demo789",True)

    def test_hidden_contacts_do_not_leak_via_history_or_preview(self):
        self.card("张三","wx_demo456")
        self.card("李四","wx_demo456")
        workbuddy.call(self.db,"set_contact_visibility",dict(name="张三",visible=False,
                        confirmed=True,confirmation_text=crm.VISIBILITY_CONFIRM))
        for state in ("review","linked","conflict"):
            self.assertNotIn("张三",str(self.view(state=state)))
        with self.assertRaises(ValueError):
            self.preview()

    def test_normalized_name_collision_is_not_an_alias(self):
        candidates, warnings=identity_review.review([dict(name="Test"),dict(name="Ｔｅｓｔ")],[],{})
        self.assertFalse(candidates)
        self.assertEqual(len(warnings),2)

    def test_automatic_card_without_account_match_never_claims_group_sender(self):
        self.card("王五","wx_demo123",True)
        self.assertNotIn("王五",group_friends.load_known_friends(self.db))
        self.assign("张三","wx_demo123")
        self.assertEqual(group_friends.load_known_friends(self.db)["王五"],"张三")
        self.assertEqual(self.view()["counts"]["attached"],1)

    def test_same_account_multiple_cards_ambiguous(self):
        self.assign("张三","wx_demo123")
        self.card("张三","wx_demo123")
        self.card("李四","wx_demo789")
        with store.connect(self.db) as conn:
            conn.execute("update contact_friend_cards set wechat_id='wx_demo123'")
        self.assertTrue(self.view()["counts"]["conflict"])
        self.assertFalse(any(c.get("friend_card") for c in read_directory(self.db)["crm"]["contacts"]))

    def test_group_only_not_mergeable(self):
        group_friends.ingest_group_friend_messages(self.db,[group_friends.GroupFriendMessage(
            "王五","王五","收到通知","项目群")])
        with self.assertRaisesRegex(ValueError,"私聊证据"):
            self.preview(member_name="王五")

    def test_independent_card_binding_needs_review_and_is_reversible(self):
        self.card("王五","wx_demo456",True)
        item, = self.view(state="independent")["items"]
        args=dict(action="bind_card",primary_name="张三",card_id=item["card_id"])
        confirmation=dict(confirmed=True,confirmation_text=identity.LINK_CONFIRM)
        with self.assertRaises(ValueError):
            workbuddy.call(self.db,"link_contacts",args|confirmation)
        def change(request):
            p=workbuddy.call(self.db,"preview_contact_link",request)
            self.assertEqual(p["written"],0)
            self.assertNotIn("wx_demo456",str(p))
            return workbuddy.call(self.db,"link_contacts",request|confirmation|dict(preview_ref=p["preview_ref"]))
        self.assertTrue(change(args)["changed"])
        self.assertEqual(self.view()["counts"]["attached"],1)
        self.assertEqual(group_friends.load_known_friends(self.db)["王五"],"张三")
        with self.assertRaises(ValueError):
            change(args|dict(primary_name="李四"))
        self.assertTrue(change(args|dict(action="unbind_card"))["changed"])
        self.assertEqual(self.view()["counts"]["attached"],0)
        self.add("王五")
        with self.assertRaises(friend_card.CardConflict):
            self.card("王五","wx_demo456",True)
        with store.connect(self.db) as c:
            self.assertIsNone(c.execute("select wechat_id from people where name='张三'").fetchone()[0])
            self.assertEqual(c.execute("select count(*) from captures").fetchone()[0],3)

    def test_card_cannot_be_bound_to_another_account(self):
        self.card("王五","wx_demo456",True)
        self.assign("张三","wx_demo789")
        card,=self.view(state="independent")["items"]
        with self.assertRaisesRegex(ValueError,"微信号"):
            workbuddy.call(self.db,"preview_contact_link",dict(action="bind_card",
                primary_name="张三",card_id=card["card_id"]))

    def test_renamed_bound_card_does_not_override_new_account(self):
        self.card("张三","wx_demo456")
        self.assign("张三","wx_demo789")
        with self.assertRaises(friend_card.CardConflict):
            self.card("张三","wx_demo456",True)
