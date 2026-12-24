"""Exercise foreground checks and retries without reading a real screen."""
import _env_guard  # noqa: F401

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from wsa import watch_service as watch
from wsa.ocr import NoVisibleWindowError, ScreenPermissionError, WindowSwitchedError


class WatchWindowRegression(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())).resolve() / "social.db"
        self.policy = dict(watch._policy(self.db), keep_images=True, save_full_window=True,
                           interval_seconds=5, brief_at="off")
        self.enterContext(patch.object(watch, "_policy", return_value=self.policy))
        self.enterContext(patch.object(watch, "WatchMenu"))
        self.enterContext(patch.object(watch.retention, "DailyCleanup"))
        self.log = Mock()
        self.snapshots = []

        def record(db, key, value):
            if key == "service":
                self.snapshots.append(deepcopy(value))

        self.enterContext(patch.object(watch, "_write", side_effect=record))

    def run_ticks(self, ticks, names=None):
        self.clock = 0
        front = self.enterContext(patch.object(watch, "frontmost_app_status"))
        if names:
            front.side_effect = [SimpleNamespace(name=name) for name in names]
        else:
            front.return_value.name = "WeChat"
        self.enterContext(patch.object(watch.time, "monotonic", side_effect=lambda: 1000 + self.clock))

        def advance(_):
            self.clock += 5
            if self.clock >= ticks * 5:
                raise KeyboardInterrupt

        with patch.object(watch.time, "sleep", side_effect=advance):
            with self.assertRaises(KeyboardInterrupt):
                watch.run(self.db, self.log)
        return self.snapshots[-1]

    def test_repeated_foreground_without_window_then_switch_and_recover(self):
        checks = [NoVisibleWindowError()] * 647 + [WindowSwitchedError(), 42, 42]

        def take(path, **kwargs):
            self.assertEqual(self.clock, 648 * 5)
            path.write_bytes(b"synthetic")

        with patch.object(watch, "frontmost_window_id", side_effect=checks), \
             patch.object(watch, "capture_screenshot", side_effect=take) as capture, \
             patch.object(watch, "_recognize_saved", return_value="duplicates") as recognize:
            final = self.run_ticks(649)
        capture.assert_called_once()
        recognize.assert_called_once()
        self.assertEqual(final["skip_reasons"], {"no_visible_window": 647, "window_switched": 1})
        self.assertEqual((final["errors"], final["filtered"], final["saved_frames"]), (0, 648, 1))
        self.assertFalse(any("last_error_at" in row for row in self.snapshots))
        self.assertEqual(len(list((self.db.parent / "captures").glob("*.png"))), 1)

    def test_lock_background_invisible_and_switched_are_distinct(self):
        with patch.object(watch, "frontmost_window_id", side_effect=[NoVisibleWindowError(), 1]), \
             patch.object(watch, "capture_screenshot", side_effect=WindowSwitchedError()), \
             patch.object(watch.frame_archive, "save") as save:
            final = self.run_ticks(4, ["loginwindow", "Finder", "微信", "WeChat"])
        save.assert_not_called()
        self.assertEqual(final["skip_reasons"], dict(screen_locked=1, background_app=1,
                                                     no_visible_window=1, window_switched=1))
        self.assertEqual(final["errors"], 0)

    def test_permission_backoff_caps_then_recovers_once(self):
        attempts = []

        def sample(*args):
            attempts.append(self.clock)
            if len(attempts) <= 8:
                raise ScreenPermissionError("synthetic sensitive detail")
            return "filtered:group"

        with patch.object(watch, "_save_window", side_effect=sample):
            final = self.run_ticks(185)
        self.assertEqual(attempts, [0, 5, 15, 35, 75, 155, 315, 615, 915, 920])
        self.assertEqual(final["errors"], 8)
        self.assertEqual(final["consecutive_errors"], 0)
        self.assertIsNone(final["backoff_until"])
        self.assertTrue(final["recovered_at"])
        self.assertEqual(final["last_error_reason"], "screen_permission_denied")
        self.assertEqual(sum(c.args[0] == "recovered" for c in self.log.call_args_list), 1)
        self.assertNotIn("synthetic sensitive detail", str(self.log.call_args_list))
        self.assertNotIn("synthetic sensitive detail", str(self.snapshots))

    def test_invisible_window_does_not_claim_permission_recovery(self):
        with patch.object(watch, "_save_window", side_effect=[
                ScreenPermissionError(), "filtered:no_visible_window", "filtered:window_switched"]):
            final = self.run_ticks(3)
        self.assertEqual(final["errors"], 1)
        self.assertEqual(final["consecutive_errors"], 1)
        self.assertNotIn("recovered_at", final)
        self.assertFalse(any(c.args[0] == "recovered" for c in self.log.call_args_list))

    def test_switch_after_frame_discards_before_archiving(self):
        for result in (43, WindowSwitchedError(), NoVisibleWindowError()):
            with self.subTest(result=result), \
                 patch.object(watch, "frontmost_window_id", side_effect=[42, result]), \
                 patch.object(watch, "capture_screenshot"), \
                 patch.object(watch.frame_archive, "save") as save:
                self.assertIsNone(watch._save_window(self.db, "test", self.policy))
                save.assert_not_called()
