import _env_guard  # noqa: F401

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from wsa import crm, directory_index, store, workbuddy
from wsa.contact_directory import Catalog
from datetime import datetime


class DirectoryScaleTests(unittest.TestCase):
    def setUp(self):
        self.db=Path(self.enterContext(TemporaryDirectory())).resolve()/"social.db"
        store.init_db(self.db,upgrade=True)
        for i in range(12):
            name="张三" if i%2 else "李四"
            stamp=f"2026-01-10T11:{i:02d}:00+08:00"
            store.ingest_capture(self.db,contact_hint=name,source="manual",raw_text=name+"：讨论报价方案"+str(i),
                                 captured_at=stamp,message_at=stamp,distinct=True)
        self.enterContext(patch.object(directory_index,"large",return_value=True))

    def search(self,q,page=1):
        return workbuddy.call(self.db,"search_messages",dict(query=q,page=page))

    def test_paged_search_matches_original(self):
        cases=[(text,page) for text in ("报价","报价方案","张三","讨论报价方案11","未收录","价")
               for page in (1,2,3,10)]
        before=[self.search(q,p) for q,p in cases]
        directory_index.rebuild(self.db)
        self.assertEqual([self.search(q,p) for q,p in cases],before)
        self.assertEqual(self.search("报价",3)["total"],12)
        self.assertEqual(len(self.search("报价",3)["items"]),2)
        self.assertEqual(len(self.search("报价",4)["items"]),0)

    def test_scope_and_hidden_contacts_not_reused(self):
        directory_index.rebuild(self.db)
        with store.connect(self.db) as c:
            self.assertTrue(directory_index.valid(c))
        workbuddy.call(self.db,"set_contact_visibility",dict(name="张三",visible=False,confirmed=True,
                       confirmation_text=crm.VISIBILITY_CONFIRM))
        with store.connect(self.db) as c:
            self.assertFalse(directory_index.valid(c))
        self.assertEqual(self.search("报价")["total"],6)
        directory_index.rebuild(self.db)
        self.assertEqual(self.search("张三")["total"],0)
        directory=Catalog(self.db,datetime.now().astimezone())
        self.assertIsNone(directory.detail("张三"))
        self.assertEqual(len(directory.detail("李四")["timeline"]),6)
        self.assertNotIn("张三",json.dumps(directory.listing,ensure_ascii=False))

    def test_new_message_invalidates_generation(self):
        directory_index.rebuild(self.db)
        store.ingest_capture(self.db,contact_hint="张三",source="manual",raw_text="张三：另一个话题",
                             message_at="2026-01-11T09:00:00+08:00",distinct=True)
        self.assertEqual(self.search("另一个话题")["total"],1)
        directory_index.rebuild(self.db)
        self.assertEqual(self.search("另一个话题")["total"],1)
