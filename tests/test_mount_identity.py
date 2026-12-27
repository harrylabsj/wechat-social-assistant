import _env_guard  # noqa: F401

from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from wsa import file_identity, frame_archive, retention, store


class MountIdentityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.db = self.root / "social.db"
        self.at = datetime.now(timezone.utc) - timedelta(days=8)
        self.source = self.root / "example.png"
        self.source.write_bytes(b"synthetic image")
        store.init_db(self.db, upgrade=True)

    def save_both(self):
        frame = frame_archive.save(self.db, self.source, self.at)
        image = frame.parent / "wechat-20261201-101010-123456.png"
        image.write_bytes(b"synthetic image")
        store.ingest_capture(self.db, raw_text="普通交流内容", contact_hint="张三",
                             source="watch", image_path=str(image), image_managed=True,
                             captured_at=self.at.isoformat(), interaction_at=None)
        return frame, image

    def renumber(self):
        with closing(frame_archive._open(self.db, True)) as c, c:
            c.execute("update frames set device=device+1")
        with store.connect(self.db) as c:
            c.execute("update screenshot_receipts set db_device=db_device+2,device=device+1")

    def verify_cleanup(self, frame, image):
        self.renumber()
        self.assertEqual(retention.sweep(self.db)["eligible"], 2)
        self.assertTrue(frame.exists() and image.exists())
        self.assertEqual(retention.sweep(self.db, apply=True)["removed"], 2)
        self.assertFalse(frame.exists() or image.exists())
        with closing(frame_archive._open(self.db, False)) as c:
            self.assertEqual(c.execute("select count(*) from frame_identities").fetchone()[0], 0)
        with store.connect(self.db) as c:
            self.assertEqual(c.execute("select count(*) from screenshot_identities").fetchone()[0], 0)
            self.assertEqual(c.execute("select count(*) from captures").fetchone()[0], 1)

    @unittest.skipUnless(sys.platform == "darwin", "native macOS volume identity")
    def test_real_mac_volume_and_birthtime(self):
        frame, image = self.save_both()
        self.assertTrue(file_identity.stable_id(frame))
        self.verify_cleanup(frame, image)

    def test_matching_legacy_receipts_only_and_repeatable_enrollment(self):
        with patch.object(file_identity, "stable_id", return_value=None):
            frame, image = self.save_both()
        with closing(frame_archive._open(self.db, True)) as c, c:
            c.execute("drop table frame_identities")
        self.assertEqual(retention.sweep(self.db)["eligible"], 2)
        with patch.object(file_identity, "stable_id", return_value="original"):
            self.assertEqual(retention.enroll_existing(self.db), 2)
            self.assertEqual(retention.enroll_existing(self.db), 0)
            self.verify_cleanup(frame, image)

    def test_legacy_mismatched_devices_never_adopted(self):
        with patch.object(file_identity, "stable_id", return_value=None):
            paths = self.save_both()
        self.renumber()
        with patch.object(file_identity, "stable_id", return_value="other"):
            self.assertEqual(retention.enroll_existing(self.db), 0)
            self.assertEqual(retention.sweep(self.db, apply=True)["skipped"], 2)
            self.assertTrue(all(p.exists() for p in paths))

    def test_wrong_volume_or_missing_identity_never_falls_back(self):
        with patch.object(file_identity, "stable_id", return_value="original"):
            paths = self.save_both()
        for key in ("different", None):
            with patch.object(file_identity, "stable_id", return_value=key):
                self.assertEqual(retention.sweep(self.db, apply=True)["skipped"], 2)
                self.assertTrue(all(p.exists() for p in paths))
        self.renumber()
        with patch.object(file_identity, "stable_id", return_value="original"):
            for path in paths:
                path.write_bytes(b"replaced")
            self.assertEqual(retention.sweep(self.db, apply=True)["removed"], 0)

    def test_changed_database_identity_is_rejected(self):
        with patch.object(file_identity, "stable_id", return_value="original"):
            frame, image = self.save_both()
        self.renumber()
        with patch.object(file_identity, "stable_id", side_effect=lambda p: "copy" if p == self.db else "original"):
            self.assertEqual(retention.sweep(self.db, apply=True)["removed"], 1)
            self.assertTrue(image.exists())
            self.assertFalse(frame.exists())
