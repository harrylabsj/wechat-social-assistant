"""Best-effort menu bar status and controls for a single managed watcher."""
from pathlib import Path
import subprocess
import sys
from threading import Thread, Event

from .ocr import BINARY_ROOT, CaptureError, _compile_swift, _needs_build


class WatchMenu:
    def __init__(self, on_command, log, *, status_only=False):
        self.status_only = status_only
        self.on_command = on_command
        self.log = log
        self.closed = Event()
        self.phase = "starting"
        self.count = 0
        self.process = None
        if sys.platform == "darwin":
            Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        source = Path(__file__).parent / "native" / "macos_watch_menu.swift"
        binary = BINARY_ROOT / "macos_watch_menu_v20"
        try:
            if _needs_build(source, binary):
                _compile_swift(source, binary)
            if self.closed.is_set():
                return
            args = [str(binary)] + (["--status-only"] if self.status_only else [])
            with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True) as proc:
                self.process = proc
                if self.closed.is_set():
                    return
                self._send()
                for line in proc.stdout:
                    command = line.strip()
                    if self.closed.is_set():
                        break
                    if not self.status_only and command in {"watch_pause", "watch_resume", "watch_stop", "open_brief"}:
                        self.on_command(command)
        except (OSError, CaptureError, ValueError, subprocess.SubprocessError):
            self.log("error", "menu unavailable")
        finally:
            self.process = None

    def _send(self):
        proc = self.process
        if proc and not self.closed.is_set():
            try:
                print(f"{self.phase} {self.count}", file=proc.stdin, flush=True)
            except (OSError, ValueError):
                pass

    def update(self, phase):
        if self.phase != phase:
            self.phase = phase
            self._send()

    def badge(self, count):
        if self.count != count:
            self.count = count
            self._send()

    def close(self):
        self.closed.set()
        proc = self.process
        if proc:
            try:
                proc.stdin.close()
            except OSError:
                pass
