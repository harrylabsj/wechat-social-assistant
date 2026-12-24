"""Database-scoped controls for foreground WeChat capture, independent of MCP lifetime."""
from __future__ import annotations

from contextlib import closing, contextmanager
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import shutil
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
from threading import Thread

from . import proactive, retention, frame_archive
from .watch_menu import WatchMenu
from .autostart import LABEL, _job, _read_job
from .ocr import CaptureError, capture_screenshot, frontmost_app_status, frontmost_window_id, recognize_crop, direct_ocr as ocr_image
from .settings import MIN_WATCH_INTERVAL_SECONDS, load_settings
from .status import _registered, _watch_file
from .store import EmptyCaptureError, ingest_capture, now_iso

TOOLS = {
    "watch_status": "查看前台微信采集服务状态、策略与本次统计，不读屏。",
    "watch_start": "启动独立的本地前台微信窗口采集服务，不修改登录项。",
    "watch_pause": "暂停采集，可指定暂停分钟数，省略则等待显式恢复。",
    "watch_resume": "恢复已暂停的前台微信采集，继续遵守每日时段。",
    "watch_stop": "停止本次后台服务，不影响下次登录和独立手动任务。",
    "watch_config": "配置间隔、原图保存、原图保留天数、每日时段和简报提示时间，不自动启动服务。",
}
OPTIONS = {
    "interval_seconds": {"type": "integer", "minimum": MIN_WATCH_INTERVAL_SECONDS, "maximum": 86400},
    "keep_images": {"type": "boolean"},
    "save_full_window": {"type": "boolean", "description": "仅在明确同意保存群聊、登录页和侧栏后启用完整前台微信窗口留图。"},
    "retention_days": {"type":"integer", "minimum":0, "maximum":retention.MAX_DAYS,
                       "description":"原图保留天数，默认 7，0 关闭定期清理。保留文字及待办。"},
    "brief_at": {"type":"string","description":"每日菜单栏简报提示，本地 HH:MM，默认 09:00，off 关闭。"},
    "hours": {"type": "string", "description": "本地 HH:MM-HH:MM，可跨午夜；all 为全天"},
}

WECHAT_APPS = ("WeChat", "微信")


def frame_decision(*, app_name="WeChat", is_locked=False, keep_images=True,
                   header_kind="private", sidebar_group=False):
    """Pure capture/OCR gating policy: save image policy separate from body OCR."""
    if is_locked or app_name not in WECHAT_APPS:
        return dict(save_frame=False, body_ocr=False, label="no_frame")
    if header_kind == "private":
        label = "save_frame:right_pane_only" if sidebar_group else "save_frame:private"
        return dict(save_frame=bool(keep_images), body_ocr=True, label=label)
    return dict(save_frame=bool(keep_images), body_ocr=False, label="save_frame:no_body_ocr")


MINUTES = {"type": "integer", "minimum": 1, "maximum": 10080}


def tool_spec(name):
    fields = {}
    required = []
    if name != "watch_status":
        fields = {"confirmed": {"type": "boolean", "enum": [True]},
                  "confirmation_text": {"type": "string", "enum": [name.replace("_", " ")]}}
        required = list(fields)
    if name == "watch_config":
        fields.update(OPTIONS)
    if name == "watch_pause":
        fields["minutes"] = MINUTES
    return {"name": name, "description": TOOLS[name],
            "inputSchema": {"type": "object", "properties": fields, "required": required,
                            "additionalProperties": False},
            "annotations": {"readOnlyHint": not required, "destructiveHint": False}}


