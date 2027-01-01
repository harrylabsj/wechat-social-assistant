"""Portable WorkBuddy entry and policy-only behaviour with synthetic data."""
import _env_guard  # noqa: F401

from datetime import datetime, timedelta
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools.build_haina_expert import build, EXPERT
from wsa import store, watch_service, commitments, proactive
from wsa.observations import OCRObservation

SCRIPTS = EXPERT / "skills/wsa-runtime/scripts"
spec = importlib.util.spec_from_file_location("portable_bridge", SCRIPTS/"bridge.py")
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


class PortableTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.db = self.home / "AppData/Local/wechat-social-assistant/workbuddy/social.db"
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(patch.object(sys, "platform", "win32"))

    def call(self, op, **data):
        with patch("sys.stdin", io.StringIO(json.dumps(data))):
            return bridge.handle([op, "-"])

    def init(self):
        self.call("initialize", confirmed=True, confirmation_text="initialize local storage")

    def test_windows_capture_supported_and_linux_policy_only(self):
        # Windows now supports foreground capture & retention preview just like macOS.
        self.assertTrue(self.call("probe")["capture_supported"])
        self.assertFalse(self.db.exists())
        self.init()
        initial = self.call("watch_status")
        self.assertTrue(initial["capture_supported"])
        self.assertFalse(initial["policy_only"])
        self.assertIsNone(initial["last_capture"])
        self.assertIsNone(initial["last_stored_at"])
        with self.assertRaises(ValueError):
            self.call("watch_config", retention_days=14)
        with self.assertRaises(ValueError):
            self.call("watch_config", confirmed=True, confirmation_text="watch config", hours="25:00-22:00")
        self.assertFalse(watch_service._file(self.db, "policy").exists())
        with patch.object(watch_service, "_start", side_effect=AssertionError):
            self.call("watch_config", confirmed=True, confirmation_text="watch config",
                      hours="09:00-22:00", retention_days=14)
            self.call("watch_pause", confirmed=True, confirmation_text="watch pause", minutes=120)
        result = self.call("watch_status")
        self.assertEqual(result["hours"], "09:00-22:00")
        self.assertEqual(result["retention_days"], 14)
        self.assertEqual(result["interval_seconds"], initial["interval_seconds"])
        self.assertTrue(result["paused"])
        self.assertEqual(result["state"], "stopped")
        self.assertTrue(result["capture_supported"])
        self.assertNotIn("database", result)
        delta = datetime.fromisoformat(result["resume_at"]) - datetime.now().astimezone()
        self.assertAlmostEqual(delta.total_seconds(),7200,delta=10)
        self.call("watch_resume",confirmed=True,confirmation_text="watch resume")
        self.assertFalse(self.call("watch_status")["paused"])

        # Linux remains policy-only.
        with patch.object(sys, "platform", "linux"):
            self.assertFalse(self.call("probe")["capture_supported"])
            self.init()
            linux_status = self.call("watch_status")
            self.assertTrue(linux_status["policy_only"])
            self.assertIsNone(self.call("retention_preview")["eligible"])
            with self.assertRaises(ValueError):
                self.call("watch_start", confirmed=True, confirmation_text="watch start")

    def test_last_visible_watch_record_excludes_manual(self):
        self.init()
        rows=[OCRObservation(t,1,x,y,.08,.02) for t,x,y in
              [("搜索",.05,.96),("张三",.25,.96),("收到",.31,.6)]]
        at="2026-12-20T13:00:00+08:00"
        store.ingest_capture(self.db,raw_text="张三\n收到",observations=rows,
                             captured_at=at,source="workbuddy-watch")
        store.ingest_capture(self.db,raw_text="后来补录的资料",source="manual",contact_hint="李四")
        self.assertEqual(self.call("watch_status")["last_stored_at"],at)

    def test_brief_order_and_feedback_leave_tasks_untouched(self):
        self.init()
        now = datetime.now().astimezone()
        for who, days in [("张三",0),("李四",-1)]:
            store.ingest_capture(self.db,contact_hint=who,source="manual",raw_text="我明天提交报告",
                                 captured_at=(now-timedelta(days=2)).isoformat())
            t=commitments.list_tasks(self.db,status="candidate",query=who)["items"][0]
            commitments.update_task(self.db,task_id=t["id"],revision=0,action="confirm",actor="me",
                due=(now.date()+timedelta(days=days)).isoformat(),confirmed=True,
                confirmation_text=commitments.CONFIRMATION)
        brief=self.call("get_daily_brief")["items"]
        self.assertEqual([i["name"] for i in brief],["李四","张三"])
        tasks=self.call("list_commitments")["items"]
        feedback=self.call("record_brief_feedback",key=brief[0]["key"],action="tomorrow",
                           confirmed=True,confirmation_text=proactive.CONFIRM)
        self.assertEqual(feedback["key"],brief[0]["key"])
        self.assertEqual(feedback["resume_on"],(now.date()+timedelta(days=1)).isoformat())
        self.assertEqual(tasks,self.call("list_commitments")["items"])


class EntryTests(unittest.TestCase):
    def test_host_python_direct_and_wrapper(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d).resolve()
            build(root/"test.zip")
            with zipfile.ZipFile(root/"test.zip") as z:
                z.extractall(root/"expert")
            scripts=root/"expert/skills/wsa-runtime/scripts"
            env=dict(os.environ,HOME=str(root),USERPROFILE=str(root),WSA_PYTHON=sys.executable)
            py=[sys.executable,"-I","-B","-S","-X","utf8",str(scripts/"bridge.py")]
            def run(cmd):
                return json.loads(subprocess.check_output(cmd,cwd=root,env=env))["data"]
            self.assertEqual(run(py+["probe"])["version"],"3.20.3")
            if os.name!="nt":
                self.assertEqual(run(["bash",str(scripts/"run.sh"),"probe"]),run(py+["probe"]))

    def test_windows_lock_adapter_releases_file(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as d:
            db=Path(d).resolve()/"social.db"
            target=watch_service._watch_file(db,"control")
            api=Mock(LK_LOCK=1)
            with patch.object(watch_service,"_watch_file",return_value=target), \
                    patch.dict(sys.modules,msvcrt=api), patch.object(os,"name","nt"):
                with watch_service._control_lock(db):
                    api.locking.assert_called_once()
                    fd,mode,size=api.locking.call_args.args
                    self.assertEqual((mode,size),(1,1))
            with self.assertRaises(OSError):
                os.fstat(fd)
