import _env_guard  # noqa: F401

from contextlib import closing
import http.client
import importlib.util
import json
from pathlib import Path
import re
import tempfile
import threading
import unittest
import zipfile

from tools.build_haina_expert import build, EXPERT
from wsa.store import ingest_capture
from wsa import workbuddy

BASE = EXPERT/"skills/wsa-runtime/scripts"
spec = importlib.util.spec_from_file_location("desk", BASE/"desk.py")
desk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desk)


class WorkbenchTests(unittest.TestCase):
    def test_zip_contains_desk(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"workspace.zip"
            build(path)
            with zipfile.ZipFile(path) as z:
                for n in ("desk.py","desk.html"):
                    self.assertEqual(z.read("skills/wsa-runtime/scripts/"+n),(BASE/n).read_bytes())
                manifest=json.loads(z.read(".codebuddy-plugin/plugin.json"))
                self.assertEqual(manifest["quickPrompts"][0]["zh"],"打开人脉工作台")
                self.assertEqual(manifest["defaultInitPrompt"], manifest["quickPrompts"][0])
                self.assertTrue(any("新手引导" in item["zh"] for item in manifest["quickPrompts"]))
                self.assertIn("新手引导", z.read("skills/wsa-runtime/scripts/desk.html").decode())
                self.assertIn("检查首条记录", z.read(Path(manifest["agents"][0]).as_posix()).decode())
                self.assertEqual(manifest["profession"]["zh"],"社交人脉助手")
                self.assertEqual([tag["zh"] for tag in manifest["tags"]], ["人脉档案", "同步微信", "智能助手"])
                self.assertNotIn("微信", json.dumps({k: v for k, v in manifest.items() if k not in ("tags", "displayDescription")}, ensure_ascii=False))
                agent = z.read(manifest["agents"][0].removeprefix("./")).decode()
                self.assertIn("profession:\n  zh: 社交人脉助手", agent)
                self.assertIn("人脉工作台 · 社交人脉助手", z.read("skills/wsa-runtime/scripts/desk.html").decode())
                self.assertNotIn("http://localhost:3777", (BASE/"desk.html").read_text())

    def setUpServer(self):
        self.db=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()/"social.db"
        ingest_capture(self.db,contact_hint="张三",raw_text="我：我明天提交方案",source="manual")
        ingest_capture(self.db,contact_hint="项目群（2）",raw_text="不应出现在工作台",source="manual")
        profile=workbuddy.call(self.db,"get_contact_profile",dict(name="张三"))
        workbuddy.call(self.db,"update_contact_profiles",dict(changes=[dict(name="张三",
            version=profile["version"],category="客户",tags=["合作","AI"],notes="详情专属备注")],
            confirmed=True,confirmation_text="update contact profiles"))
        self.before=self.db.read_bytes()
        try:
            self.server=desk.Desk(self.db)
        except PermissionError:
            self.skipTest("sandbox prohibits loopback")
        self.addCleanup(self.server.server_close)
        thread=threading.Thread(target=self.server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)

    def request(self,path,method="GET",**headers):
        with closing(http.client.HTTPConnection("127.0.0.1",self.server.server_port,timeout=4)) as c:
            c.request(method,path,headers=headers)
            r=c.getresponse()
            self.assertEqual(r.getheader("Cache-Control"),"no-store")
            return r.status,r.read().decode()

    def test_portrait_stays_in_detail_and_evidence_is_locatable(self):
        self.setUpServer()
        ingest_capture(self.db,contact_hint="张三",raw_text="张三：我常驻上海。我想了解AI报表。",source="manual")
        _,page=self.request("/contacts")
        self.assertIn("资料待核对",page)
        self.assertIn("动态人脉画像",page)
        self.assertIn('if(incoming)heading.append(el("small","其中私聊来信 "+incoming+" 条"))',page)
        self.assertNotIn("查看时间依据",page)
        headers={"X-WSA-Desk":re.search('<script nonce="([^"]+)">',page)[1]}
        _,body=self.request("/directory",**headers)
        card=json.loads(body)["crm"]["contacts"][0]
        self.assertNotIn("portrait",card)
        self.assertNotIn("profile_candidates",card)
        self.assertEqual(card["review_count"],0)
        _,detail=self.request("/person/"+card["ref"],**headers)
        c=json.loads(detail)["contact"]
        self.assertEqual(c["profile_candidates"][0]["value"],"上海")
        self.assertIn(c["portrait"]["need"]["evidence_id"],{e["evidence_id"] for e in c["timeline"]})

    def test_insight_follows_new_messages_and_stays_on_detail(self):
        self.setUpServer()
        _, page = self.request("/contacts")
        headers = {"X-WSA-Desk": re.search('<script nonce="([^"]+)">',page)[1]}
        _, body = self.request("/directory", **headers)
        card, = json.loads(body)["crm"]["contacts"]
        self.assertNotIn("insight", card)
        path = "/person/" + card["ref"]
        _, before = self.request(path, **headers)
        self.assertFalse(json.loads(before)["contact"]["insight"].get("suggestion"))
        ingest_capture(self.db,contact_hint="张三",raw_text="张三：零售报表系统怎么收费？",source="manual")
        _, after = self.request(path, **headers)
        contact = json.loads(after)["contact"]
        insight = contact["insight"]
        self.assertIn("价格", insight["portrait"])
        self.assertTrue(insight["suggestion"])
        self.assertIn(insight["evidence_id"], {m["evidence_id"] for m in contact["timeline"]})

    def test_snapshot_shared_and_hidden_contact_invalidates_detail(self):
        from unittest.mock import patch
        from wsa import contact_directory, crm
        self.setUpServer()
        token = self.server.key
        headers = {"X-WSA-Desk":token}
        with patch.object(contact_directory,"read_directory",wraps=contact_directory.read_directory) as read:
            _, listing = self.request("/directory",**headers)
            ref = json.loads(listing)["crm"]["contacts"][0]["ref"]
            for view in ("summary","availability","quality","quality"):
                self.assertEqual(self.request("/insights",**headers,**{"X-WSA-Query":json.dumps({"view":view})})[0],200)
            self.assertEqual(self.request("/person/"+ref,**headers)[0],200)
            self.assertEqual(read.call_count,1)
        workbuddy.call(self.db,"set_contact_visibility",dict(name="张三",visible=False,
                       confirmed=True,confirmation_text=crm.VISIBILITY_CONFIRM))
        self.assertEqual(self.request("/person/"+ref,**headers)[0],404)
        self.assertNotIn("张三",self.request("/directory",**headers)[1])
        self.assertEqual(self.request("/avatar/1")[0],403)

    def test_timeline_paging_and_anchor(self):
        from urllib.parse import quote
        rows=[dict(evidence_id=str(i),direction="incoming",group_name=None) for i in range(75)]
        result=dict(contact=dict(timeline=rows))
        def page(**args):
            return desk.timeline_page(result,quote(json.dumps(args)))["contact"]
        self.assertEqual(page()["timeline"],rows[-30:])
        self.assertEqual(page(before="45")["timeline"],rows[15:45])
        self.assertEqual(page(after="59")["timeline"],rows[60:])
        self.assertIn(rows[3],page(around="3")["timeline"])
        self.assertEqual(page()["window"]["incoming"],75)
        with self.assertRaises(ValueError):
            page(around="missing")

    def test_same_desk_content_and_database_share_service(self):
        from unittest.mock import patch
        import shutil
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            for name in ("desk.py","desk.html","bridge.py"):
                shutil.copy2(BASE/name,root/name)
            db=root/"social.db"
            old=desk.state_path(db)
            with patch.object(desk,"HERE",root):
                self.assertEqual(old,desk.state_path(db))
                self.assertNotEqual(old,desk.state_path(root/"second.db"))
                (root/"desk.html").write_text("changed")
                self.assertNotEqual(old,desk.state_path(db))

    def test_compact_directory_keeps_detail_private_and_refreshes(self):
        from unittest.mock import patch
        from urllib.parse import quote
        from wsa import directory_index
        self.setUpServer()
        headers={"X-WSA-Desk":self.server.key}
        with patch.object(directory_index,"large",return_value=True):
            directory_index.rebuild(self.db)
            code,data=self.request("/directory",**headers,**{"X-WSA-Query":quote('{"first":true}')})
            self.assertEqual(code,200)
            self.assertNotIn("详情专属备注",data)
            listing=json.loads(data)["crm"]
            self.assertEqual(listing["total"],1)
            ref=listing["contacts"][0]["ref"]
            self.assertNotIn("timeline",listing["contacts"][0])
            code,data=self.request("/person/"+ref,**headers)
            self.assertEqual(code,200)
            self.assertEqual(json.loads(data)["contact"]["notes"],"详情专属备注")
            ingest_capture(self.db,contact_hint="李四",raw_text="李四：新对话",source="manual")
            code,data=self.request("/directory",**headers)
            self.assertEqual(code,200)
            self.assertEqual(len(json.loads(data)["crm"]["contacts"]),2)

    def test_read_only_directory_and_detail(self):
        self.setUpServer()
        status,page=self.request("/contacts")
        self.assertEqual(status,200)
        self.assertNotIn("张三",page)
        token=re.search('<script nonce="([^"]+)">',page)[1]
        headers={"X-WSA-Desk":token}
        status,body=self.request("/directory",**headers)
        self.assertEqual(status,200)
        self.assertNotIn("不应出现在工作台",body)
        self.assertNotIn("详情专属备注",body)
        crm=json.loads(body)["crm"]
        self.assertEqual([len(crm[k]) for k in ("contacts","tags","categories","tasks")],[1,2,1,1])
        card,=crm["contacts"]
        self.assertNotIn("timeline",card)
        status,item=self.request("/person/"+card["ref"],**headers)
        self.assertEqual(status,200)
        detail=json.loads(item)["contact"]
        self.assertEqual(detail["notes"],"详情专属备注")
        self.assertEqual(detail["timeline"][0]["speaker"],"我")
        self.assertEqual(self.before,self.db.read_bytes())

    def test_deny_other_origins_and_all_writes(self):
        self.setUpServer()
        h={"X-WSA-Desk":self.server.key}
        for method in ["POST","DELETE","PUT","PATCH","OPTIONS"]:
            self.assertEqual(self.request("/directory",method,**h)[0],405)
        self.assertEqual(self.request("/contacts",Host="example.invalid")[0],403)
        self.assertEqual(self.request("/directory",Origin="https://example.invalid",**h)[0],403)
        self.assertEqual(self.request("/directory")[0],403)
        self.assertEqual(self.request("/directory",**h,**{"Sec-Fetch-Site":"cross-site"})[0],403)
        for path in ("/api/contacts/enrichment","/person/other","/../social.db","/contacts?db=other"):
            self.assertEqual(self.request(path,**h)[0],404)
        self.assertEqual(self.before,self.db.read_bytes())
