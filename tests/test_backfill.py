import _env_guard  # noqa: F401

from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from wsa import crm, crm_review, friend_card, group_friends, speech_time, store, workbuddy
from test_friend_card import sample_obs


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.db=Path(self.enterContext(TemporaryDirectory())).resolve()/"social.db"
        store.init_db(self.db,upgrade=True)

    def add(self,text,name="张三",day="2025-12-20",me=False):
        store.ingest_capture(self.db,raw_text=("我" if me else name)+"："+text,contact_hint=name,
                             source="manual",message_at=day,interaction_at=None,distinct=True)

    def ask(self,view="archive",**kw):
        return workbuddy.call(self.db,"secretary",dict(view=view,**kw))

    def card(self,name="张三"):
        return workbuddy.call(self.db,"get_contact_profile",dict(name=name,portrait=True))

    def apply(self,items):
        p=workbuddy.call(self.db,"preview_crm_changes",dict(items=items))
        return workbuddy.call(self.db,"apply_crm_changes",dict(confirmed=True,confirmation_text=crm_review.APPLY_CONFIRM,
                           preview_ref=p["preview_ref"],selected=[x["item_id"] for x in p["items"]],request_id="archive-test"))

    def test_full_history_and_read_only_summary(self):
        self.add("本人资料，公司：星河科技，职位：技术总监，行业：软件，地区：上海")
        for i in range(14):
            self.add(f"关于经营报表的第{i}次沟通")
        before=self.db.read_bytes()
        summary=self.ask("archive_summary")
        self.assertEqual(summary["incoming"],15)
        self.assertNotIn("张三",str(summary))
        self.assertEqual(summary["with_topics"],1)
        row,=self.ask(field="role")["items"]
        values={x["field"]:x["value"] for x in row["candidates"]}
        self.assertEqual(values["role"],"技术总监")
        self.assertEqual(values["company"],"星河科技")
        self.assertEqual(self.db.read_bytes(),before)
        self.assertFalse(self.card()["fields"]["role"])
        self.apply([dict(name="张三",candidate_ref=c["candidate_ref"]) for c in row["candidates"] if c["field"] in ("role","company")])
        self.assertEqual(self.card()["fields"]["role"],"技术总监")
        self.assertEqual(self.card()["fields"]["company"],"星河科技")
        self.assertEqual(self.ask(field="company")["total"],0)

    def test_historical_import_does_not_replace_newer_evidence(self):
        self.add("我在新城集团工作",day="2025-12-21")
        self.add("我在星河科技工作",day="2024-10-01")
        c=next(c for c in self.card()["profile_candidates"] if c["field"]=="company")
        self.assertTrue(c["conflict"])
        self.assertEqual(c["value"],"新城集团")
        self.assertEqual(c["history"][0]["value"],"星河科技")
        with self.assertRaises(ValueError):
            self.apply([dict(name="张三",candidate_ref=c["candidate_ref"])]*2)

    def test_independent_cards_and_hidden(self):
        self.add("你好")
        file=self.db.with_suffix(".png")
        file.write_bytes(b"fake"*50)
        for nick,wx in (("张三","wx_alpha12"),("李四","wx_bravo12")):
            friend_card.import_friend_card(self.db,image_file=str(file),confirmed=True,
                confirmation_text=friend_card.IMPORT_CONFIRM,ocr_runner=lambda _:sample_obs(nickname=nick,wx=wx))
        summary=self.ask("archive_summary")
        self.assertEqual((summary["linked"],summary["independent"]),(1,1))
        self.assertEqual(self.ask(state="independent")["items"][0]["name"],"李四")
        self.assertNotIn("wx_bravo12",str(self.ask()))
        workbuddy.call(self.db,"set_contact_visibility",dict(name="张三",visible=False,
                       confirmed=True,confirmation_text=crm.VISIBILITY_CONFIRM))
        self.assertNotIn("张三",str(self.ask()))
        self.assertEqual(self.ask("archive_summary")["cards"],1)

    def test_unique_id_alias_ambiguity(self):
        card=dict(card_id="card",nickname="曾用名",wechat_id="demo_id")
        a=dict(name="张三",wechat_id="demo_id")
        b=dict(name="李四",wechat_id="demo_id")
        self.assertEqual(friend_card.match_friend_cards_to_contacts([card],[a]),{"card":"张三"})
        self.assertFalse(friend_card.match_friend_cards_to_contacts([card],[a,b]))
        self.assertFalse(friend_card.match_friend_cards_to_contacts([card],[dict(name="曾用名",wechat_id="other")]))

    def test_group_and_third_party_are_not_career(self):
        self.add("我是星河集团的产品总监",me=True)
        self.add("我以前在旧城集团工作")
        self.add("这家医院需要经营报表")
        self.add("朋友说他是星河科技的技术主管")
        group_friends.ingest_group_friend_messages(self.db,[group_friends.GroupFriendMessage(
            "张三","张三","我常驻深圳","群甲")])
        self.assertFalse(self.card()["profile_candidates"])
        self.assertTrue(self.ask("archive_summary")["with_topics"])

    def test_overlap_no_cross_identity_or_midnight(self):
        at=datetime.fromisoformat("2026-02-05T10:00:00+08:00")
        def rows(cid,basis):
            return [dict(capture_id=cid,evidence_id=f"m_{cid}_{i}",summary=text,direction="incoming",
                         capture_date="2026-02-05",time_basis=basis,
                         time_anchor="2026-02-04T10:20:00+08:00" if basis=="relative" else None)
                    for i,text in enumerate(("昨天的演示很精彩","下午再一起沟通"))]
        for owner,delta,expected in [(1,5,True),(2,5,False),(1,180,False),(1,86400,False)]:
            a,b=rows(1,"unknown"),rows(2,"relative")
            speech_time.enrich_overlaps([(1,at,a),(owner,at+timedelta(seconds=delta),b)])
            self.assertEqual(bool(a[0].get("estimated_date")),expected)
            self.assertFalse(a[0].get("message_at"))

    def test_title_is_review_only(self):
        self.add("你好",name="张三-星河科技-产品总监")
        self.assertEqual(self.ask(state="review")["items"],[])
        row,=self.ask()["items"]
        self.assertEqual({c["field"] for c in row["candidates"]},{"role","company"})
        self.assertFalse(row["confirmed"])
        self.assertTrue(all(c["confidence"]=="需核实" for c in row["candidates"]))

    def test_safe_reference_survives_masked_contact_name(self):
        name="张三"+"13800000000"
        self.add("我常驻上海",name=name)
        row,=self.ask()["items"]
        self.assertNotEqual(row["name"],name)
        candidate=next(c for c in row["candidates"] if c["field"]=="region")
        self.apply([dict(person_ref=row["person_ref"],candidate_ref=candidate["candidate_ref"])])
        self.assertEqual(self.card(name)["fields"]["region"],"上海")