def _validate(options):
    for key, value in options.items():
        spec = OPTIONS.get(key, MINUTES)
        if spec["type"] == "integer":
            if type(value) is not int or not spec["minimum"] <= value <= spec["maximum"]:
                raise ValueError(f"无效的 {key}")
        elif key in ("keep_images", "save_full_window") and type(value) is not bool:
            raise ValueError(f"{key} 必须为布尔值")
        elif key == "brief_at" and value != "off":
            if not isinstance(value,str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
                raise ValueError("简报时间须为 HH:MM 或 off。")
        elif key == "hours" and value != "all":
            clock = r"(?:[01]\d|2[0-3]):[0-5]\d"
            if not isinstance(value, str) or not re.fullmatch(f"{clock}-{clock}", value) or value[:5] == value[6:]:
                raise ValueError("请指定 HH:MM-HH:MM 或 all")


def _phase(policy, now):
    until = policy.get("pause_until", 0)
    if until is None or until > now.timestamp():
        return "paused"
    if policy["hours"] != "all":
        start, end = policy["hours"].split("-")
        current = now.strftime("%H:%M")
        active = start <= current < end if start < end else current >= start or current < end
        if not active:
            return "scheduled"
    return "running"


def _file(db, key):
    return _watch_file(db, key).with_suffix(".json")


def _read(db, key):
    path = _file(db, key)
    if path.is_symlink():
        raise ValueError("服务状态文件不能为符号链接")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("服务配置异常")
    return data


def _write(db, key, data):
    path = _file(db, key)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as tmp:
        json.dump(data, tmp)
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


@contextmanager
def _control_lock(db):
    db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = _watch_file(db, "control")
    if path.is_symlink():
        raise ValueError("服务锁文件不能为符号链接")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "r+b") as lock:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _policy(db):
    data = _read(db, "policy")
    if "interval_seconds" not in data:
        data["interval_seconds"] = load_settings(db).watch_interval_seconds
    data.setdefault("keep_images", False)
    data.setdefault("save_full_window", False)
    data.setdefault("retention_days", retention.DEFAULT_DAYS)
    data.setdefault("hours", "all")
    data.setdefault("brief_at", proactive.DEFAULT_TIME)
    _validate({k: data[k] for k in OPTIONS})
    return data


def _live(db):
    if sys.platform == "win32":
        return {}
    info = _read(db, "service")
    pid = info.get("pid")
    if type(pid) is int and pid > 1 and _registered(db, pid):
        return info
    return {}


