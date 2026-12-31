"""Read-only WorkBuddy workspace, scoped to the expert's existing private directory."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
from copy import deepcopy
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


class DeskData:
    """Read-only workspace state shared by HTTP and the embedded MCP panel."""

    def __init__(self, db):
        self.db = db
        self.key = secrets.token_urlsafe(24)
        self.last = time.monotonic()
        self.names = {}
        self.lock = threading.RLock()
        from wsa.opportunities import DiscoveryCache
        self.commercial = DiscoveryCache()
        self.generation = None
        self.snapshot = self.catalog = None
        self.responses = {}
        self.monitor = None
        self.file_id = None
        self.dir_cache = None
        self.person_cache = {}
        self.identifier = secrets.token_hex(16)
        self.html = (HERE / "desk.html").read_text(encoding="utf-8")

    def close(self):
        with self.lock:
            if self.monitor is not None:
                self.monitor.close()
                self.monitor = None

    def revision(self):
        # SQLite data_version catches WAL commits even on coarse timestamp filesystems.
        path = Path(self.db)
        stat = path.stat()
        identity = (stat.st_dev, stat.st_ino)
        if self.monitor is None or identity != self.file_id:
            if self.monitor is not None:
                self.monitor.close()
            self.monitor = sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, check_same_thread=False)
            self.file_id = identity
        return identity, self.monitor.execute("pragma data_version").fetchone()[0], stat.st_mtime_ns

    def directory(self, clock):
        from wsa.contact_directory import read_directory
        if self.snapshot is None:
            self.snapshot = read_directory(self.db, maintenance_at=clock, full=True)
        return self.snapshot


class Desk(DeskData, ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, db, port=0):
        DeskData.__init__(self, db)
        try:
            ThreadingHTTPServer.__init__(self, ("127.0.0.1", port), Handler)
        except OSError:
            if not port:
                raise
            ThreadingHTTPServer.__init__(self, ("127.0.0.1", 0), Handler)

    def server_close(self):
        self.close()
        super().server_close()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_port}/contacts"


def timeline_page(result, raw):
    """Keep small/legacy clients compatible. The UI requests a 30-message window."""
    from urllib.parse import unquote
    if not raw:
        return result
    if len(raw)>2048:
        raise ValueError
    args=json.loads(unquote(raw))
    if not isinstance(args,dict) or set(args)-{"before","around","after"} or len(args)>1:
        raise ValueError
    card=result["contact"]
    items=card["timeline"]
    total=len(items)
    end=total
    if args:
        key,eid=next(iter(args.items()))
        if not isinstance(eid,str) or not eid or len(eid)>160:
            raise ValueError
        index=next((n for n,item in enumerate(items) if item["evidence_id"]==eid),None)
        if index is None:
            raise ValueError
        end = index if key=="before" else min(total,index+31 if key=="after" else max(30,index+16))
    start=max(0,end-30)
    if "after" in args:
        start=index+1
    return dict(result,contact=dict(card,timeline=items[start:end],window=dict(
        total=total, earlier=start>0,later=end<total,
        incoming=sum(e["direction"]=="incoming" and not e["group_name"] for e in items))))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def send(self, status, data, html=False):
        body = data if isinstance(data,bytes) else (data if html else json.dumps(data, ensure_ascii=False)).encode()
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
        # Serialize snapshot construction and invalidation across concurrent GETs.
        self.send(*DeskQuery(self.path, self.headers.get("X-WSA-Query", "")).read(srv))


class DeskQuery:
    def __init__(self, path, encoded_query=""):
        self.path = path
        self.encoded_query = encoded_query

    @staticmethod
    def send(status, data):
        return status, data

    def read(self, srv):
        with srv.lock:
            return self._read(srv)

    def _read(self, srv):
        from wsa import care, profile_advisor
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
            db_sig = (db_sig, srv.revision())
            if srv.generation != db_sig:
                srv.generation = db_sig
                srv.snapshot = srv.dir_cache = srv.catalog = None
                from wsa.directory_index import large
                srv.large = large(srv.monitor)
                srv.person_cache.clear()
                srv.responses.clear()
            if self.path == "/insights":
                from urllib.parse import unquote
                from wsa import secretary
                from wsa.privacy import redact_payload
                raw = self.encoded_query
                if len(raw)>4096:
                    return self.send(400,{"error":"查询条件太长。"})
                try:
                    args=json.loads(unquote(raw))
                    if not isinstance(args,dict):
                        raise ValueError("请核对查询条件。")
                    key = json.dumps(args, sort_keys=True)
                    if key not in srv.responses:
                        lazy = srv.large and args.get("view")=="people_search"
                        result = redact_payload(secretary.query(srv.db,args,now=clock,
                            directory=None if lazy else srv.directory(clock),
                            catalog=srv.catalog if lazy else None,opportunity_cache=srv.commercial))
                        if len(srv.responses) >= 32:
                            srv.responses.pop(next(iter(srv.responses)))
                        srv.responses[key] = result
                    else:
                        result = srv.responses[key]
                except ValueError as err:
                    return self.send(400,{"error":str(err)[:120]})
            elif self.path == "/care-page":
                from urllib.parse import unquote
                try:
                    query=json.loads(unquote(self.encoded_query))
                    refs=query["refs"]
                    if not isinstance(refs,list) or len(refs)>50 or any(not isinstance(x,str) or x not in srv.names for x in refs):
                        raise ValueError
                except (ValueError,KeyError,TypeError):
                    return self.send(400,{"error":"请重新载入联系人列表。"})
                if not srv.catalog:
                    return self.send(409,{"error":"联系人资料已变化，请刷新。"})
                people=[srv.names[ref] for ref in refs]
                with srv.catalog._reader() as conn:
                    cards=srv.catalog._read(conn,names=people)["contacts"]
                result={c["name"]:care.public(c["maintenance"]) for c in cards}
            elif self.path == "/directory":
                with srv.lock:
                    cached = srv.dir_cache if srv.dir_cache and srv.dir_cache[0] == db_sig else None
                if cached is not None:
                    result = cached[1]
                else:
                    if srv.large:
                        from wsa.contact_directory import Catalog
                        srv.catalog = Catalog(db_path,clock)
                        data = srv.catalog.listing
                    else:
                        data = deepcopy(srv.directory(clock))
                    crm = data["crm"]
                    from wsa import ai_review
                    ai_review.attach_standalone(db_path,crm,clock)
                    for fc in crm["friend_cards"]:
                        fc.pop("photo_data_url", None)
                    # The landing page has no private transcript, note or evidence payload.
                    with srv.lock:
                        existing = {name: ref for ref, name in srv.names.items()}
                        names = {}
                        for card in crm["contacts"]:
                            ref = existing.get(card["name"]) or secrets.token_hex(12)
                            names[ref] = card["name"]
                            if card.get("friend_card"):
                                card["friend_card"].pop("photo_data_url",None)
                            card["ref"] = ref
                            card["person_ref"] = profile_advisor.person_ref(card["name"])
                            if srv.catalog:
                                continue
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
                        if srv.catalog:
                            result = json.dumps(result,ensure_ascii=False,separators=(",",":")).encode()
                        srv.dir_cache = (db_sig, result)
                        srv.person_cache.clear()
                if srv.catalog and self.encoded_query:
                    from urllib.parse import unquote
                    try:
                        options=json.loads(unquote(self.encoded_query))
                        if options!={"first":True}:
                            raise ValueError
                    except (TypeError,ValueError):
                        return self.send(400,{"error":"无效的通讯录加载方式。"})
                    listing=srv.catalog.listing
                    crm=listing["crm"]
                    linked={c["friend_card"]["card_id"] for c in crm["contacts"] if c.get("friend_card")}
                    size=len(crm["contacts"])+sum(fc["card_id"] not in linked for fc in crm["friend_cards"])
                    subset=crm["contacts"][:50]
                    visible_ids={c["friend_card"]["card_id"] for c in subset if c.get("friend_card")}
                    result=dict(listing,state="ready" if size else "no_data",crm=dict(
                        contacts=subset,friend_cards=[fc for fc in crm["friend_cards"] if fc["card_id"] in visible_ids],
                        tasks=[],tags=[],categories=[],total=size,compact=True,first=True))
            elif self.path.startswith("/avatar/"):
                card_id = self.path[8:]
                photos = srv.catalog.prepared[5] if srv.catalog else srv.directory(clock)["crm"]["friend_cards"]
                fc = next((x for x in photos
                           if str(x["card_id"]) == card_id), None)
                if not fc:
                    return self.send(404, {"code":"no_match"})
                result = {"photo_data_url":fc.get("photo_data_url")}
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
                    from wsa import portrait, maintenance
                    from wsa.contact_directory import POLICY
                    if srv.large and not srv.catalog:
                        from wsa.contact_directory import Catalog
                        srv.catalog = Catalog(db_path,clock)
                    person = (srv.catalog.detail(person_name) if srv.catalog else
                              next((c for c in srv.directory(clock)["crm"]["contacts"] if c["name"]==person_name),None))
                    result = {"policy": POLICY, "contact": deepcopy(person)}
                    if not result.get("contact"):
                        return self.send(404, {"code": "no_match", "error": "该联系人当前不可访问。"})
                    # Match the insight tab without sending the directory to a model.
                    from wsa import governance, ai_review, profile_signals
                    card = result["contact"]
                    with closing(sqlite3.connect(db_path.as_uri()+"?mode=ro", uri=True)) as conn:
                        conn.row_factory = sqlite3.Row
                        history = governance.ledger(conn)
                        if card.get("friend_card") and not card.get("identity_warning"):
                            card["card_changes"] = portrait.card_changes(conn,card["friend_card"]["card_id"])
                    card["outreach_paused"] = person_name in maintenance._blocked_names(db_path,clock)
                    card["portrait"] = portrait.build(card,"rules")
                    opportunities = srv.commercial.discover([card], history)
                    card["insight"] = profile_signals.insight(card, card["portrait"]["signals"], opportunities)
                    ai_review.attach(db_path,[card],opportunities,clock,{person_name:card["insight"]})
                    with srv.lock:
                        if len(srv.person_cache) >= 64:
                            srv.person_cache.clear()
                        srv.person_cache[person_name] = (db_sig, result)
                try:
                    result = timeline_page(result,self.encoded_query)
                except (TypeError,ValueError):
                    return self.send(400,{"error":"消息位置已变化，请刷新联系人。"})
            else:
                return self.send(404, {"code": "no_match", "error": "未找到请求的内容。"})
            if srv.revision() != db_sig[1]:
                srv.generation = None
                return self.send(409, {"code":"changed","error":"数据已更新，请刷新。"})
            srv.last = time.monotonic()
            return self.send(200,result)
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
    # The marketplace and local expert may contain identical code in different
    # directories. Share only the same database and identical runtime content.
    signature = hashlib.sha256(os.fsencode(Path(db).resolve()))
    for path in (HERE/"desk.html", HERE/"desk.py", HERE/"bridge.py",
                 *sorted((HERE/"runtime"/"wsa").glob("*.py"))):
        signature.update(path.name.encode())
        signature.update(hashlib.sha256(path.read_bytes()).digest())
    return db.parent / (".desk-"+signature.hexdigest()[:16]+".json")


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
    os.umask(0o077)
    state = state_path(db)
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
