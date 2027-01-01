"""Database-scoped controls for foreground WeChat capture, independent of MCP lifetime."""
from __future__ import annotations

from contextlib import closing, contextmanager
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import shutil
from datetime import datetime, timedelta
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
from threading import Event, Thread

from . import proactive, retention, frame_archive
from .watch_menu import WatchMenu
from .autostart import LABEL, _job, _read_job, windows_login_db
from .ocr import (
    CaptureError,
    NoVisibleWindowError,
    ScreenPermissionError,
    WindowSwitchedError,
    capture_screenshot,
    frontmost_app_status,
    frontmost_window_id,
    recognize_crop,
    direct_ocr as ocr_image,
)
from .settings import MIN_WATCH_INTERVAL_SECONDS, load_settings
from .status import _registered, _watch_file
from .store import EmptyCaptureError, ingest_capture, now_iso

TOOLS = {
    "watch_status": "查看前台微信采集服务状态、策略与本次统计，不读屏。",
    "watch_start": "启动本机前台微信采集，不修改登录项。群聊好友发言和资料页采集默认分别开启，可能保存微信号、电话和头像。",
    "watch_pause": "暂停采集，可指定暂停分钟数，省略则等待显式恢复。",
    "watch_resume": "恢复已暂停的前台微信采集，继续遵守每日时段。",
    "watch_stop": "停止本次后台服务，不影响下次登录和独立手动任务。",
    "watch_config": "配置间隔、原图保存、原图保留天数、每日时段和简报提示时间，不自动启动服务。",
}
OPTIONS = {
    "interval_seconds": {"type": "integer", "minimum": MIN_WATCH_INTERVAL_SECONDS, "maximum": 86400},
    "keep_images": {"type": "boolean"},
    "save_full_window": {"type": "boolean", "description": "仅在明确同意保存群聊、登录页和侧栏后启用完整前台微信窗口留图。"},
    "capture_friend_cards": {"type": "boolean", "description": "允许本机收录资料卡，含微信号、电话和头像，默认开启，可单独关闭。"},
    "capture_group_friends": {"type": "boolean", "description": "群聊中是否采集本地已有联系人的发言并标记来源群聊（默认开启，可单独关闭）。"},
    "retention_days": {"type":"integer", "minimum":0, "maximum":retention.MAX_DAYS,
                       "description":"原图保留天数，默认 7，0 关闭定期清理。保留文字及待办。"},
    "brief_at": {"type":"string","description":"每日菜单栏简报提示，本地 HH:MM，默认 09:00，off 关闭。"},
    "hours": {"type": "string", "description": "本地 HH:MM-HH:MM，可跨午夜；all 为全天"},
}

WECHAT_APPS = ("WeChat", "微信")
MAX_ERROR_BACKOFF_SECONDS = 300
_CARD_EVENTS = ("card_created", "card_updated", "card_unchanged")
_FRIEND_CARD_FALLBACK_REASONS = frozenset({"missing_divider", "empty_header", "missing_title", "no_wide_match"})


