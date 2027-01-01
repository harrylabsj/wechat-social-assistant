"""WorkBuddy expert adapter. All domain operations use the installed WSA service."""
from pathlib import Path
from contextlib import closing
import hashlib
import json
import os
import re
import sqlite3
import sys

VERSION = "3.20.2"
READ = {
    "secretary", "preview_workspace", "preview_contact_link",
    "open_workbench", "onboarding",
    "query_crm", "get_contact_profile", "list_hidden_contacts", "list_contact_links", "list_crm_suggestions", "preview_crm_changes",
    "daily_followup_digest", "maintenance_due",
    "preview_friend_card", "list_friend_cards", "get_friend_card",
    "watch_status", "get_daily_brief", "get_memory_card", "list_commitments",
    "prepare_followup", "local_model_status", "list_handoffs", "list_drafts",
    "recent_messages", "recent_captures", "retention_preview", "search_messages", "search_contacts", "search_transcripts",
}
WRITE = {
    "save_business_report", "refresh_index", "save_ai_insight",
    "apply_workspace",
    "update_contact_profiles", "set_contact_visibility", "link_contacts", "scan_crm_tasks", "apply_crm_changes", "import_friend_card", "update_friend_card",
    "watch_start", "watch_pause", "watch_resume", "watch_stop", "watch_config",
    "record_brief_feedback", "update_memory_card", "update_commitment", "review_draft",
    "update_handoff", "update_draft", "add_transcript", "feedback",
}


class BindingError(ValueError):
    pass


class UnsupportedOperation(ValueError):
    pass


def locate():
    from wsa import watch_service
    home = Path.home()
    if sys.platform == "darwin":
        app = home / "Library/Application Support/wechat-social-assistant"
    elif sys.platform == "win32":
        app = home / "AppData/Local/wechat-social-assistant"
    else:
        app = home / ".local/share/wechat-social-assistant"
    scripts = home / ".workbuddy/skills/wechat-watch/scripts"
    pointer = scripts / "database"
    db = watch_service.login_db() if sys.platform in ("darwin", "win32") else None
    if pointer.exists() or pointer.is_symlink() or (scripts / "checkout").exists():
        if pointer.is_symlink() or not pointer.is_file():
            raise BindingError("已有技能绑定不完整。")
        pinned = Path(pointer.read_text().strip())
        if db is not None and db != pinned:
            raise BindingError("登录项和原技能绑定冲突。")
        db = pinned
    own = app / "workbuddy/social.db"
    legacy = app / "profiles/workbuddy-default/data/social.db"
    candidates = set(app.glob("data*/social.db"))
    if own.exists():
        candidates.add(own)
    if db is not None:
        if own.exists() and own != db:
            raise BindingError("独立资料库与已有绑定冲突，请核对。")
        if not db.is_file():
            raise BindingError("已绑定的主库不存在。")
    elif len(candidates) > 1:
        raise BindingError("存在多份资料库，请先核对主库。")
    elif candidates:
        db = candidates.pop()
    else:
        if own.resolve() != own or own.is_symlink() or own.parent.exists():
            raise BindingError("本地目录异常或初始化未完成。")
        if legacy.exists():
            if legacy.resolve() != legacy or not legacy.is_file():
                raise BindingError("旧版库位置异常。")
            with closing(sqlite3.connect(legacy.as_uri()+"?mode=ro", uri=True)) as conn:
                conn.execute("pragma trusted_schema=off")
                if conn.execute("select max(version) from schema_migrations").fetchone()[0] not in (5, 6, 7, 8):
                    raise BindingError("旧库版本不支持。")
            return "legacy", own, legacy
        return "needs_init", own, None
    if (not db.is_absolute() or db.resolve() != db or not db.is_file()
            or db.name != "social.db" or db.parent.parent != app
            or not (db == own or db.parent.name.startswith("data"))):
        raise BindingError("主库位置异常，已停止操作。")
    with closing(sqlite3.connect(db.as_uri()+"?mode=ro", uri=True, timeout=3)) as c:
        c.execute("pragma query_only=on")
        c.execute("pragma trusted_schema=off")
        if c.execute("select max(version) from schema_migrations").fetchone()[0] not in (8, 9):
            raise BindingError("主库结构不匹配，未执行升级或写入。")
        tables = {r[0] for r in c.execute("select name from sqlite_master where type='table'")}
        if not {"captures","people","library_documents","commitments","contact_memories"} <= tables:
            raise BindingError("主库尚未就绪，未创建或补写表。")
    return "ready", db, None




