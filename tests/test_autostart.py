import _env_guard  # noqa: F401

import contextlib
import io
from pathlib import Path
import plistlib
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from wsa import autostart
from wsa.cli import main, build_parser
from wsa.status import watch_registration, watch_process_details


class LoginTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.db = self.home / "Application Support" / "资料 & 测试" / "social.db"
        self.path = self.home / "Library/LaunchAgents" / f"{autostart.LABEL}.plist"
        self.enterContext(patch("wsa.autostart.Path.home", return_value=self.home))
        self.enterContext(patch("wsa.autostart.sys.platform", "darwin"))
        self.run_ctl = self.enterContext(patch("wsa.autostart.subprocess.run"))
        self.run_ctl.return_value.returncode = 113

    def test_explicit_install_next_login_only(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--db", str(self.db), "autostart"]), 0)
            self.assertFalse(self.path.exists())
            self.assertEqual(main(["--db", str(self.db), "autostart", "enable"]), 0)
        job = plistlib.loads(self.path.read_bytes())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertTrue(job["RunAtLoad"])
        self.assertFalse(job["KeepAlive"])
        self.assertEqual(job["LimitLoadToSessionType"], "Aqua")
        args = build_parser().parse_args(job["ProgramArguments"][4:])
        self.assertEqual((args.command, args.mode, args.app), ("watch", "window", ["WeChat", "微信"]))
        self.assertEqual(args.db, self.db)
        self.assertEqual(args.captures_dir, self.db.parent / "captures")
        self.assertIsNone(args.interval)
        self.assertFalse(self.db.exists())
        self.assertEqual(self.run_ctl.call_count, 1)
        self.assertEqual(self.run_ctl.call_args.args[0][1], "print")
        self.assertIn("未重复", autostart.manage(self.db, "enable"))
        self.assertIn("未加载", autostart.manage(self.db, "status"))
        autostart.manage(self.db, "disable")
        self.assertFalse(self.path.exists())
        self.assertIn("未配置", autostart.manage(self.db, "disable"))

    def test_disable_unloads_only_this_agent(self):
        autostart.manage(self.db, "enable")
        self.run_ctl.return_value.returncode = 0
        with self.assertRaises(ValueError):
            autostart.manage(self.home / "other.db", "disable")
        self.assertTrue(self.path.exists())
        autostart.manage(self.db, "disable")
        self.assertEqual(self.run_ctl.call_args.args[0],
                         ["/bin/launchctl", "bootout", f"gui/{autostart.os.getuid()}/{autostart.LABEL}"])
        self.assertFalse(self.path.exists())

    def test_rejects_foreign_files_and_symlinks(self):
        self.path.parent.mkdir(parents=True)
        other = self.home / "unrelated"
        other.write_bytes(plistlib.dumps({"Label": "other"}))
        self.path.symlink_to(other)
        for action in ("enable", "disable"):
            with self.assertRaises(ValueError):
                autostart.manage(self.db, action)
        self.path.unlink()
        self.path.write_bytes(other.read_bytes())
        with self.assertRaises(ValueError):
            autostart.manage(self.db, "enable")
        self.assertEqual(self.path.read_bytes(), other.read_bytes())

    def test_launchctl_error_does_not_install(self):
        self.run_ctl.return_value.returncode = 1
        with self.assertRaises(ValueError):
            autostart.manage(self.db, "enable")
        self.assertFalse(self.path.exists())

    def test_duplicate_watch_blocked_and_released(self):
        with watch_registration(self.db), watch_registration(self.home / "other.db"):
            with patch("wsa.cli._run_watch") as run_watch, contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["--db", str(self.db), "watch"]), 2)
                run_watch.assert_not_called()
        with watch_registration(self.db):
            pass

    def test_status_recognizes_launchd_command_with_spaces(self):
        args = autostart._job(self.db)["ProgramArguments"]
        rows = ["321 " + " ".join(args)]
        self.assertEqual(watch_process_details(process_rows=rows, db_path=self.db, current_pid=1),
                         ((321, self.db),))