def _try_ingest_friend_card(db, session, policy, frame: Path, *, memo=None, stamp=None, previous_card=None) -> str | None:
    """When a foreground WeChat frame is a contact-profile page, import its right-pane friend card."""
    if not policy.get("capture_friend_cards", True) or not _allowed(db, session, policy):
        return None
    from . import friend_card
    try:
        res = friend_card.import_friend_card(
            db,
            image_file=str(frame), automatic=True,
            still_allowed=lambda: _allowed(db, session, policy),
            confirmed=True,
            confirmation_text=friend_card.IMPORT_CONFIRM,
        )
    except friend_card.GroupPopover as popup:
        if not previous_card or not stamp:
            return None
        prior_session, prior_stamp, context = previous_card
        gap = (datetime.fromisoformat(stamp) - datetime.fromisoformat(prior_stamp)).total_seconds()
        if session != prior_session or not 0 < gap <= min(15, policy["interval_seconds"] + 2):
            return None
        try:
            return friend_card.attach_group_popover(
                db, context, popup, hashlib.sha256(frame.read_bytes()).hexdigest(),
                lambda: _allowed(db, session, policy))
        except friend_card.CardConflict:
            return "filtered:card_conflict"
    except (CaptureError, OSError) as exc:
        raise CaptureError("资料页识别失败", stage="card_ocr", code="card_ocr_failed") from exc
    except friend_card.CardConflict:
        return "filtered:card_conflict"
    except ValueError:
        # A non-profile frame must retain its original skip reason and retry policy.
        return None
    if res.get("cancelled"):
        return "cancelled"
    if res.get("conflict"):
        return "filtered:card_conflict"
    if memo is not None and stamp and res.get("card_id"):
        version = res.get("version") or res.get("card", {}).get("source", {}).get("updated_at")
        if version:
            memo["last_profile"] = session, stamp, (res["card_id"], version)
    if res.get("created"):
        return "card_created"
    return "card_updated" if res.get("updated") else "card_unchanged"


def _profile_overlay(db, session, policy, frame, text):
    """Route profile popups even when the conversation header behind them is valid."""
    if not text or "微信号" not in text:
        return None
    from . import friend_card
    rows = getattr(text,"observations",())
    labels = {friend_card._norm_label(r.text) for r in rows}
    sections = labels & friend_card.SECTION_LABEL_SET
    if not sections.intersection({"朋友资料", "更多信息", "详细资料"}):
        # A clipped popup can lack its title. Require a dedicated account row
        # and profile-specific controls, not a chat mentioning a WeChat ID.
        if not any(re.fullmatch(r"微信号(?:[:：]?[a-zA-Z][a-zA-Z0-9_-]{4,})?", x) for x in labels):
            return None
        controls = labels & {"发消息", "语音聊天", "视频聊天", "朋友权限", "共同群聊",
                             "添加时间", "添加日期", "朋友来源", "添加来源"}
        if len(sections | controls) < 3:
            return None
        if not controls or len(sections) < 3:
            return "filtered:profile_ambiguous"
    elif len(sections) < 3:
        return "filtered:profile_ambiguous"
    try:
        result = friend_card.parse_friend_profile_observations(rows)
    except ValueError:
        # Never treat an ambiguous profile overlay as a private message.
        return "filtered:profile_ambiguous"
    if not result.get("wechat_id") or not policy.get("capture_friend_cards",True):
        return "filtered:profile_skipped"
    return _try_ingest_friend_card(db,session,policy,frame) or "filtered:profile_skipped"


def _try_ingest_group_friends(db, session, policy, frame: Path, stamp: str | None = None) -> str | None:
    """When a foreground WeChat frame is a group chat, capture only known local friends' messages."""
    if not policy.get("capture_group_friends", True) or not _allowed(db, session, policy):
        return None
    from . import group_friends, ocr as _ocr
    known_friends = group_friends.load_known_friends(db)
    if not known_friends:
        return None
    try:
        parsed = _ocr.ocr_group_window(frame)
    except (ValueError, CaptureError, OSError) as exc:
        raise CaptureError("群聊画面识别失败", stage="group_ocr", code="group_ocr_failed") from exc
    if not parsed:
        return None
    group_name, pane_left, body_obs = parsed
    msgs = group_friends.extract_group_friend_messages(
        body_obs, group_name, known_friends, pane_left=pane_left
    )
    if not msgs:
        return None
    if not _allowed(db, session, policy):
        return "cancelled"
    connector = "windows-window-capture" if sys.platform == "win32" else "macos-window-capture"
    res = group_friends.ingest_group_friend_messages(
        db, msgs, captured_at=stamp or now_iso(), connector=connector
    )
    if res["inserted"] > 0 or res["duplicates"] > 0:
        return f"group:{res['inserted']}:{res['duplicates']}"
    return None


