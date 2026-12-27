import _env_guard  # noqa: F401

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from wsa import frame_archive, retention
from wsa.store import init_db


class FrameArchiveTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.db = root/'social.db'
        self.src = root/'input.png'
        self.src.write_bytes(b'frame')
        self.now = datetime.now(timezone.utc)

    def save(self, days=8):
        return frame_archive.save(self.db, self.src, self.now-timedelta(days=days))

    def test_independent_of_text_and_repeats(self):
        a, b = self.save(), self.save()
        boundary = self.save(7)
        self.assertNotEqual(a,b)
        self.assertEqual(a.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.db.exists())
        self.assertEqual(retention.sweep(self.db,0,apply=True,now=self.now)['removed'],0)
        self.assertEqual(retention.sweep(self.db,7,now=self.now)['eligible'],2)
        self.assertTrue(a.exists())
        result=retention.sweep(self.db,7,apply=True,now=self.now)
        self.assertEqual((result['removed'], result['freed']), (2,10))
        self.assertFalse(b.exists())
        self.assertTrue(boundary.exists())
        self.assertFalse(self.db.exists())

    def test_skip_unregistered_replaced_and_linked(self):
        a,b,d=self.save(),self.save(),self.save()
        a.write_bytes(b'changed')
        b.unlink()
        b.symlink_to(self.src)
        (self.db.parent/'hardlink').hardlink_to(d)
        untracked=a.parent/'frame-20261201-111111-111111-abcdef00.png'
        untracked.write_bytes(b'other')
        init_db(self.db)
        result=retention.sweep(self.db,7,apply=True,now=self.now)
        self.assertEqual((result['removed'],result['skipped']),(0,3))
        self.assertTrue(all(p.exists() for p in (a,b,d,untracked,self.src)))

    def test_failed_write_no_partial_file(self):
        self.src.unlink()
        with self.assertRaises(FileNotFoundError):
            self.save()
        self.assertFalse(list((self.db.parent/'captures').iterdir()))

    def test_other_database_never_owns_frames(self):
        a=self.save()
        other=self.db.parent/'other.db'
        init_db(other)
        self.assertEqual(retention.sweep(other,7,apply=True,now=self.now)['removed'],0)
        self.assertTrue(a.exists())


class ScheduledFrameTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        from wsa import watch_service as service
        self.service = service
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.db = self.root/'data/social.db'
        self.control(keep_images=True, save_full_window=True, interval_seconds=3)
        self.policy=service._policy(self.db)
        self.enterContext(patch.object(service,'frontmost_window_id',return_value=99))
        self.enterContext(patch.object(service,'capture_screenshot',
                                      side_effect=lambda p, **kw: p.write_bytes(b'original')))
        self.ocr=self.enterContext(patch.object(service,'ocr_image'))

    def control(self,**values):
        self.service.control(self.db,'watch_config',dict(confirmed=True,confirmation_text='watch config',**values))

    def grab(self):
        return self.service._save_window(self.db,'mock',self.policy)

    def read(self,saved):
        return self.service._recognize_saved(self.db,'mock',self.policy,saved)

    def test_skip_identical_archived_ocr_but_periodically_recheck(self):
        state={}
        self.ocr.return_value="张三\n明天见面"
        def check():
            return self.service._recognize_saved(self.db,"mock",self.policy,self.grab(),state)
        self.assertEqual(check(),"inserted")
        self.assertEqual(check(),"unchanged")
        self.ocr.assert_called_once()
        state["checked"]-=61
        self.assertEqual(check(),"duplicates")
        self.assertEqual(self.ocr.call_count,2)
        self.assertEqual(len(list((self.db.parent/"captures").glob("*.png"))),3)

    def test_repeated_frame_stored_before_ocr(self):
        first=self.grab()
        second=self.grab()
        self.ocr.assert_not_called()
        self.assertTrue(first[0].is_file())
        self.assertNotEqual(first[0],second[0])
        self.assertFalse(self.db.exists())
        self.ocr.return_value="张三\n明天见面"
        self.assertEqual(self.read(first),'inserted')
        self.assertEqual(self.read(second),'duplicates')
        self.assertEqual(len(list((self.db.parent/'captures').glob('*.png'))),2)
        from wsa.store import connect,orphan_capture_images
        with connect(self.db) as c:
            self.assertEqual(c.execute("select count(*) from captures").fetchone()[0],1)
            self.assertEqual(orphan_capture_images(c,managed_roots=(self.db.parent/'captures',)),[])
        result=retention.sweep(self.db,7,apply=True,now=datetime.now(timezone.utc)+timedelta(days=8))
        self.assertEqual(result['removed'],2)
        with connect(self.db) as c:
            self.assertEqual(c.execute("select count(*) from captures").fetchone()[0],1)

    def test_skips_errors_and_empty_text_leave_originals(self):
        for reason in ('group','system','ambiguous_marker','empty_body'):
            saved=self.grab()
            def skip(path,*,retain,on_skip):
                self.assertFalse(retain)
                self.assertNotEqual(path,saved[0])
                on_skip(reason)
            self.ocr.side_effect=skip
            self.assertEqual(self.read(saved),'filtered:'+reason)
            self.assertEqual(saved[0].read_bytes(),b'original')
        saved=self.grab()
        self.ocr.side_effect=self.service.CaptureError('offline')
        with self.assertRaises(self.service.CaptureError):
            self.read(saved)
        self.assertTrue(saved[0].exists())
        self.assertFalse(self.db.exists())
        self.assertEqual(retention.sweep(self.db,7,now=datetime.now(timezone.utc)+timedelta(days=8))['eligible'],5)

    def test_changed_file_and_revocation(self):
        saved=self.grab()
        saved[0].write_bytes(b'replaced')
        self.assertEqual(self.read(saved),'cancelled')
        saved=self.grab()
        self.control(keep_images=False)
        self.assertFalse(self.service._policy(self.db)['save_full_window'])
        self.assertEqual(self.read(saved),'cancelled')
        self.assertIsNone(self.grab())
        self.ocr.assert_not_called()

    def test_no_silent_opt_in(self):
        self.control(keep_images=False)
        self.control(keep_images=True)
        self.assertFalse(self.service._policy(self.db)['save_full_window'])
        for opt in (True, 1, "true"):
            with self.assertRaises(ValueError):
                self.control(save_full_window=opt)

    def test_switch_during_frame_never_publishes(self):
        from unittest.mock import patch
        with patch.object(self.service,'frontmost_window_id',side_effect=[99,100]):
            self.assertIsNone(self.grab())
        self.ocr.assert_not_called()
        self.assertFalse(list(self.db.parent.rglob('*.png')))
        self.assertFalse(frame_archive.receipts(self.db).exists())

    def test_background_and_paused_never_grab(self):
        from unittest.mock import Mock,patch
        from types import SimpleNamespace
        s=self.service
        for pause in (False,True):
            if pause:
                s.control(self.db,"watch_pause",dict(confirmed=True,confirmation_text="watch pause"))
            with patch.object(s,"WatchMenu"),patch.object(s,"_save_window") as save, \
                    patch.object(s,"frontmost_app_status",return_value=SimpleNamespace(name="微信" if pause else "Finder")), \
                    patch.object(s.time,"sleep",side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    s.run(self.db,Mock())
                save.assert_not_called()
                s.capture_screenshot.assert_not_called()