def trusted_session_scope(db):
    """Derive session scope only from host-injected session environment, never args.

    WorkBuddy injects WORKBUDDY_CONVERSATION_ID (or WORKBUDDY_SESSION_ID) into its
    conversation worker env. Without a trusted host session context we return None
    so bridge falls back to per-process random scope and refuses cross-process/session
    preview reuse.
    """
    resolved = str(db.resolve())
    for key in ("WORKBUDDY_CONVERSATION_ID", "WORKBUDDY_SESSION_ID", "CODEBUDDY_SESSION_ID", "CLAUDE_SESSION_ID"):
        val = os.environ.get(key, "").strip()
        if val and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", val):
            raw = f"{key}\0{val}\0{resolved}"
            return hashlib.sha256(raw.encode()).hexdigest()
    return None


SETUP = {"initialize": ("needs_init", "initialize local storage"),
         "upgrade-copy": ("legacy", "upgrade private copy")}


def setup(name, data, state, db, legacy):
    from wsa.store import init_db, upgrade_copy
    import tempfile
    required, phrase = SETUP[name]
    if data.get("confirmed") is not True or data != {"confirmed": True, "confirmation_text": phrase}:
        raise ValueError("请先确认本次初始化或副本升级。")
    if state == "ready":
        return {"install_state": state, "created": False}
    if state != required:
        raise ValueError("资料状态发生变化，请重新检查。")
    app = db.parent.parent
    app.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=app) as tmp:
        staging = Path(tmp) / "pending"
        if legacy:
            upgrade_copy(legacy, staging)
        else:
            init_db(staging / "social.db")
        if locate()[0] != state:
            raise BindingError("资料绑定已变化，未覆盖现有资料。")
        staging.rename(db.parent)
    return {"install_state": "ready", "created": True}


def onboarding(state, db):
    """Read only. Return the next conversation step, never a write authorization."""
    from wsa import watch_service, workbuddy

    supported = sys.platform in ("darwin", "win32")
    result = {"install_state": state, "capture_supported": supported}
    if state == "legacy":
        return dict(result, step="review_upgrade")
    if state == "needs_init":
        # Preview the same defaults that watch_status will use after creation.
        policy = watch_service._policy(db)
        return dict(result, step="choose_setup" if supported else "manual_setup",
                    policy={k: policy[k] for k in watch_service.OPTIONS if k != "brief_at"})

    status = workbuddy.call(db, "watch_status", {})
    phase = status["state"]
    if status["paused"] or phase == "paused":
        step = "paused"
    elif not supported:
        step = "manual_only"
    elif phase == "stopped":
        step = "offer_start"
    elif phase in ("scheduled", "stopping"):
        step = phase
    elif phase != "running" or status["diagnosis"]["code"] == "error_unconfirmed":
        step = "check_service"
    elif status.get("last_stored_at"):
        step = "has_records"
    else:
        step = "verify_first_record"
    return dict(result, step=step, status=status)


# A missing store is not an empty query result. No DB handles, sample
# records or inferred totals are created while reporting source availability.
MISSING_SOURCE = "本机尚未建立资料库，无法核实本机记录。请继续核对本次提供的材料；未提供的姓名、日期、原话和数量不能推测，不能自动使用示例。"


def unavailable_view(name, data):
    sections = {
        "get_daily_brief": "今日简报", "list_commitments": "承诺",
        "daily_followup_digest": "跟进事项", "maintenance_due": "关系维护",
    }
    if name == "secretary":
        sections = {"people_search": "候选联系人", "archive_summary": "存量建档统计",
                    "profiles": "联系人画像", "profile_summary": "画像统计",
                    "morning": "今日安排", "brief": "关系简报", "resources": "资源线索"}
        view = data.get("view")
    elif name == "query_crm":
        sections = {"tasks": "待办", "contacts": "联系人"}
        view = data.get("view")
    else:
        view = name
    if view not in sections:
        raise BindingError("尚未初始化，无法读取该项资料。")
    result = dict(install_state="needs_init", available=False, view=view,
                  section=sections[view], total=None, items=[], reason=MISSING_SOURCE)
    if view == "people_search":
        from wsa import people_search
        result["filters"] = people_search.parse(data)
    return result