def _sanitize_token(value: str | None, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", (value or "").strip()).strip("_")
    return cleaned[:64] or fallback


def _classify_error(exc: BaseException, *, default_stage: str = "capture") -> tuple[str, str]:
    if isinstance(exc, CaptureError):
        stage = _sanitize_token(exc.stage, default_stage)
        reason = _sanitize_token(exc.code, type(exc).__name__)
        return stage, reason
    if isinstance(exc, sqlite3.Error):
        return "storage", _sanitize_token(type(exc).__name__, "sqlite_error")
    if isinstance(exc, EmptyCaptureError):
        return "ocr", "empty_capture"
    return _sanitize_token(default_stage, "capture"), _sanitize_token(type(exc).__name__, "error")


def _error_backoff_seconds(interval_seconds: int, consecutive_errors: int) -> int:
    base = max(int(interval_seconds), 5)
    shift = min(max(int(consecutive_errors) - 1, 0), 6)
    return min(MAX_ERROR_BACKOFF_SECONDS, base * (2 ** shift))


def _record_error(db, info, log, exc, *, stage: str, log_action: str = "error", backoff_seconds: int | None = None):
    err_stage, err_reason = _classify_error(exc, default_stage=stage)
    info["errors"] += 1
    info["consecutive_errors"] = int(info.get("consecutive_errors", 0)) + 1
    info["last_result"] = type(exc).__name__
    info["last_error_stage"] = err_stage
    info["last_error_reason"] = err_reason
    info["last_error_at"] = now_iso()
    info.pop("recovered_at", None)
    pending = info.setdefault("unresolved_stages", {})
    pending[err_stage] = info["last_error_at"]
    info["last_event_at"] = info["last_error_at"]
    if backoff_seconds is not None:
        info["backoff_until"] = datetime.fromtimestamp(time.time() + backoff_seconds).astimezone().isoformat(timespec="seconds")
    _write(db, "service", info)
    extra = f" backoff={backoff_seconds}s" if backoff_seconds is not None else ""
    log(log_action, f"{type(exc).__name__} stage={err_stage} reason={err_reason} consecutive={info['consecutive_errors']}{extra}")


def _mark_recovered(db, info, log, event):
    pending = info.get("unresolved_stages", {})
    if not pending:
        return
    # A saved PNG says nothing about whether recognition or a DB write succeeded.
    if event in {"cancelled", "filtered:background_app", "filtered:screen_locked",
                 "filtered:no_visible_window", "filtered:window_switched"}:
        return
    prev_errors = int(info.get("consecutive_errors", 0))
    # A successful unrelated channel breaks the failure streak, not the outstanding alert.
    if event.startswith("group:") or event in {"inserted", "duplicates", *_CARD_EVENTS}:
        info["consecutive_errors"] = 0
        info["backoff_until"] = None
    for stage in list(pending):
        if stage == "group_ocr" and not event.startswith("group:"):
            continue
        if stage == "card_ocr" and event not in _CARD_EVENTS:
            continue
        if stage == "storage":
            group_write = event.startswith("group:") and not event.startswith("group:0:")
            if not group_write and event not in {"inserted", "card_created", "card_updated"}:
                continue
        if stage == "ocr" and not (event.startswith("group:") or event in {"inserted", "duplicates", *_CARD_EVENTS}):
            continue
        del pending[stage]
        log("recovered", f"after={prev_errors} stage={stage}")
    if pending:
        return
    info["consecutive_errors"] = 0
    info["backoff_until"] = None
    info["recovered_at"] = now_iso()
    _write(db, "service", info)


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
        elif spec["type"] == "boolean" and type(value) is not bool:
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
    data.setdefault("capture_group_friends", True)
    data.setdefault("capture_friend_cards", True)
    data.setdefault("retention_days", retention.DEFAULT_DAYS)
    data.setdefault("hours", "all")
    data.setdefault("brief_at", proactive.DEFAULT_TIME)
    _validate({k: data[k] for k in OPTIONS})
    return data


def _live(db):
    info = _read(db, "service")
    pid = info.get("pid")
    if type(pid) is int and pid > 1 and _registered(db, pid):
        return info
    return {}


def login_db():
    if sys.platform == "win32":
        return windows_login_db()
    job = _read_job(Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist")
    return Path(job["ProgramArguments"][5]) if job else None


def _daily_status(db, info):
    """Read local-day receipts and visible inserts across process restarts."""
    start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    frames = 0
    try:
        if frame_archive.receipts(db).exists():
            with closing(frame_archive._open(db, False)) as ledger:
                frames = ledger.execute("select count(*) from frames where saved>=? and saved<?",
                                        (start.timestamp(), end.timestamp())).fetchone()[0]
    except (OSError, ValueError, sqlite3.Error):
        frames = None
    today = _today(db, start, end) or {"fragments": None, "conversations": None}
    return dict(today, date=start.date().isoformat(), saved_frames=frames,
                inserted=today["fragments"], ocr_pending=info.get("ocr_pending") if info else 0)


def _today(db, start, end):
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
                  and julianday(captured_at)>=julianday(?) and julianday(captured_at)<julianday(?)
            """, (start.astimezone().isoformat(), end.astimezone().isoformat())).fetchone()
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


def _diagnosis(state, info):
    """Summarize this service session without reading screenshots or chat content."""
    result = info.get("last_result")
    if state != "running":
        code = state
    elif info.get("unresolved_stages") or info.get("consecutive_errors", 0):
        code = "error_unconfirmed"
    elif info.get("ocr_pending", 0):
        code = "ocr_pending"
    elif result == "filtered":
        code = info.get("last_filter_reason") or "filtered"
    else:
        code = result or "starting"
    hints = {
        "stopped": "采集服务未运行。",
        "stopping": "采集服务正在停止。",
        "paused": "采集已暂停。",
        "scheduled": "当前不在采集时段内。",
        "starting": "已启动，等待首次检测。",
        "background_app": "微信不在前台，切回微信后自动继续。",
        "screen_locked": "屏幕已锁定，解锁后自动继续。",
        "no_visible_window": "微信窗口不可见，恢复窗口后自动继续。",
        "window_switched": "采集时窗口发生切换，已跳过。",
        "error_unconfirmed": "上次异常后尚未确认恢复，请核对异常阶段和时间。",
        "ocr_pending": "截图已保存，识别尚未完成。",
        "inserted": "最近一次处理有新增文字记录。",
        "duplicates": "最近一次识别到重复内容，没有新增文字。",
        "unchanged": "画面未变化，本次没有重新识别。",
        "card_created": "已新增朋友资料卡。",
        "card_updated": "已补充朋友资料卡。",
        "card_unchanged": "已识别资料卡，无字段变化。",
        "card_conflict": "资料卡身份有冲突或缺少标识，请人工核对。",
        "group": "群聊画面未产生可入库的好友发言，请核对群聊开关和身份匹配。",
        "empty_body": "未识别到可保存的正文。",
    }
    return {
        "code": code, "summary": hints.get(code, "本次未写入，请核对最近的处理结果和跳过原因。"),
        "unresolved_stages": dict(info.get("unresolved_stages", {})),
        "last_event_at": info.get("last_event_at"),
        "last_text_insert_at": info.get("last_text_insert_at"),
        "last_card_write_at": info.get("last_card_write_at"),
        "last_text_source": info.get("last_text_source"),
        "group_inserted": info.get("group_inserted", 0),
        "group_duplicates": info.get("group_duplicates", 0),
        "private_inserted": info.get("private_inserted", 0),
        "private_duplicates": info.get("private_duplicates", 0),
    }


def status(db):
    policy = _policy(db)
    info = _live(db)
    phase = _phase(policy, datetime.now())
    state = phase if info else "stopped"
    if info and policy.get("stop") == info["session"]:
        state = "stopping"
    until = policy.get("pause_until")
    supported = sys.platform in ("darwin", "win32")
    today = _daily_status(db, info)
    return {"state": state, "diagnosis": _diagnosis(state, info),
            "counter_scope": "session" if info else "today",
            **{k: (info.get(k) if info else today[k]) for k in ("saved_frames", "inserted", "ocr_pending")},
            "capture_quality": {
                "ocr_skipped": info.get("ocr_skipped", 0),
                "empty_streak": info.get("empty_streak", 0),
                "last_gap_at": info.get("last_gap_at"),
                "needs_review": bool(info.get("ocr_skipped") or info.get("empty_streak",0) >= 3),
            },
            "login_enabled": supported and login_db() == db,
            "capture_supported": supported, "policy_supported": True,
            "policy_only": not supported, "last_capture": info.get("last_capture"),
            "last_result": info.get("last_result"), "last_stored_at": _last_record(db),
            "database": str(db), "today": today,
            "scope": "foreground_wechat_window",
            "group_friends_enabled": bool(policy["capture_group_friends"]),
            "scope_summary": ("一对一私聊"
                              + ("、已知好友群聊发言" if policy["capture_group_friends"] else "")
                              + ("、朋友资料页（含微信号、电话和头像）" if policy["capture_friend_cards"] else "")),
            **{key: info.get(key, 0) for key in _CARD_EVENTS},
            "captures_dir": str(db.parent / "captures"),
            "paused": phase == "paused",
            "resume_at": datetime.fromtimestamp(until).astimezone().isoformat() if until else None,
            **{k: policy[k] for k in OPTIONS},
            **{k: info[k] for k in ("pid", "started", "duplicates", "unchanged", "filtered",
                                     "last_saved_at",
                                     "errors", "consecutive_errors", "last_error_stage", "last_error_reason",
                                     "last_error_at", "recovered_at", "backoff_until",
                                     "last_filter_reason", "last_filter_at", "skip_reasons") if k in info}}


def _start(db):
    if sys.platform not in ("darwin", "win32"):
        raise ValueError("后台采集需要 macOS 或 Windows")
    job = _job(db)
    cmd = job["ProgramArguments"] + ["--service"]
    if sys.platform == "win32":
        keep = ("SYSTEMROOT", "COMSPEC", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                "TEMP", "TMP", "PATH", "HOME", "USERNAME", "WSA_OCR_LANGUAGE")
        env = {k: os.environ[k] for k in keep if k in os.environ}
        env["WSA_INTERACTION_MODE"] = os.environ.get("WSA_INTERACTION_MODE", "workbuddy")
        flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
        child = subprocess.Popen(cmd, cwd=job["WorkingDirectory"], env=env,
                                 creationflags=flags, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        env = {k: os.environ[k] for k in ("HOME", "USER", "LOGNAME", "TMPDIR", "LANG", "PATH") if k in os.environ}
        env["WSA_INTERACTION_MODE"] = os.environ.get("WSA_INTERACTION_MODE", "workbuddy")
        child = subprocess.Popen(cmd, cwd=job["WorkingDirectory"], env=env,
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
    try:
        window = frontmost_window_id()
    except NoVisibleWindowError:
        return "filtered:no_visible_window", None
    except WindowSwitchedError:
        return "filtered:window_switched", None
    if not _allowed(db, session, policy):
        return "cancelled", None
    with tempfile.TemporaryDirectory(prefix="wsa-frame-") as folder:
        frame = Path(folder) / "frame.png"
        try:
            capture_screenshot(frame, mode="window", backend="auto", window_id=window)
        except NoVisibleWindowError:
            return "filtered:no_visible_window", None
        except WindowSwitchedError:
            return "filtered:window_switched", None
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
            if reason in _FRIEND_CARD_FALLBACK_REASONS:
                card_outcome = _try_ingest_friend_card(db, session, policy, frame)
                if card_outcome is not None:
                    return card_outcome, fingerprint
            elif reason == "group":
                grp_outcome = _try_ingest_group_friends(db, session, policy, frame)
                if grp_outcome is not None:
                    return grp_outcome, fingerprint
            # Retry unreadable screens on the next tick, even if the PNG is unchanged.
            return "filtered:" + reason, fingerprint if reason in ("group","system") else None
        try:
            same_window = frontmost_window_id() == window
        except (NoVisibleWindowError, WindowSwitchedError):
            same_window = False
        if not same_window or not _allowed(db, session, policy):
            return "cancelled", None
        overlay = _profile_overlay(db,session,policy,frame,text)
        if overlay:
            return overlay,fingerprint
        connector = "windows-window-capture" if sys.platform == "win32" else "macos-window-capture"
        result = ingest_capture(db, raw_text=str(text), layout_frame=frame, observations=getattr(text, "observations", None),
                                source="workbuddy-watch", interaction_at=None,
                                perception_connector=connector, capture_backend="auto")
        return ("inserted" if result.inserted else "duplicates"), fingerprint


def _save_window(db, session, policy):
    """Archive every authorized foreground sample, independently of the OCR queue."""
    if not policy["keep_images"] or not _allowed(db, session, policy):
        return None
    try:
        window = frontmost_window_id()
    except NoVisibleWindowError:
        return "filtered:no_visible_window"
    except WindowSwitchedError:
        return "filtered:window_switched"
    with tempfile.TemporaryDirectory(prefix="wsa-frame-") as folder:
        frame = Path(folder) / "frame.png"
        at = datetime.now().astimezone()
        try:
            capture_screenshot(frame, mode="window", backend="auto", window_id=window)
        except NoVisibleWindowError:
            return "filtered:no_visible_window"
        except WindowSwitchedError:
            return "filtered:window_switched"
        if not _allowed(db, session, policy):
            return None
        try:
            current_window = frontmost_window_id()
        except (NoVisibleWindowError, WindowSwitchedError):
            return None
        if current_window != window:
            return None
        header = None
        if not policy["save_full_window"]:
            reasons = []
            header = ocr_image(frame, crop_only=True, on_skip=reasons.append)
            if not header:
                reason = reasons[0] if reasons else "missing_title"
                if reason in _FRIEND_CARD_FALLBACK_REASONS:
                    card_outcome = _try_ingest_friend_card(db, session, policy, frame)
                    if card_outcome is not None:
                        return card_outcome
                elif reason == "group":
                    grp_outcome = _try_ingest_group_friends(db, session, policy, frame, at.isoformat(timespec="seconds"))
                    if grp_outcome is not None:
                        return grp_outcome
                return "filtered:" + reason
            if not _allowed(db, session, policy):
                return None
        path = frame_archive.save(db, frame, at)
        return path, frame_archive.identity(path), at.isoformat(timespec="seconds"), header


def _recognize_saved(db, session, policy, saved, memo=None):
    """Process only a verified private conversation from an immutable copy."""
    path, receipt, stamp, header = saved
    if not receipt or not _allowed(db, session, policy):
        return "cancelled"
    with tempfile.TemporaryDirectory(prefix="wsa-ocr-") as folder:
        frame = Path(folder) / "frame.png"
        open_flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_BINARY", 0)
        )
        with os.fdopen(os.open(path, open_flags), "rb") as src:
            meta = os.fstat(src.fileno())
            if (meta.st_dev, meta.st_ino, meta.st_mtime_ns, meta.st_size) != receipt:
                return "cancelled"
            with frame.open("xb") as dest:
                shutil.copyfileobj(src, dest)
        if frame_archive.identity(path) != receipt:
            return "cancelled"
        previous_card = memo.pop("last_profile", None) if memo is not None else None
        # The single OCR worker owns this state. Never skip archiving or a failed read.
        if memo is not None:
            with frame.open("rb") as handle:
                key = (session, repr(header), hashlib.file_digest(handle,"sha256").digest())
            if memo.get("key")==key and time.monotonic()-memo["checked"] < 60:
                return "unchanged"
            previous = memo.pop("pane",None)
            memo.clear()
        reasons = []
        delta = {}
        if memo is not None and not header and sys.platform=="darwin":
            delta["incremental"] = {"pane":previous}
        text = (recognize_crop(frame, header) if header else
                ocr_image(frame, retain=False, on_skip=reasons.append, **delta))
        if text is None or not str(text).strip():
            reason = reasons[0] if reasons else "empty_body"
            if not header and reason in _FRIEND_CARD_FALLBACK_REASONS:
                card_outcome = _try_ingest_friend_card(
                    db, session, policy, frame, memo=memo, stamp=stamp, previous_card=previous_card)
                if card_outcome is not None:
                    return card_outcome
            elif not header and reason == "group":
                grp_outcome = _try_ingest_group_friends(db, session, policy, frame, stamp)
                if grp_outcome is not None:
                    return grp_outcome
            return "filtered:" + reason
        if not _allowed(db, session, policy):
            return "cancelled"
        overlay = _profile_overlay(db,session,policy,frame,text)
        if overlay:
            return overlay
        from .timeline import repeated_capture
        if repeated_capture(db, text, stamp):
            if memo is not None:
                memo.update(key=key,checked=time.monotonic(),**delta.get("incremental",{}))
            return "duplicates"
        try:
            connector = "windows-window-capture" if sys.platform == "win32" else "macos-window-capture"
            result = ingest_capture(db, raw_text=str(text), layout_frame=frame, observations=getattr(text, "observations", None),
                                    layout_crop=header[2:] if header else None, source="workbuddy-watch", captured_at=stamp, interaction_at=None,
                                    perception_connector=connector, capture_backend="auto")
        except EmptyCaptureError:
            return "filtered:empty_body"
        if memo is not None:
            memo.update(key=key,checked=time.monotonic(),**delta.get("incremental",{}))
        return "inserted" if result.inserted else "duplicates"


def _report(db, info, log, event):
    _mark_recovered(db, info, log, event)
    info["last_event_at"] = now_iso()
    source = "private"
    if event.startswith("group:"):
        _, added, repeated = event.split(":")
        source = "group"
        info["group_inserted"] = info.get("group_inserted", 0) + int(added)
        info["group_duplicates"] = info.get("group_duplicates", 0) + int(repeated)
        event = "inserted" if int(added) else "duplicates"
    elif event in {"inserted", "duplicates"}:
        key = "private_" + event
        info[key] = info.get(key, 0) + 1
    if event == "inserted":
        info["last_text_insert_at"] = info["last_event_at"]
        info["last_text_source"] = source
    if event in {"card_created", "card_updated"}:
        info["last_card_write_at"] = info["last_event_at"]
    result, _, reason = event.partition(":")
    info["empty_streak"] = info.get("empty_streak", 0) + 1 if reason == "empty_body" else 0
    if info["empty_streak"] == 3:
        info["last_gap_at"] = info["last_event_at"]
        log("ocr_gap", "three empty readings, check visible chat and OCR")
    if reason:
        info["last_filter_reason"] = reason
        info["last_filter_at"] = now_iso()
        reasons = dict(info.get("skip_reasons") or {})
        reasons[reason] = int(reasons.get(reason, 0)) + 1
        info["skip_reasons"] = reasons
    if result in _CARD_EVENTS:
        info[result] = info.get(result, 0) + 1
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
                saved_frames=0, ocr_pending=0, inserted=0, duplicates=0, unchanged=0, filtered=0,
                errors=0, consecutive_errors=0, skip_reasons={}, last_result="starting")
    previous = None
    last_skip_report = 0.0
    last_check = last_frame = float("-inf")
    backoff_until = 0.0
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
    memo = {}
    index_dirty = False
    if db.is_file():
        try:
            from . import directory_index
            with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True)) as reader:
                index_dirty = directory_index.large(reader) and directory_index.needs_rebuild(reader)
        except sqlite3.Error as exc:
            log("index_probe",type(exc).__name__)
    next_index = 0.0
    index_job = None
    cancel_index = Event()
    index_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wsa-local-index")
    try:
        log("start", "managed foreground WeChat watch")
        while True:
            try:
                current = _policy(db)
                phase = _phase(current, datetime.now())
            except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
                log("policy_error", type(exc).__name__)
                time.sleep(3)
                continue
            if current.get("stop") == info["session"]:
                return 0
            while jobs and jobs[0].done():
                job = jobs.popleft()
                info["ocr_pending"] = len(jobs)
                try:
                    outcome = job.result()
                    if outcome == "inserted":
                        index_dirty = True
                    _report(db, info, log, outcome)
                except Exception as exc:
                    _record_error(db, info, log, exc, stage="ocr", log_action="ocr_error")
            try:
                if index_job and index_job.done():
                    try:
                        stats = index_job.result()
                        index_dirty |= bool(stats.get("retry"))
                        info["indexed_frames"] = stats.get("indexed",0)
                    except Exception as exc:
                        log("index_retry",type(exc).__name__)
                        index_dirty = True
                    index_job = None
                if index_dirty and not jobs and index_job is None and time.monotonic()>=next_index:
                    from .frame_index import refresh
                    index_job = index_pool.submit(refresh, db, cancel=cancel_index)
                    next_index = time.monotonic()+30
                    index_dirty = False
                cleanup.tick()
                if reminder is not None:
                    reminder.tick(menu, current["brief_at"], paused=phase == "paused")
            except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
                log("maintenance_error", type(exc).__name__)
                time.sleep(3)
                continue
            failure = info["last_result"] not in {"starting", "inserted", "duplicates", "unchanged", "filtered", "cancelled", *_CARD_EVENTS}
            menu.update("error" if failure and phase == "running" else phase)
            now = time.monotonic()
            if _capture_changed(current, policy) or phase != "running":
                memo = {}
                previous = None
                last_check = last_frame = float("-inf")
                backoff_until = 0.0
                if info.get("backoff_until") is not None:
                    info["backoff_until"] = None
                    _write(db, "service", info)
            policy = current
            due = now - last_frame >= policy["interval_seconds"]
            deadline_reached = due and last_frame + policy["interval_seconds"] > last_check
            if phase == "running" and now >= backoff_until and (now - last_check >= 3 or deadline_reached):
                last_check = now
                try:
                    app_name = frontmost_app_status().name
                    if app_name not in WECHAT_APPS:
                        memo = {}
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
                                _mark_recovered(db, info, log, "saved")
                                info["last_event_at"] = now_iso()
                                info["saved_frames"] += 1
                                info["last_saved_at"] = saved[2]
                                if len(jobs) < 8:
                                    jobs.append(pool.submit(_recognize_saved, db, info["session"], policy, saved, memo))
                                else:
                                    info["ocr_skipped"] = info.get("ocr_skipped", 0) + 1
                                    info["last_gap_at"] = saved[2]
                                    log("ocr_backlog", "snapshot saved without OCR")
                                info["ocr_pending"] = len(jobs)
                                _write(db, "service", info)
                                log("snapshot", "saved")
                        else:
                            result, previous = _frame(db, info["session"], policy, previous)
                            if result == "inserted":
                                index_dirty = True
                            _report(db, info, log, result)
                except (CaptureError, EmptyCaptureError, OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
                    previous = None
                    consecutive = int(info.get("consecutive_errors", 0)) + 1
                    backoff = _error_backoff_seconds(policy["interval_seconds"], consecutive)
                    backoff_until = now + backoff
                    _record_error(db, info, log, exc, stage="capture", backoff_seconds=backoff)
            next_wake = max(last_frame + policy["interval_seconds"], backoff_until)
            delay = next_wake - time.monotonic()
            time.sleep(min(.5, delay) if delay > 0 else .5)
    finally:
        cancel_index.set()
        pool.shutdown(wait=True, cancel_futures=True)
        index_pool.shutdown(wait=True, cancel_futures=True)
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