class UnifiedProfileTests(unittest.TestCase):
    def setUp(self):
        self.db=Path(self.enterContext(TemporaryDirectory())).resolve()/"social.db"
        store.init_db(self.db,upgrade=True)
        store.ingest_capture(self.db,raw_text="张三：你好",contact_hint="张三",source="manual")
        image=self.db.with_suffix(".png")
        image.write_bytes(b"fake"*50)
        friend_card.import_friend_card(self.db,image_file=str(image),confirmed=True,
            confirmation_text=friend_card.IMPORT_CONFIRM,ocr_runner=lambda _:sample_obs(nickname="张三",region="四川 成都"))
        with store.connect(self.db) as conn:
            conn.execute("""update contact_friend_cards set tags_json='["同学"]',source_info='通过群聊添加',
                         relationship='朋友',memo='老同学'""")

    def profile(self):
        return workbuddy.call(self.db,"get_contact_profile",dict(name="张三",portrait=True))

    def change(self,**kw):
        return workbuddy.call(self.db,"update_contact_profiles",dict(confirmed=True,confirmation_text=crm.CONFIRM,
            changes=[dict(name="张三",version=self.profile()["version"],**kw)]))

    def test_inherit_and_protect(self):
        before=self.db.read_bytes()
        card=self.profile()
        self.assertEqual(card["tags"],["同学"])
        self.assertEqual([card["fields"][k] for k in ("region","context","notes","category")],
                         ["四川 成都","通过群聊添加","老同学","朋友"])
        self.assertEqual(card["profile_candidates"],[])
        self.assertEqual(self.db.read_bytes(),before)
        self.change(region="上海",add_tags=["手工"],append_notes="保留")
        self.assertEqual(self.profile()["tags"],["同学","手工"])
        self.assertIn("老同学",self.profile()["fields"]["notes"])
        self.assertEqual(self.profile()["fields"]["region"],"上海")
        self.assertTrue(self.profile()["profile_candidates"][0]["conflict"])
        self.change(region="",tags=[],notes="",category="",context="")
        with store.connect(self.db) as conn:
            conn.execute("update contact_friend_cards set region='北京'")
        self.assertFalse(self.profile()["tags"])
        for key in ("region","context","category","notes"):
            self.assertFalse(self.profile()["fields"][key])
        self.assertFalse(self.profile()["profile_candidates"])

    def test_conflicts_only_and_equivalent_region(self):
        self.change(region="四川成都",category="客户")
        result=workbuddy.call(self.db,"secretary",dict(view="archive",state="review"))
        row,=result["items"]
        self.assertEqual([c["field"] for c in row["candidates"]],["category"])
        self.assertEqual(self.profile()["fields"]["category"],"客户")

    def test_cleared_account_stays_empty_on_import(self):
        self.change(wechat_id="")
        with store.connect(self.db) as conn:
            pid=conn.execute("select id from people where name='张三'").fetchone()[0]
            friend_card._sync_person_wechat_id(conn,pid,"wx_demo_1024")
            self.assertFalse(conn.execute("select wechat_id from people where id=?",(pid,)).fetchone()[0])
        self.assertFalse(self.profile()["fields"]["wechat_id"])

    def test_updated_card_and_identity(self):
        self.change(company="手填公司")
        previous=self.profile()["version"]
        with store.connect(self.db) as conn:
            conn.execute("update contact_friend_cards set region='北京'")
        self.assertNotEqual(previous,self.profile()["version"])
        self.assertEqual(self.profile()["fields"]["region"],"北京")
        with store.connect(self.db) as conn:
            conn.execute("update people set wechat_id='different_account' where name='张三'")
        self.assertEqual(self.profile()["fields"]["region"],"")
        self.assertEqual(self.profile()["fields"]["company"],"手填公司")
