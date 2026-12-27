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

    def test_new_message_survives_index_refresh(self):
        directory_index.rebuild(self.db)
        store.ingest_capture(self.db,contact_hint="张三",source="manual",raw_text="张三：另一个话题",
                             message_at="2026-01-11T09:00:00+08:00",distinct=True)
        self.assertEqual(self.search("另一个话题")["total"],1)
        directory_index.rebuild(self.db)
        self.assertEqual(self.search("另一个话题")["total"],1)

    def test_append_delta_merges_historical_messages_and_rechecks_visibility(self):
        directory_index.rebuild(self.db)
        for person, stamp in [("张三","11:05:30"),("李四","09:00:00"),("王五","12:00:00")]:
            text = f"{person}：讨论报价方案补充{stamp}"
            store.ingest_capture(self.db,contact_hint=person,source="manual",raw_text=text,
                                 message_at=f"2026-01-10T{stamp}+08:00",distinct=True)
        with store.connect(self.db) as c:
            self.assertTrue(directory_index.valid(c))
            self.assertEqual(c.execute("select count(*) from directory_delta").fetchone()[0],3)
        catalog = Catalog(self.db,datetime.now().astimezone())
        self.assertIsNotNone(catalog.detail("王五"))
        previews = {r["name"]:r.get("summary") for r in catalog.listing["crm"]["contacts"]}
        self.assertIn("补充",previews["王五"])
        queries = [(text,page) for text in ("报价","张三","补充","王五","讨论报价方案") for page in (1,2,3,4,10)]
        indexed = [self.search(*pair) for pair in queries]
        with patch.object(directory_index,"valid",return_value=False):
            self.assertEqual(indexed,[self.search(*pair) for pair in queries])
        with patch.object(directory_index,"COMPACT_AFTER",1):
            directory_index.rebuild(self.db)
        with store.connect(self.db) as c:
            self.assertEqual(c.execute("select count(*) from directory_delta").fetchone()[0],0)
        self.assertEqual(indexed,[self.search(*pair) for pair in queries])
        rebuilt = Catalog(self.db,datetime.now().astimezone())
        self.assertEqual(previews,{r["name"]:r.get("summary") for r in rebuilt.listing["crm"]["contacts"]})
        with store.connect(self.db) as c:
            c.execute("update library_documents set body='已更正' where slot=1 and capture_id=1")
            self.assertFalse(directory_index.valid(c))

    def test_cancelled_compaction_keeps_published_generation(self):
        from threading import Event
        directory_index.rebuild(self.db)
        store.ingest_capture(self.db,contact_hint="王五",source="manual",raw_text="王五：新报价",message_at="2026-01-11T09:00:00+08:00",distinct=True)
        cancel = Event()
        original = directory_index.timeline.filter_file_fragment_lines
        def interrupt(body):
            cancel.set()
            return original(body)
        with patch.object(directory_index, "COMPACT_AFTER", 1), patch.object(
                directory_index.timeline, "filter_file_fragment_lines", side_effect=interrupt):
            self.assertFalse(directory_index.rebuild(self.db,cancel=cancel))
        self.assertTrue(cancel.is_set())
        with store.connect(self.db) as c:
            self.assertTrue(directory_index.valid(c))
        self.assertEqual(self.search("报价")["total"],13)
