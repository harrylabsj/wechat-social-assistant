"""Opt-in macOS / Windows login item for the current user's foreground WeChat watcher."""

from __future__ import annotations

import os
from pathlib import Path
import plistlib
import shlex
import subprocess
import sys
import tempfile

LABEL = "com.harrylabsj.wechat-social-assistant.watch"
WIN_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
WIN_RUN_NAME = "WeChatSocialAssistantWatch"


def _windows_python() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == "python.exe":
        pythonw = exe.with_name("pythonw.exe")
        if pythonw.is_file():
            return str(pythonw)
    return str(exe)


def _windows_command(db: Path) -> str:
    pkg_root = str(Path(__file__).resolve().parents[1])
    bootstrap = f"import sys; sys.path.insert(0, {pkg_root!r}); from wsa.cli import main; main()"
    args = [
        _windows_python(), "-E", "-c", bootstrap, "--db", str(db),
        "watch", "--mode", "window", "--captures-dir", str(db.parent / "captures"), "--service",
    ]
    return subprocess.list2cmdline(args)


def _read_windows_run() -> str | None:
    if sys.platform != "win32":
        return None
    try:
        import winreg
    except ImportError:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY, 0, winreg.KEY_READ) as key:
            value, _ = winreg.QueryValueEx(key, WIN_RUN_NAME)
            return str(value) if value else None
    except FileNotFoundError:
        return None


def windows_login_db() -> Path | None:
    cmd = _read_windows_run()
    if not cmd:
        return None
    try:
        tokens = shlex.split(cmd, posix=False)
    except ValueError:
        return None
    cleaned = [t.strip('"') for t in tokens]
    for idx, token in enumerate(cleaned):
        if token == "--db" and idx + 1 < len(cleaned):
            return Path(cleaned[idx + 1])
    return None


def _manage_windows(db: Path, action: str) -> str:
    import winreg

    existing = _read_windows_run()
    existing_db = windows_login_db()
    if action == "status":
        if existing is None:
            return "登录自启未配置。"
        return (f"登录自启已配置（Windows 当前用户启动项）。运行状态请用 status 查看。"
                f"\n数据库：{existing_db or '未知'}\n截图目录：{(existing_db.parent / 'captures') if existing_db else '未知'}")
    if existing_db and existing_db.resolve() != db:
        raise ValueError("登录项属于其他资料库，请用 autostart status 查看后指定原库。")
    if action == "disable":
        if existing is None:
            return "登录自启未配置。"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            try:
                winreg.DeleteValue(key, WIN_RUN_NAME)
            except FileNotFoundError:
                pass
        return "已关闭 Windows 登录自启，手动启动的 watch 不受影响。"
    if action != "enable":
        raise ValueError("未知的自启操作。")
    cmd = _windows_command(db)
    if existing == cmd:
        return "登录自启已配置，未重复启动。"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY) as key:
        winreg.SetValueEx(key, WIN_RUN_NAME, 0, winreg.REG_SZ, cmd)
    return (f"已配置下次登录 Windows 时自动采集前台微信窗口，本次不启动。\n数据库：{db}"
            f"\n截图目录：{db.parent / 'captures'}")


def _job(db: Path) -> dict:
    # Keep the venv executable path (resolving its symlink loses the venv).
    # launchd has no shell profile. Pin the module directory and database.
    return {
        "Label": LABEL,
        "ProgramArguments": [
            sys.executable, "-E", "-m", "wsa.cli", "--db", str(db),
            "watch", "--mode", "window", "--captures-dir", str(db.parent / "captures"),
        ],
        "WorkingDirectory": str(Path(__file__).resolve().parents[1]),
        "LimitLoadToSessionType": "Aqua",
        "RunAtLoad": True,
        "KeepAlive": False,
        "Umask": 0o077,
    }


def _launchctl(action: str) -> bool:
    target = f"gui/{os.getuid()}/{LABEL}"
    result = subprocess.run(
        ["/bin/launchctl", action, target], capture_output=True, text=True, timeout=10,
    )
    if result.returncode == 113:  # No such service in this login session.
        return False
    if result.returncode:
        raise ValueError(f"launchctl {action} 失败：{result.stderr.strip()}")
    return True


def _read_job(path: Path) -> dict | None:
    if path.is_symlink():
        raise ValueError("登录项是符号链接，拒绝修改。")
    if not path.exists():
        return None
    try:
        job = plistlib.loads(path.read_bytes())
    except (plistlib.InvalidFileException, ValueError) as exc:
        raise ValueError("登录项格式异常，未改动。") from exc
    args = job.get("ProgramArguments") if isinstance(job, dict) else None
    if (not isinstance(args, list) or len(args) != 11 or job.get("Label") != LABEL
            or args[1:5] != ["-E", "-m", "wsa.cli", "--db"]
            or args[6:10] != ["watch", "--mode", "window", "--captures-dir"]):
        raise ValueError("发现同名的其他登录项，未改动。")
    return job


def manage(db_path: Path, action: str) -> str:
    db = db_path.expanduser().resolve()
    if sys.platform == "win32":
        return _manage_windows(db, action)
    if sys.platform != "darwin":
        raise ValueError("登录自启仅支持 macOS 与 Windows。")
    path = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    existing = _read_job(path)
    if action == "status":
        if existing is None:
            return "登录自启未配置。"
        args = existing["ProgramArguments"]
        loaded = "已加载" if _launchctl("print") else "未加载"
        return (f"登录自启已配置，本次登录{loaded}。运行状态请用 status 查看。"
                f"\n数据库：{args[5]}\n截图目录：{args[10]}\n登录项：{path}")
    if existing and existing["ProgramArguments"][5] != str(db):
        raise ValueError("登录项属于其他资料库，请用 autostart status 查看后指定原库。")
    if action == "disable":
        if existing is None:
            return "登录自启未配置。"
        if _launchctl("print"):
            _launchctl("bootout")
        path.unlink()
        return "已关闭登录自启并卸载对应任务，手动启动的 watch 不受影响。"
    if action != "enable":
        raise ValueError("未知的自启操作。")
    job = _job(db)
    if existing == job:
        return "登录自启已配置，未重复启动。"
    if existing or _launchctl("print"):
        raise ValueError("已有不同配置或同名任务，请检查后先关闭原登录项。")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Publish a complete owner-only file without overwriting a concurrent install.
    with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
        plistlib.dump(job, tmp)
        tmp.flush()
        os.link(tmp.name, path)
    return (f"已配置下次登录时自动采集前台微信窗口，本次不启动。\n数据库：{db}"
            f"\n截图目录：{db.parent / 'captures'}\n登录项：{path}")
