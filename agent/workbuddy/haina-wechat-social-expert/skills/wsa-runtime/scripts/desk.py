"""Read-only WorkBuddy workspace, scoped to the expert's existing private directory."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

HERE = Path(__file__).resolve().parent
IDLE = 3600


class Desk(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, db, port=0):
        self.db = db
        self.key = secrets.token_urlsafe(24)
        self.last = time.monotonic()
        self.names = {}
        self.lock = threading.Lock()
        self.dir_cache = None
        self.person_cache = {}
        self.identifier = secrets.token_hex(16)
        self.html = (HERE / "desk.html").read_text(encoding="utf-8")
        try:
            super().__init__(("127.0.0.1", port), Handler)
        except OSError:
            if not port:
                raise
            super().__init__(("127.0.0.1", 0), Handler)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_port}/contacts"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def send(self, status, data, html=False):
        body = (data if html else json.dumps(data, ensure_ascii=False)).encode()
        self.send_response(status)
        self.send_header("Content-Type", ("text/html" if html else "application/json")+"; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         f"default-src 'none'; script-src 'nonce-{self.server.key}'; style-src 'nonce-{self.server.key}'; "
                         "connect-src 'self'; img-src data:; frame-ancestors 'none'; form-action 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)

    def reject(self):
        self.send(405, {"error":"工作台只读，请在对话中修改。"})

    do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = reject

    def do_GET(self):
        from wsa.contact_directory import read_directory
        from wsa import care, profile_advisor
        srv = self.server
        host = f"127.0.0.1:{srv.server_port}"
        if self.headers.get_all("Host") != [host] or self.headers.get("Origin", "http://"+host) != "http://"+host:
            return self.send(403, {})
        if self.path == "/contacts":
            srv.last = time.monotonic()
            return self.send(200, srv.html.replace("__NONCE__", srv.key), True)
        if self.path == "/ready":
            return self.send(200, {"id":srv.identifier})
        if (self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
                or not secrets.compare_digest(self.headers.get("X-WSA-Desk","").encode(),srv.key.encode())):
            return self.send(403, {})
        try:
            if not Path(srv.db).is_file():
                return self.send(503, {"code": "unbound", "error": "专家尚未绑定可用资料库，请在对话中检查绑定。"})
            try:
                with closing(sqlite3.connect(Path(srv.db).as_uri() + "?mode=ro", uri=True)) as meta_c:
                    ver_row = meta_c.execute("select max(version) from schema_migrations").fetchone()
                    schema_ver = int(ver_row[0] or 0) if ver_row else 0
            except sqlite3.Error:
                return self.send(503, {"code": "read_failed", "error": "无法读取资料库结构，请检查数据库状态。"})
            if schema_ver > 9 or schema_ver < 6:
                return self.send(503, {"code": "version_too_old", "error": "资料库版本与当前工作台不兼容，请在对话中处理升级。"})
            db_path = Path(srv.db)
            wal_path = Path(str(db_path) + "-wal")
            st_db = db_path.stat()
            st_wal = wal_path.stat() if wal_path.is_file() else None
            clock = datetime.now().astimezone()
            db_sig = (int(clock.timestamp() // 60), st_db.st_mtime_ns, st_db.st_size, st_wal.st_mtime_ns if st_wal else 0, st_wal.st_size if st_wal else 0)
            if self.path == "/insights":
                from urllib.parse import unquote
                from wsa import secretary
                from wsa.privacy import redact_payload
                raw = self.headers.get("X-WSA-Query", "")
                if len(raw)>4096:
                    return self.send(400,{"error":"查询条件太长。"})
                try:
                    args=json.loads(unquote(raw))
                    if not isinstance(args,dict):
                        raise ValueError("请核对查询条件。")
                    result=redact_payload(secretary.query(srv.db,args,now=clock))
                except ValueError as err:
                    return self.send(400,{"error":str(err)[:120]})
            elif self.path == "/directory":
                with srv.lock:
                    cached = srv.dir_cache if srv.dir_cache and srv.dir_cache[0] == db_sig else None
                if cached is not None:
                    result = cached[1]
                else:
                    data = read_directory(srv.db, maintenance_at=clock)
                    crm = data["crm"]
                    # The landing page has no private transcript, note or evidence payload.
                    with srv.lock:
                        existing = {name: ref for ref, name in srv.names.items()}
                        names = {}
                        for card in crm["contacts"]:
                            ref = existing.get(card["name"]) or secrets.token_hex(12)
                            names[ref] = card["name"]
                            card["ref"] = ref
                            card["person_ref"] = profile_advisor.person_ref(card["name"])
                            plan = card["maintenance"]
                            card["maintenance"] = care.public(plan)
                            stamp = plan.get("last_contact_at")
                            if stamp:
                                card["maintenance"]["last_day"] = stamp[:10]
                                card["maintenance"]["estimated"] = plan["time_is_estimated"]
                            for field in ("timeline","notes","tasks","next_action","context","next_followup","profile_candidates","alias_candidates","portrait"):
                                card.pop(field,None)
                        for task in crm["tasks"]:
                            task.pop("evidence",None)
                            if task.get("lifecycle_hint"):
                                task["lifecycle_hint"] = {k: task["lifecycle_hint"][k] for k in
                                                          ("action", "label", "proposed_due")}
                        srv.names = names
                        result = dict(crm=crm, generated_at=data["generated_at"],
                                      capabilities=data.get("capabilities", []), state="ready" if (crm["contacts"] or crm.get("friend_cards")) else "no_data")
                        srv.dir_cache = (db_sig, result)
                        srv.person_cache.clear()
            elif self.path.startswith("/person/"):
                ref = self.path[8:]
                with srv.lock:
                    person_name = srv.names.get(ref)
                    cached_p = srv.person_cache.get(person_name) if person_name else None
                if not person_name:
                    return self.send(404, {"code": "no_match", "error": "未找到请求的内容。"})
                if cached_p and cached_p[0] == db_sig:
                    result = cached_p[1]
                else:
                    result = read_directory(srv.db, name=person_name, portrait_provider="rules", maintenance_at=clock)
                    if not result.get("contact"):
                        return self.send(404, {"code": "no_match", "error": "该联系人当前不可访问。"})
                    # Match the insight tab without sending the directory to a model.
                    from wsa import governance, opportunities, profile_signals
                    card = result["contact"]
                    with closing(sqlite3.connect(db_path.as_uri()+"?mode=ro", uri=True)) as conn:
                        conn.row_factory = sqlite3.Row
                        history = governance.ledger(conn)
                    card["insight"] = profile_signals.insight(
                        card, card["portrait"]["signals"], opportunities.discover([card], history))
                    with srv.lock:
                        if len(srv.person_cache) >= 64:
                            srv.person_cache.clear()
                        srv.person_cache[person_name] = (db_sig, result)
            else:
                return self.send(404, {"code": "no_match", "error": "未找到请求的内容。"})
            srv.last = time.monotonic()
            self.send(200,result)
        except PermissionError:
            return self.send(403, {"code": "forbidden", "error": "系统拒绝读取资料库，请检查文件权限。"})
        except (ValueError, OSError, sqlite3.Error, RuntimeError):
            return self.send(503, {"code": "read_failed", "error": "读取失败，请在对话中检查微信助手绑定。"})


def _running(state):
    try:
        obj=json.loads(state.read_text())
        port=obj["port"]
        if type(port) is not int or not 1024<=port<=65535:
            return None
        client=http.client.HTTPConnection("127.0.0.1",port,timeout=1)
        try:
            client.request("GET","/ready")
            response=client.getresponse()
            if response.status==200 and json.loads(response.read(512))["id"]==obj["id"]:
                return f"http://127.0.0.1:{port}/contacts"
        finally:
            client.close()
    except (KeyError, TypeError, ValueError, OSError, http.client.HTTPException):
        return None


def state_path(db):
    import hashlib
    key=hashlib.sha256(str(HERE).encode()+(HERE/"desk.html").read_bytes()
                       +Path(__file__).read_bytes()+str(db).encode()).hexdigest()[:16]
    state=db.parent/f".desk-{key}.json"
    return state


def launch(db):
    state = state_path(db)
    if state.is_symlink():
        raise ValueError("工作台状态文件异常。")
    url=_running(state)
    if not url:
        opts = ({"creationflags":subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
                if os.name=="nt" else {"start_new_session":True})
        process=subprocess.Popen([sys.executable,"-I","-B","-S",str(HERE/"bridge.py"),"--desk-service"],
                                 stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                 cwd=HERE,**opts)
        for _ in range(80):
            time.sleep(.1)
            url=_running(state)
            if url or process.poll() is not None:
                break
        if not url:
            raise RuntimeError("工作台未就绪。")
    return dict(url=url,read_only=True,idle_minutes=IDLE//60)


def serve(db):
    import hashlib
    os.umask(0o077)
    key=hashlib.sha256(str(HERE).encode()+(HERE/"desk.html").read_bytes()
                       +Path(__file__).read_bytes()+str(db).encode()).hexdigest()[:16]
    state=db.parent/f".desk-{key}.json"
    try:
        preferred = int(os.environ.get("WSA_DESK_PORT") or "62040")
    except ValueError:
        preferred = 62040
    if not 1024 <= preferred <= 65535:
        preferred = 0
    with Desk(db, port=preferred) as srv:
        srv.timeout=2
        with tempfile.NamedTemporaryFile(dir=db.parent,delete=False,mode="w") as fp:
            json.dump(dict(port=srv.server_port,id=srv.identifier),fp)
        os.replace(fp.name,state)
        try:
            while time.monotonic()-srv.last < IDLE:
                srv.handle_request()
        finally:
            try:
                if state.exists() and json.loads(state.read_text()).get("id") == srv.identifier:
                    state.unlink(missing_ok=True)
            except (OSError, ValueError, TypeError, AttributeError):
                pass