def login_db():
    job = _read_job(Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist")
    return Path(job["ProgramArguments"][5]) if job else None


def _today(db):
    # Count saved service fragments and distinct conversation labels only.
    # Do not create, migrate or return chat records for a status check.
    if not db.is_file():
        return {"fragments": 0, "conversations": 0}
    try:
        from . import direct
        with closing(direct.connect(db.as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
            conn.execute("pragma trusted_schema=off")
            row = conn.execute("""
                select count(*), count(distinct person_id) from captures
                where source in ('workbuddy-watch','verified:workbuddy-watch')
                  and captured_at like ?
            """, (datetime.now().strftime("%Y-%m-%d") + "%",)).fetchone()
            return {"fragments": row[0], "conversations": row[1]}
    except sqlite3.Error:
        return None


def _last_record(db):
    """Timestamp of the last visible stored watch record, never a manual entry."""
    if not db.is_file():
        return None
    from . import direct
    with closing(direct.connect(db.as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
        conn.execute("pragma query_only=on")
        row = conn.execute("""select captured_at from captures
            where source in ('workbuddy-watch','verified:workbuddy-watch','watch')
            order by julianday(captured_at) desc,id desc limit 1""").fetchone()
        return row[0] if row else None


def status(db):
    policy = _policy(db)
    info = _live(db)
    phase = _phase(policy, datetime.now())
    state = phase if info else "stopped"
    if info and policy.get("stop") == info["session"]:
        state = "stopping"
    until = policy.get("pause_until")
    supported = sys.platform == "darwin"
    return {"state": state, "login_enabled": supported and login_db() == db,
            "capture_supported": supported, "policy_supported": True,
            "policy_only": not supported, "last_capture": info.get("last_capture"),
            "last_result": info.get("last_result"), "last_stored_at": _last_record(db),
            "database": str(db), "today": _today(db),
            "scope": "foreground_wechat_window", "captures_dir": str(db.parent / "captures"),
            "paused": phase == "paused",
            "resume_at": datetime.fromtimestamp(until).astimezone().isoformat() if until else None,
            **{k: policy[k] for k in OPTIONS},
            **{k: info[k] for k in ("pid", "started", "inserted", "duplicates", "unchanged", "filtered",
                                     "saved_frames", "last_saved_at", "ocr_pending",
                                     "errors", "last_filter_reason", "last_filter_at", "skip_reasons") if k in info}}


def _start(db):
    if sys.platform != "darwin":
        raise ValueError("后台采集需要 macOS")
    job = _job(db)
    env = {k: os.environ[k] for k in ("HOME", "USER", "LOGNAME", "TMPDIR", "LANG", "PATH") if k in os.environ}
    env["WSA_INTERACTION_MODE"] = os.environ.get("WSA_INTERACTION_MODE", "workbuddy")
    child = subprocess.Popen(job["ProgramArguments"] + ["--service"], cwd=job["WorkingDirectory"], env=env,
                             start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, umask=0o077)
    for _ in range(100):
        if _live(db).get("pid") == child.pid:
            Thread(target=child.wait, daemon=True).start()
            return
        if child.poll() is not None:
            break
        time.sleep(.05)
    if child.poll() is None:
        child.terminate()
        child.wait(timeout=5)
    raise ValueError("启动失败，请检查是否已有手动 watch、权限或配置错误。")


def control(db, name, arguments):
    db = Path(db).resolve()
    if name not in TOOLS or set(arguments) - tool_spec(name)["inputSchema"]["properties"].keys():
        raise ValueError("未知服务操作或参数。仅可控制绑定资料库的前台微信窗口。")
    if name == "watch_status":
        return status(db)
    options = arguments.copy()
    if options.pop("confirmed", None) is not True or options.pop("confirmation_text", None) != name.replace("_", " "):
        raise ValueError(f"{name} 需要用户明确同意，confirmed=true 和 confirmation_text='{name.replace('_',' ')}'")
    _validate(options)
    if name == "watch_config" and not options:
        raise ValueError("至少指定一项采集设置")
    with _control_lock(db):
        info = _live(db)
        policy = _read(db, "policy")
        if name == "watch_start":
            if not info:
                _start(db)
        elif name == "watch_stop":
            if info:
                policy["stop"] = info["session"]
                _write(db, "policy", policy)
                for _ in range(30):
                    if not _live(db):
                        break
                    time.sleep(.05)
        else:
            if name == "watch_config":
                if options.get("save_full_window") and options.get("keep_images") is not True:
                    raise ValueError("保存完整窗口需同时明确开启 keep_images。")
                if options.get("keep_images") is False:
                    options["save_full_window"] = False
                policy.update(options)
            elif name == "watch_pause":
                policy["pause_until"] = time.time() + options["minutes"] * 60 if options else None
            else:
                policy.pop("pause_until", None)
            _write(db, "policy", policy)
        return status(db)


def _capture_changed(current, previous):
    return any(current.get(k) != previous.get(k) for k in current.keys() | previous.keys() if k != "brief_at")


def _allowed(db, session, policy):
    current = _policy(db)
    return (not _capture_changed(current, policy)
            and current.get("stop") != session
            and _phase(current, datetime.now()) == "running")


def _frame(db, session, policy, previous):
    """Text-only processing does not persist even a transient PNG."""
    if policy["keep_images"]:
        raise ValueError("留图模式应先保存再识别")
    window = frontmost_window_id()
    if not _allowed(db, session, policy):
        return "cancelled", None
    with tempfile.TemporaryDirectory(prefix="wsa-frame-") as folder:
        frame = Path(folder) / "frame.png"
        capture_screenshot(frame, mode="window", backend="auto", window_id=window)
        with frame.open("rb") as handle:
            fingerprint = (window, hashlib.file_digest(handle, "sha256").digest())
        if fingerprint == previous:
            return "unchanged", previous
        if not _allowed(db, session, policy):
            return "cancelled", None
        reasons = []
        text = ocr_image(frame, retain=policy["keep_images"], on_skip=reasons.append)
        if text is None:
            reason = reasons[0] if reasons else "unknown"
            # Retry unreadable screens on the next tick, even if the PNG is unchanged.
            return "filtered:" + reason, fingerprint if reason in ("group","system") else None
        if frontmost_window_id() != window or not _allowed(db, session, policy):
            return "cancelled", None
        result = ingest_capture(db, raw_text=str(text), layout_frame=frame, observations=getattr(text, "observations", None),
                                source="workbuddy-watch", interaction_at=None,
                                perception_connector="macos-window-capture", capture_backend="auto")
        return ("inserted" if result.inserted else "duplicates"), fingerprint


def _save_window(db, session, policy):
    """Archive every authorized foreground sample, independently of the OCR queue."""
    if not policy["keep_images"] or not _allowed(db, session, policy):
        return None
    window = frontmost_window_id()
    with tempfile.TemporaryDirectory(prefix="wsa-frame-") as folder:
        frame = Path(folder) / "frame.png"
        at = datetime.now().astimezone()
        capture_screenshot(frame, mode="window", backend="auto", window_id=window)
        if frontmost_window_id() != window or not _allowed(db, session, policy):
            return None
        header = None
        if not policy["save_full_window"]:
            reasons = []
            header = ocr_image(frame, crop_only=True, on_skip=reasons.append)
            if not header:
                return "filtered:" + (reasons[0] if reasons else "missing_title")
            if not _allowed(db, session, policy):
                return None
        path = frame_archive.save(db, frame, at)
        return path, frame_archive.identity(path), at.isoformat(timespec="seconds"), header


def _recognize_saved(db, session, policy, saved):
    """Process only a verified private conversation from an immutable copy."""
    path, receipt, stamp, header = saved
    if not receipt or not _allowed(db, session, policy):
        return "cancelled"
    with tempfile.TemporaryDirectory(prefix="wsa-ocr-") as folder:
        frame = Path(folder) / "frame.png"
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
            meta = os.fstat(src.fileno())
            if (meta.st_dev, meta.st_ino, meta.st_mtime_ns, meta.st_size) != receipt:
                return "cancelled"
            with frame.open("xb") as dest:
                shutil.copyfileobj(src, dest)
        if frame_archive.identity(path) != receipt:
            return "cancelled"
        reasons = []
        text = (recognize_crop(frame, header) if header else
                ocr_image(frame, retain=False, on_skip=reasons.append))
        if text is None or not str(text).strip():
            return "filtered:" + (reasons[0] if reasons else "empty_body")
        if not _allowed(db, session, policy):
            return "cancelled"
        from .timeline import repeated_capture
        if repeated_capture(db, text, stamp):
            return "duplicates"
        try:
            result = ingest_capture(db, raw_text=str(text), layout_frame=frame, observations=getattr(text, "observations", None),
                                    layout_crop=header[2:] if header else None, source="workbuddy-watch", captured_at=stamp, interaction_at=None,
                                    perception_connector="macos-window-capture", capture_backend="auto")
        except EmptyCaptureError:
            return "filtered:empty_body"
        return "inserted" if result.inserted else "duplicates"


def _report(db, info, log, event):
    result, _, reason = event.partition(":")
    if reason:
        info["last_filter_reason"] = reason
        info["last_filter_at"] = now_iso()
        reasons = dict(info.get("skip_reasons") or {})
        reasons[reason] = int(reasons.get(reason, 0)) + 1
        info["skip_reasons"] = reasons
    if result in {"inserted", "duplicates", "unchanged", "filtered"}:
        info[result] += 1
    if result in {"inserted", "duplicates"}:
        info["last_capture"] = now_iso()
    info["last_result"] = result
    _write(db, "service", info)
    log("capture", result + (" reason=" + reason if reason else ""))


def run(db, log):
    """Caller owns the same exclusive watch_registration as the interactive CLI."""
    db = Path(db).resolve()
    info = dict(pid=os.getpid(), session=secrets.token_hex(16), started=now_iso(),
                saved_frames=0, ocr_pending=0, inserted=0, duplicates=0, unchanged=0, filtered=0, errors=0,
                skip_reasons={}, last_result="starting")
    previous = None
    last_skip_report = 0.0
    last_check = last_frame = float("-inf")
    policy = _policy(db)

    in_workbuddy = os.environ.get("WSA_INTERACTION_MODE","workbuddy") == "workbuddy"
    reminder = None if in_workbuddy else proactive.BriefReminder(db, log)

    def menu_action(name):
        if in_workbuddy:
            return
        if name == "open_brief":
            try:
                reminder.open(menu)
            except OSError as exc:
                log("brief",type(exc).__name__)
            return
        control(db, name, {"confirmed": True, "confirmation_text": name.replace("_", " ")})

    cleanup = retention.DailyCleanup(db, log)
    menu = WatchMenu(menu_action, log, status_only=in_workbuddy)
    _write(db, "service", info)
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wsa-ocr")
    jobs = deque()
    try:
        log("start", "managed foreground WeChat watch")
        while True:
            current = _policy(db)
            if current.get("stop") == info["session"]:
                return 0
            while jobs and jobs[0].done():
                job = jobs.popleft()
                info["ocr_pending"] = len(jobs)
                try:
                    _report(db, info, log, job.result())
                except Exception as exc:
                    info["errors"] += 1
                    info["last_result"] = type(exc).__name__
                    _write(db, "service", info)
                    log("ocr_error", type(exc).__name__)
            cleanup.tick()
            phase = _phase(current, datetime.now())
            if reminder is not None:
                reminder.tick(menu,current["brief_at"],paused=phase=="paused")
            failure = info["last_result"] not in {"starting", "inserted", "duplicates", "unchanged", "filtered", "cancelled"}
            menu.update("error" if failure and phase == "running" else phase)
            now = time.monotonic()
            if _capture_changed(current, policy) or phase != "running":
                previous = None
                last_check = last_frame = float("-inf")
            policy = current
            due = now - last_frame >= policy["interval_seconds"]
            deadline_reached = due and last_frame + policy["interval_seconds"] > last_check
            if phase == "running" and (now - last_check >= 3 or deadline_reached):
                last_check = now
                try:
                    app_name = frontmost_app_status().name
                    if app_name not in WECHAT_APPS:
                        previous = None
                        reason = "screen_locked" if app_name in {"loginwindow", "ScreenSaverEngine", "screensaver"} else "background_app"
                        if now - last_skip_report >= max(3, policy["interval_seconds"]):
                            last_skip_report = now
                            _report(db, info, log, "filtered:" + reason)
                    elif due:
                        last_frame = now
                        if policy["keep_images"]:
                            saved = _save_window(db, info["session"], policy)
                            if isinstance(saved, str):
                                _report(db, info, log, saved)
                            elif saved:
                                info["saved_frames"] += 1
                                info["last_saved_at"] = saved[2]
                                jobs.append(pool.submit(_recognize_saved, db, info["session"], policy, saved))
                                info["ocr_pending"] = len(jobs)
                                _write(db, "service", info)
                                log("snapshot", "saved")
                        else:
                            result, previous = _frame(db, info["session"], policy, previous)
                            _report(db, info, log, result)
                except (CaptureError, EmptyCaptureError, OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
                    previous = None
                    info["errors"] += 1
                    info["last_result"] = type(exc).__name__
                    _write(db, "service", info)
                    log("error", type(exc).__name__)
            delay = last_frame + policy["interval_seconds"] - time.monotonic()
            time.sleep(min(.5, delay) if delay > 0 else .5)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
        if reminder is not None:
            reminder.close()
        menu.close()
        _file(db, "service").unlink(missing_ok=True)
        log("stop", "managed watch stopped")


def main(argv=None):
    """JSON-only local WorkBuddy bridge. The installer pins the database."""
    import argparse
    from . import workbuddy
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("tool", choices=workbuddy.OPERATIONS)
    parser.add_argument("arguments", nargs="?", default="{}")
    args = parser.parse_args(argv)
    try:
        raw = sys.stdin.read(65537) if args.arguments == "-" else args.arguments
        if len(raw)>65536:
            raise ValueError("请求内容过长。")
        arguments = json.loads(raw)
        if not isinstance(arguments, dict):
            raise ValueError("参数必须是 JSON 对象")
        result = workbuddy.call(args.db,args.tool,arguments)
        print(json.dumps({"ok": True, "data": result}, ensure_ascii=False))
        return 0
    except (ValueError, OSError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
        message = str(exc) if isinstance(exc,ValueError) else "本地服务操作失败，请在 WorkBuddy 中查询服务状态。"
        print(json.dumps({"ok": False, "error": message}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
