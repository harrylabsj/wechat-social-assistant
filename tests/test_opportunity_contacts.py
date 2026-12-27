import _env_guard  # noqa: F401
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from wsa import governance, opportunities, secretary, store, workbuddy


class ContactOpportunityTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())).resolve() / "social.db"
        store.init_db(self.db, upgrade=True)

    def add(self, body, minute, name="张三"):
        stamp = f"2025-12-21T10:{minute:02d}:00+08:00"
        return store.ingest_capture(self.db, raw_text=f"{name}：{body}", contact_hint=name,
                                    source="manual", captured_at=stamp, message_at=stamp, distinct=True)

    def ask(self, **args):
        return workbuddy.call(self.db, "secretary", dict(view="opportunities", **args))

    def test_weak_group_preserves_all_evidence(self):
        for n in range(8):
            self.add(f"我方报价如下第{n}次",n)
        self.add("合作伙伴名单如下",9)
        self.add("我方报价如下",10,"李四")
        d=self.ask(group_by="contact")
        self.assertEqual(d["summary"],dict(contacts=2,active=0,weak=3,signals=10))
        person=next(r for r in d["items"] if r["name"]=="张三")
        self.assertEqual(person["signal_count"],9)
        self.assertEqual(len(person["opportunities"]),2)
        self.assertEqual(len({s["evidence_id"] for o in person["opportunities"] for s in o["signals"]}),9)

    def test_separate_topics_and_saved_stages(self):
        self.add("门店系统怎么收费？",1)
        self.add("物流怎么收费？",2)
        self.assertEqual(self.ask()["total"],2)
        self.assertEqual(self.ask(group_by="contact")["total"],1)
        row=self.ask()["items"][0]
        args=dict(items=[dict(kind="opportunity",name="张三",id=row["id"],stage="已报价",next_step="等回复")])
        preview=workbuddy.call(self.db,"preview_workspace",args)
        workbuddy.call(self.db,"apply_workspace",dict(args,confirmed=True,confirmation_text=governance.CONFIRM,
                                                      preview_ref=preview["preview_ref"]))
        filtered=self.ask(group_by="contact",stage="已报价")
        self.assertEqual(filtered["total"],1)
        self.assertEqual(filtered["items"][0]["opportunities"][0]["next_step"],"等回复")
        self.assertEqual(filtered["summary"]["signals"],1)

    def test_existing_weak_review_is_not_lost(self):
        self.add("我方报价如下",1)
        self.add("我方报价如下第二版",2)
        cards,_,_=secretary.snapshot(self.db)
        e=cards[0]["timeline"][-1]
        oid="opp_"+governance.digest(["张三",e["capture_id"],e["evidence_id"]])[:18]
        history={(e["capture_id"],oid,"opportunity"):dict(at="2025-12-21",value=dict(stage="沟通中",next_step="演示"))}
        groups=opportunities.by_contact(opportunities.discover(cards,history))[0]
        self.assertEqual(len(groups),1)
        self.assertEqual(len(groups[0]["opportunities"]),2)
        self.assertTrue(any(o["id"]==oid and o["next_step"]=="演示" for o in groups[0]["opportunities"]))

    def test_contact_pagination_before_slicing(self):
        self.add("报价如下",1)
        cards,h,e=secretary.snapshot(self.db)
        repeated=[dict(cards[0],name=f"联系人{i}") for i in range(23)]
        with patch.object(secretary,"snapshot",return_value=(repeated,h,e)):
            one,two=[secretary.query(self.db,dict(view="opportunities",group_by="contact",page=i)) for i in (1,2)]
        self.assertEqual([one["total"],len(one["items"]),len(two["items"])],[23,20,3])
        self.assertEqual(len({c["name"] for c in one["items"]+two["items"]}),23)
