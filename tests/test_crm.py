import _env_guard  # noqa: F401

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from wsa import crm, commitments, workbuddy
from wsa.contact_directory import read_directory
from wsa.enrichment import record_contact_enrichment, list_contact_enrichments
from wsa.store import ingest_capture, connect


class CRMTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())).resolve()/"social.db"
        self.add("张三","张三：合作项目的报价有变动。\n我：我明天提交合同")
        self.add("李四","李四：麻烦你周五之前把发票发给我")
        self.add("项目群（2）","请你发送群内材料")

    def add(self,name,text):
        ingest_capture(self.db,raw_text=text,source="manual",contact_hint=name,
                       message_at="2026-12-21T16:30:00+08:00")

    def call(self,op,**data):
        return workbuddy.call(self.db,op,data)

    def read(self,name="张三",**args):
        return self.call("get_contact_profile",name=name,**args)

    def patch(self,name="张三",**attrs):
        return dict(name=name,version=self.read(name)["version"],**attrs)

    def save(self,*changes):
        return self.call("update_contact_profiles",changes=list(changes),
                         confirmed=True,confirmation_text=crm.CONFIRM)

    def test_partial_updates_batch_history_and_import(self):
        record_contact_enrichment(self.db,person_name="张三",fields={"company":"测试公司"})
        self.save(self.patch(category="合作伙伴",add_tags=["AI","ai","报价"],notes="初识"),
                  self.patch("李四",category="客户",tags=["报价"],priority="重要"))
        self.save(self.patch(remove_tags=["AI"],add_tags=["项目"],append_notes="待复核"))
        d=self.read(history=True)
        self.assertEqual(d["tags"],["报价","项目"])
        self.assertEqual(d["fields"]["notes"],"初识\n待复核")
        self.assertEqual(d["fields"]["category"],"合作伙伴")
        self.assertEqual(d["fields"]["company"],"测试公司")
        self.assertEqual(d["history"][0]["before"]["notes"],"初识")
        self.assertEqual(self.call("query_crm",view="tags")["items"][0]["count"],2)
        self.assertEqual(self.call("query_crm",category="客户",tag="报价")["total"],1)
        self.assertEqual(self.call("query_crm",view="categories")["total"],2)
        self.save(self.patch(notes=""))
        record_contact_enrichment(self.db,person_name="张三",fields={"category":"覆盖","notes":"旧备注","role":"运营"})
        self.assertEqual(self.read()["fields"]["notes"],"")
        self.assertEqual(self.read()["fields"]["category"],"合作伙伴")
        self.assertEqual(self.read()["fields"]["role"],"运营")
        self.assertEqual(self.read()["tags"],["报价","项目"])

    def test_conflict_rolls_back_entire_batch(self):
        stale=self.patch(category="客户")
        self.save(self.patch(notes="来自会面"))
        with self.assertRaises(ValueError):
            self.save(self.patch("李四",notes="不能部分提交"),stale)
        self.assertEqual(self.read("李四")["fields"]["notes"],"")
        for change in (dict(name="项目群（2）",version="fake",category="客户"),
                       self.patch(tags=["单一,标签"]),self.patch(priority="A"),
                       self.patch(notes="x",append_notes="y"), self.patch(bad_key="a")):
            with self.assertRaises(ValueError):
                self.save(change)
        with self.assertRaises(ValueError):
            self.call("update_contact_profiles",changes=[self.patch(tags=["客户"])])
        with self.assertRaises(ValueError):
            self.read("项目群（2）")

    def test_suggestion_never_writes_or_overrides(self):
        self.assertIn("合作关系",[x["value"] for x in self.read(suggest=True)["suggestions"]])
        self.assertEqual(list_contact_enrichments(self.db),[])
        self.save(self.patch(category="朋友"))
        self.assertFalse(any(x["field"]=="category" for x in self.read(suggest=True)["suggestions"]))
        self.assertEqual(self.call("query_crm",incomplete=True)["total"],2)

    def test_candidates_and_lifecycle(self):
        result=self.call("query_crm",view="tasks")
        self.assertEqual(result["total"],2)
        self.assertEqual({x["name"] for x in result["items"]},{"张三","李四"})
        for item in result["items"]:
            self.assertEqual((item["status"],item["actor"],item["suggested_actor"]),("promised" if item["name"]=="张三" else "candidate","unknown","me"))
        item=self.read()["tasks"][0]
        self.assertEqual(item["due"],"2026-12-22")
        self.call("update_commitment",action="confirm",actor="me",task_id=item["task_id"],
                  revision=item["revision"],confirmed=True,confirmation_text=commitments.CONFIRMATION)
        self.assertEqual(self.call("query_crm",view="tasks",status="open",actor="me")["total"],1)
        self.assertEqual(self.call("scan_crm_tasks",confirmed=True,confirmation_text="extract private tasks")["added"],0)
        self.assertEqual(read_directory(self.db,name="张三")["contact"]["open_count"],1)
        self.call("update_commitment",action="complete",task_id=item["task_id"],revision=1,
                  confirmed=True,confirmation_text=commitments.CONFIRMATION)
        self.assertEqual(self.call("query_crm",view="tasks",status="done")["total"],1)

    def test_negative_and_appointment(self):
        for t in ("请查收已发送的发票","不用提交材料","麻烦你取消会议","你明天能否参加会议？","昨天开完会了","请问能帮忙吗？"):
            self.assertFalse(list(commitments.requests(t)))
        self.assertEqual(list(commitments.requests("明天上午十点开会")),["明天上午十点开会"])

    def test_history_cascades(self):
        self.save(self.patch(category="朋友"))
        with connect(self.db) as conn:
            conn.execute("delete from contact_enrichments where person_name='张三'")
            self.assertEqual(conn.execute("select count(*) from contact_profile_events").fetchone()[0],0)

    def test_card_inheritance_scoped_to_one_batch_with_thousand_contacts(self):
        from unittest.mock import patch
        from wsa import friend_card, contact_directory
        stamp = "2026-12-21T16:30:00+08:00"
        names = [f"测试联系人{i:04d}" for i in range(1000)]
        with connect(self.db) as c:
            for ddl in friend_card.CARD_DDL:
                c.execute(ddl)
            for name in names:
                person = c.execute("insert into people(name,created_at,updated_at) values(?,?,?)",
                                   (name,stamp,stamp)).lastrowid
                cid = c.execute("""insert into captures(person_id,captured_at,source,raw_text,clean_text,text_hash,created_at)
                              values(?,?,'manual','测试','测试',?,?)""",(person,stamp,name,stamp)).lastrowid
                c.execute("""insert into library_documents(capture_id,slot,zone,title,body,speaker,stamp,
                              occurrence,reviewed,terms) values(?,0,'正文','','测试','','',0,0,'')""",(cid,))
            c.execute("""insert into contact_friend_cards(card_id,dedupe_key,person_id,nickname,display_name,
                      region,source_image_sha256,source_image_name,imported_at,updated_at)
                      select 'fixture','fixture',id,name,name,'上海','abc','demo',?,? from people where name='张三'""",
                      (stamp,stamp))
            c.execute("delete from library_dirty where capture_id>3")
        first = self.patch(notes="人工备注")
        self.assertEqual(self.read()["fields"]["region"],"上海")
        changes = [dict(name=n,version=crm._version(n,{},0),notes="新备注") for n in names[:29]]
        with patch.object(contact_directory,"_prepare",wraps=contact_directory._prepare) as prepare:
            result = self.save(first,*changes)
            self.assertEqual(prepare.call_count,1)
        self.assertEqual(len(result["items"]),30)
        with connect(self.db) as c:
            self.assertNotIn("region",crm._load(c,"张三",raw=True)[0])
        self.save(self.patch(region="北京"))
        self.assertEqual(self.read()["fields"]["region"],"北京")
        self.save(self.patch(region=""))
        self.assertEqual(self.read()["fields"]["region"],"")
        self.assertEqual(self.read()["fields"]["notes"],"人工备注")
