import _env_guard  # noqa: F401

from datetime import datetime, timezone, timedelta
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

from wsa import cli, memory_cards, retention, watch_service
from wsa.commitments import list_tasks, update_task, CONFIRMATION
from wsa.store import backup_database, connect, ingest_capture, upgrade_copy

NOW=datetime(2026,12,22,12,tzinfo=timezone.utc)


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.db=self.root/"social.db"
        self.photos=self.root/"captures"
        self.photos.mkdir()
        self.index=0

    def add(self, age, managed=True, path=None, create=True):
        self.index+=1
        path=path or self.photos/f"wechat-20261201-090000-{self.index:06}.png"
        if create:
            path.write_bytes(b"image")
        r=ingest_capture(self.db,raw_text=f"我明天提交报告第{self.index}份",contact_hint="张三",
                         image_path=str(path),image_managed=managed,captured_at=(NOW-timedelta(days=age)).isoformat(),
                         interaction_at=None,source="watch",distinct=True)
        return path,r.capture_id

    def test_preview_and_seven_day_boundary_preserve_everything_else(self):
        old,cid=self.add(8)
        exact,_=self.add(7)
        fresh,_=self.add(3)
        update_task(self.db,task_id=1,revision=0,action="confirm",actor="me",confirmed=True,confirmation_text=CONFIRMATION)
        memory_cards.update(self.db,name="张三",category="progress",content="保留记忆",capture_id=cid,
                  action="add",confirmed=True,confirmation_text=memory_cards.CONFIRM)
        preview=retention.sweep(self.db,now=NOW)
        self.assertEqual((preview["days"],preview["eligible"],preview["removed"]),(7,1,0))
        self.assertTrue(old.exists())
        result=retention.sweep(self.db,now=NOW,apply=True)
        self.assertEqual((result["removed"],result["freed"]),(1,5))
        self.assertFalse(old.exists())
        self.assertTrue(exact.exists() and fresh.exists())
        self.assertEqual(list_tasks(self.db,status="open")["total"],1)
        self.assertEqual(memory_cards.card(self.db,"张三")["confirmed"][0]["content"],"保留记忆")
        with connect(self.db) as c:
            self.assertEqual(tuple(c.execute("select image_path,image_managed from captures where id=?",(cid,)).fetchone()),(None,0))
            self.assertEqual(c.execute("select count(*) from captures").fetchone()[0],3)
            self.assertEqual(c.execute("select count(*) from ocr_observations").fetchone()[0],3)
            self.assertIn("报告",c.execute("select body from library_documents where capture_id=1").fetchone()[0])

    def test_invalid_unowned_and_replaced_images(self):
        paths=[self.add(10,False)[0],self.add(10,None)[0],self.add(10,path=self.photos/"user.png")[0],
               self.add(10,path=self.root/"wechat-20261001-010101-010101.png")[0]]
        replaced,_=self.add(10)
        replaced.write_bytes(b"replacement")
        paths.append(replaced)
        link,_=self.add(10)
        link.unlink()
        link.symlink_to(replaced)
        paths.append(link)
        hard,_=self.add(10)
        os.link(hard,self.root/"external.png")
        paths.append(hard)
        result=retention.sweep(self.db,now=NOW,apply=True)
        self.assertEqual(result["removed"],0)
        self.assertTrue(all(p.exists() for p in paths))

    def test_shared_reference_blocks_cleanup(self):
        old,_=self.add(14)
        self.add(1,path=old,create=False)
        other,_=self.add(14)
        self.add(13,path=other,create=False,managed=False)
        self.assertEqual(retention.sweep(self.db,now=NOW,apply=True)["removed"],0)
        self.assertTrue(old.exists() and other.exists())

    def test_copied_db_never_removes_original_images(self):
        old,_=self.add(30)
        dest=upgrade_copy(self.db,self.root/"copy")
        self.assertEqual(retention.sweep(dest,now=NOW,apply=True,captures_dir=self.photos)["removed"],0)
        self.assertTrue(old.exists())

    def test_restored_backup_cannot_remove_files_in_shared_root(self):
        old,_=self.add(21)
        backup=backup_database(self.db,self.root/"backup.db")
        self.assertEqual(retention.sweep(backup,now=NOW,apply=True)["removed"],0)
        self.assertTrue(old.exists())

    def test_policy_and_daily_checks(self):
        old,_=self.add(8)
        self.assertEqual(watch_service.status(self.db)["retention_days"],7)
        for value in (-1,True,"7",3651):
            with self.assertRaises(ValueError):
                watch_service.control(self.db,"watch_config",dict(confirmed=True,confirmation_text="watch config",retention_days=value))
        for days in (0,30):
            watch_service.control(self.db,"watch_config",dict(confirmed=True,confirmation_text="watch config",retention_days=days))
            self.assertEqual(retention.sweep(self.db,days,now=NOW,apply=True,scheduled=True)["removed"],0)
        self.assertTrue(old.exists())
        self.assertEqual(retention.sweep(self.db,7,now=NOW,apply=True,scheduled=True)["removed"],1)
        next_image,_=self.add(9)
        self.assertEqual(retention.sweep(self.db,7,now=NOW+timedelta(hours=20),apply=True,scheduled=True)["removed"],0)
        self.assertTrue(next_image.exists())
        self.assertEqual(retention.sweep(self.db,7,now=NOW+timedelta(hours=24),apply=True,scheduled=True)["removed"],1)

    def test_timer_does_not_purge_on_every_poll(self):
        self.add(10)
        log=Mock()
        timer=retention.DailyCleanup(self.db,log)
        with patch.object(retention,"sweep",return_value=dict(removed=0,failed=0)) as sweep:
            timer.tick()
            timer.tick()
            sweep.assert_called_once_with(self.db,7,apply=True,scheduled=True,captures_dir=None)

    def test_unlink_permission_error_preserves_reference(self):
        old,cid=self.add(10)
        with patch.object(Path,"unlink",side_effect=PermissionError):
            self.assertEqual(retention.sweep(self.db,now=NOW,apply=True)["failed"],1)
        with connect(self.db) as c:
            self.assertEqual(c.execute("select image_path from captures where id=?",(cid,)).fetchone()[0],str(old))

    def test_cli_settings_and_confirmation(self):
        old,_=self.add(20)
        out=io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["--db",str(self.db),"screenshots","--days","14"]),0)
        self.assertEqual(json.loads(out.getvalue())["days"],14)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["--db",str(self.db),"screenshots","--apply"]),2)
        self.assertTrue(old.exists())
