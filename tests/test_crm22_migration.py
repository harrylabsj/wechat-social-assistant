import _env_guard  # noqa: F401

import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from wsa import store
from wsa.contact_directory import read_directory

CRM22_TABLES = {
    "crm22_messages", "crm22_sources", "crm22_suggestions",
    "crm22_evidence", "crm22_task_meta", "crm22_receipts",
}


def table_counts(conn):
    return {r[0]: conn.execute(f"select count(*) from {r[0]}").fetchone()[0]
            for r in conn.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%' order by name")}


class Crm22MigrationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.db = self.root / "social.db"

    def to_v8(self):
        store.init_db(self.db)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            for t in CRM22_TABLES:
                conn.execute(f"drop table if exists {t}")
            conn.execute("delete from schema_migrations where version >= 9")
        return self.db

    def test_schema_version_is_9_and_tables_created(self):
        self.assertEqual(store.SCHEMA_VERSION, 9)
        store.init_db(self.db)
        self.assertEqual(store.schema_version(self.db), 9)
        with closing(sqlite3.connect(self.db)) as conn:
            names = {r[0] for r in conn.execute("select name from sqlite_master where type='table'")}
            self.assertTrue(CRM22_TABLES <= names)
            self.assertEqual(conn.execute("pragma integrity_check").fetchone()[0], "ok")
            self.assertEqual(conn.execute("pragma foreign_key_check").fetchall(), [])

    def test_second_migration_is_noop_and_preserves_old_rows(self):
        store.ingest_capture(self.db, raw_text="我明天提交方案", contact_hint="张三", source="manual")
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("insert into contact_enrichments(person_name,source,fields_json,raw_text,imported_at,updated_at) values('张三','manual','{\"category\":\"朋友\"}','','2026-12-22','2026-12-22')")
            conn.commit()
        self.to_v8()
        with self.assertRaises(store.DatabaseMigrationError):
            store.init_db(self.db)
        with self.assertRaises(store.DatabaseMigrationError):
            store.ingest_capture(self.db, raw_text="李四：不可隐式迁移写入", contact_hint="李四", source="manual")
        store.init_db(self.db, upgrade=True)
        with closing(sqlite3.connect(self.db)) as conn:
            first = table_counts(conn)
            fields = conn.execute("select fields_json from contact_enrichments where person_name='张三'").fetchone()[0]
        store.init_db(self.db, upgrade=True)
        with closing(sqlite3.connect(self.db)) as conn:
            second = table_counts(conn)
            self.assertEqual(first, second)
            self.assertEqual(conn.execute("select fields_json from contact_enrichments where person_name='张三'").fetchone()[0], fields)
            self.assertEqual(conn.execute("select max(version) from schema_migrations").fetchone()[0], 9)
            self.assertEqual(conn.execute("pragma foreign_key_check").fetchall(), [])
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("insert into commitments(fingerprint,owner_id,evidence,speaker,title,actor,updated_at) values('x',1,'e','s','t','both','now')")

    def test_read_only_directory_does_not_migrate_or_create_tables(self):
        store.ingest_capture(self.db, raw_text="张三：明天见", contact_hint="张三", source="manual")
        self.to_v8()
        before = self.db.read_bytes()
        data = read_directory(self.db)
        self.assertEqual(data["policy"], "wsa.direct.v1")
        self.assertEqual(self.db.read_bytes(), before)
        with closing(sqlite3.connect(self.db)) as conn:
            names = {r[0] for r in conn.execute("select name from sqlite_master where type='table'")}
            self.assertFalse(CRM22_TABLES & names)
            self.assertEqual(conn.execute("select max(version) from schema_migrations").fetchone()[0], 8)


if __name__ == "__main__":
    unittest.main()
