"""Opt-in macOS login item for the current user's foreground WeChat watcher."""

from __future__ import annotations

import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile

LABEL = "com.harrylabsj.wechat-social-assistant.watch"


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
    if sys.platform != "darwin":
        raise ValueError("登录自启仅支持 macOS。")
    path = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    db = db_path.expanduser().resolve()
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