def handle(argv):
    from wsa import workbuddy
    if not 1 <= len(argv) <= 2:
        raise ValueError("操作参数错误。")
    # Recover only one attached stdin marker on an allowlisted operation.
    if len(argv) == 1 and argv[0].endswith("-") and argv[0][:-1] in READ | WRITE | set(SETUP):
        argv = [argv[0][:-1], "-"]
    name = {"status":"watch_status","doctor":"probe"}.get(argv[0],argv[0])
    if name not in READ | WRITE | set(SETUP) | {"probe","get_reminder"}:
        raise UnsupportedOperation("操作名无效。请核对操作表，操作名和标准输入标记 - 之间应有空格。")
    if len(argv)==2 and argv[1]=="-":
        raw = sys.stdin.read(65537)
        if len(raw)>65536:
            raise ValueError("输入太长。")
        data = json.loads(raw)
    elif len(argv)==1 or (argv[1]=="--json" and argv[0] in {"status","doctor"}):
        data = {}
    else:
        raise ValueError("请通过标准输入提供参数。")
    if not isinstance(data,dict):
        raise ValueError("需要 JSON 对象。")
    if name in {"prepare_followup", "review_draft", "get_contact_profile", "local_model_status"} and data.get("provider","rules")!="rules":
        raise ValueError("请使用 WorkBuddy 默认模型，工具只提供规则和证据。")
    if name=="get_reminder":
        # This operation returns a fixed sentence and does not read any database.
        return workbuddy.call(Path.home(),name,data)
    if name == "link_contacts" and not data.get("preview_ref"):
        raise ValueError("请先用 preview_contact_link 核对双方和影响范围。")
    if name in WRITE and data.get("confirmed") is not True:
        raise ValueError("本次写入尚未确认。")
    if name=="update_handoff" and data.get("action") not in {"return","accept","cancel"}:
        raise ValueError("协作仅限当前对话的内置撰稿与验收。")
    if name=="watch_config" and "brief_at" in data:
        raise ValueError("定时提醒由 WorkBuddy 管理。")
    state, db, legacy = locate()
    if name == "onboarding":
        if data:
            raise ValueError("新手引导只检查当前绑定，不接受参数。")
        return onboarding(state, db)
    if name in SETUP:
        return setup(name, data, state, db, legacy)
    if name=="probe":
        if data:
            raise ValueError("探测不接受自定义参数。")
        schema = None
        caps = []
        if state == "ready":
            import sqlite3 as _sq
            with closing(_sq.connect(db.as_uri()+"?mode=ro", uri=True, timeout=3)) as c:
                schema = int(c.execute("select max(version) from schema_migrations").fetchone()[0])
            from wsa import crm22 as _crm22
            with closing(_sq.connect(db.as_uri()+"?mode=ro", uri=True, timeout=3)) as c:
                caps = _crm22.capabilities(c)
        return {**({"read_guidance": MISSING_SOURCE} if state == "needs_init" else {}),
                "install_state":state,"version":VERSION,"schema":schema,"upgrade_required":schema == 8,
                "capabilities":caps,"channel":"workbuddy","shared_database":state=="ready" and db.parent.name!="workbuddy",
                "capture_supported":sys.platform in ("darwin", "win32"),
                "policy_supported":True, "platform":sys.platform}
    if state == "needs_init" and name in READ:
        return unavailable_view(name, data)
    if state != "ready":
        raise BindingError("尚未初始化，请先检查资料状态。")
    if name == "open_workbench":
        if data:
            raise ValueError("工作台按本机绑定打开，不接收参数。")
        import desk
        return desk.launch(db)
    if sys.platform not in ("darwin", "win32") and name == "retention_preview":
        if data:
            raise ValueError("仅允许预览当前清理策略。")
        return {"days": workbuddy.call(db, "watch_status", {})["retention_days"],
                "policy_only": True, "eligible": None, "bytes": None, "removed": 0,
                "note": "本机不运行自动截图清理，无法核实待清理数量。"}
    if sys.platform not in ("darwin", "win32") and name in ("watch_start", "watch_stop"):
        raise UnsupportedOperation("本机不支持前台采集进程。可查 watch_status、保存本机策略或整理用户提供的文字。")
    if name == "update_handoff":
        visible = handle(["list_handoffs"])["items"]
        if not any(job["id"] == data.get("job_id") for job in visible):
            raise ValueError("请先核对当前对话可见的撰稿任务。")
    scope = trusted_session_scope(db)
    scope_token = workbuddy.SESSION_SCOPE.set(scope) if scope is not None else None
    try:
        result = workbuddy.call(db,name,data)
    finally:
        if scope_token is not None:
            workbuddy.SESSION_SCOPE.reset(scope_token)
    if name=="list_handoffs":
        result["items"]=[j for j in result["items"] if j["requester"]=="workbuddy" and j["assignee"]==workbuddy.WRITER]
    return result


def respond(argv):
    from wsa.store import DatabaseMigrationError
    try:
        return {"ok": True, "data": handle(argv)}
    except DatabaseMigrationError:
        code, message = "UPGRADE_REQUIRED", "当前资料库版本需要升级，请先备份并升级副本。"
    except BindingError as exc:
        code, message = "BINDING_ERROR", str(exc)
    except UnsupportedOperation as exc:
        code, message = "UNKNOWN_OPERATION", str(exc)
    except json.JSONDecodeError:
        code, message = "INVALID_ARGUMENT", "标准输入需要合法的 JSON 对象。"
    except ValueError as exc:
        code_name = getattr(exc, "code", None)
        if code_name in ("INVALID", "CONFIRM_REQUIRED", "STALE", "PREVIEW_EXPIRED", "NOT_VISIBLE", "FORBIDDEN", "BUSY", "UNAVAILABLE", "MODEL_FALLBACK"):
            return {"ok": False, "code": code_name, "error": str(exc) if isinstance(exc, ValueError) and str(exc) else "本次变更未写入。",
                    "written": 0}
        return {"ok": False, "code": "INVALID_ARGUMENT", "error": str(exc)}
    except PermissionError:
        code, message = "PERMISSION_DENIED", "系统拒绝访问所需文件，请检查本机访问权限。"
    except sqlite3.Error as exc:
        if getattr(exc, "sqlite_errorname", "") in {"SQLITE_AUTH", "SQLITE_PERM", "SQLITE_READONLY"}:
            code, message = "PERMISSION_DENIED", "资料库拒绝本次访问，请检查访问权限。"
        else:
            code, message = "DATABASE_ERROR", "无法完成资料库操作，请检查文件状态或稍后重试。"
    except (TypeError, RecursionError):
        code = "INVALID_ARGUMENT"
        message = "请检查输入参数和类型。"
    except (OSError, ImportError, RuntimeError):
        code, message = "SERVICE_UNAVAILABLE", "本机服务暂不可用，未切换到其他资料库。"
    except Exception:
        code, message = "SERVICE_UNAVAILABLE", "本机服务暂不可用，未切换到其他资料库。"
    return {"ok": False, "code": code, "error": message}


if __name__ == "__main__":
    # The direct host-Python entry and the shell wrappers use the same protocol.
    os.environ["WSA_INTERACTION_MODE"] = "workbuddy"
    os.environ["WSA_EXTRACT_PROVIDER"] = "rules"
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    runtime = Path(__file__).resolve().parent / "runtime"
    if sys.version_info < (3, 11) or not (runtime/"wsa/__init__.py").is_file():
        response = {"ok": False, "code": "RUNTIME_MISSING", "error": "请检查 Python 3.11+ 和专家包完整性。"}
    else:
        sys.path.insert(0, str(runtime))
        sys.path.insert(1, str(runtime.parent))
        if sys.argv[1:] == ["--desk-service"]:
            import desk
            state, db, _ = locate()
            if state != "ready":
                sys.exit(2)
            desk.serve(db)
            sys.exit(0)
        response = respond(sys.argv[1:])
    print(json.dumps(response, ensure_ascii=False))
    sys.exit(0 if response["ok"] else 2)
