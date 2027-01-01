"""WorkBuddy MCP Apps transport for the read-only contact workspace."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import secrets
import sys
import time
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
if __name__ == "__main__":
    os.environ.update(WSA_INTERACTION_MODE="workbuddy", WSA_EXTRACT_PROVIDER="rules")
    sys.path[:0] = [str(HERE / "runtime"), str(HERE)]

import bridge
import desk

URI = "ui://haina-social/workspace.html"
MIME = "text/html;profile=mcp-app"
OPEN = "social_open_workspace"
READ = "social_workspace_read"
VISIBILITY = "social_set_visibility"
ROUTE = r"/(?:directory|care-page|insights|avatar/(?:fc_[a-zA-Z0-9_-]{1,64}|[0-9]+)|person/[a-f0-9]{24})"
RESOURCE = {"uri": URI, "name": "人脉工作台", "mimeType": MIME}
ANNOTATIONS = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}
# WorkBuddy validates the entire encoded _meta against a 256 KiB limit.
# 144 KiB yields 192 KiB of ASCII after base64, with room for the envelope.
PART_BYTES = 144 * 1024
INLINE_BYTES = 224 * 1024
TOOLS = [
    {"name": OPEN, "title": "打开人脉工作台",
     "description": "在当前对话内嵌显示只读人脉工作台。仅在用户要求打开工作台时调用，不启用采集。",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
     "annotations": ANNOTATIONS, "_meta": {"ui": {"resourceUri": URI}}},
    {"name": READ, "description": "仅供人脉工作台面板读取当前视图。",
     "inputSchema": {"type": "object", "required": ["session", "path"], "additionalProperties": False,
                     "properties": {"session": {"type": "string"}, "path": {"type": "string", "pattern": "^"+ROUTE+"$"},
                                    "query": {"type": "object"}}},
     "annotations": ANNOTATIONS, "_meta": {"ui": {"visibility": ["app"]}}},
    {"name": VISIBILITY, "title": "隐藏或恢复联系人",
     "description": "仅供内嵌面板在用户点击并确认后设置联系人隐藏或恢复，不删除资料。",
     "inputSchema": {"type": "object", "additionalProperties": False,
                     "required": ["session", "name", "visible", "confirmed"],
                     "properties": {"session": {"type": "string"},
                                    "name": {"type": "string", "minLength": 1, "maxLength": 120},
                                    "visible": {"type": "boolean"}, "confirmed": {"type": "boolean"}}},
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
     "_meta": {"ui": {"visibility": ["app"]}}},
]


def resource():
    # The resource is cacheable: neither the database nor the session is serialized into HTML.
    html = (HERE / "desk.html").read_text(encoding="utf-8")
    js = (HERE / "panel.js").read_text(encoding="utf-8")
    html = html.replace("/* WORKBUDDY_PANEL */", js.replace("__APP_VERSION__", bridge.VERSION)).replace("__NONCE__", secrets.token_urlsafe(18))
    return {**RESOURCE, "text": html, "_meta": {"ui": {"csp": {"connectDomains": [], "resourceDomains": []}}}}


def reply(message, error=False, **meta):
    return {"content": [{"type": "text", "text": message}], "isError": error, "_meta": meta}


class Workspace:
    def __init__(self):
        self.data = None
        self.sessions = {}
        self.transfers = {}

    def close(self):
        if self.data:
            self.data.close()
        self.data = None
        self.sessions.clear()
        self.transfers.clear()

    def _part(self, token, path, status, raw, offset, revision):
        end = offset + PART_BYTES
        cursor = None
        if end < len(raw):
            cursor = secrets.token_urlsafe(24)
            while len(self.transfers) >= 16:
                del self.transfers[next(iter(self.transfers))]
            self.transfers[cursor] = (token, path, time.monotonic(), status, raw, end, revision)
        return reply("工作台数据分段读取中。", status=status, cursor=cursor,
                     chunk=base64.b64encode(raw[offset:end]).decode("ascii"))

    def _continue(self, token, path, cursor):
        record = self.transfers.get(cursor) if isinstance(cursor, str) else None
        if not record or record[:2] != (token, path):
            return reply("读取进度已失效，请刷新工作台。", True)
        del self.transfers[cursor]
        _, _, _, status, raw, offset, revision = record
        if self.data.revision() != revision:
            return reply("数据已更新，请刷新工作台。", True)
        return self._part(token, path, status, raw, offset, revision)

    def tool(self, name, args):
        if name not in (OPEN, READ, VISIBILITY) or not isinstance(args, dict):
            raise ValueError
        now = time.monotonic()
        self.sessions = {k: v for k, v in self.sessions.items() if now - v < desk.IDLE}
        self.transfers = {k: v for k, v in self.transfers.items()
                          if v[0] in self.sessions and now - v[2] < 60}
        if not self.sessions:
            self.close()
        if name in (READ, VISIBILITY):
            token = args.get("session")
            if not isinstance(token, str) or token not in self.sessions:
                return reply("面板已失效，请在对话中重新打开人脉工作台。", True)
            if name == VISIBILITY and (set(args) != {"session", "name", "visible", "confirmed"}
                    or args.get("confirmed") is not True or type(args.get("visible")) is not bool
                    or not isinstance(args.get("name"), str) or not args["name"].strip() or len(args["name"]) > 120):
                return reply("隐藏参数无效或尚未确认。", True)
        elif args:
            raise ValueError
        state, db, _ = bridge.locate()
        if self.data and self.data.db != db:
            self.close()
        if state != "ready":
            self.close()
            return reply("请先在对话中完成资料库检查或初始化。", True, install_state=state)
        if name == OPEN:
            if not self.data:
                self.data = desk.DeskData(db)
            token = secrets.token_urlsafe(32)
            if len(self.sessions) >= 12:
                del self.sessions[min(self.sessions, key=self.sessions.get)]
            self.sessions[token] = now
            return reply("已准备内嵌人脉工作台。若面板未显示，可在对话中请求备用入口。", session=token)
        if not self.data:
            return reply("本机绑定有变化，请重新打开工作台。", True)
        if name == VISIBILITY:
            from wsa import crm, workbuddy as wb
            scope = bridge.trusted_session_scope(db)
            scope_token = wb.SESSION_SCOPE.set(scope) if scope is not None else None
            try:
                result = wb.call(db, "set_contact_visibility", dict(
                    name=args["name"].strip(), visible=args["visible"],
                    confirmed=True, confirmation_text=crm.VISIBILITY_CONFIRM))
            except Exception as err:
                return reply(str(err)[:120] or "更新联系人可见性失败。", True)
            finally:
                if scope_token is not None:
                    wb.SESSION_SCOPE.reset(scope_token)
            if self.data:
                self.transfers.clear()
                self.data.close()
                self.data = desk.DeskData(db)
            self.sessions[token] = now
            return reply("已隐藏联系人。" if not args["visible"] else "已恢复联系人显示。", status=200, data=result)
        path, query = args.get("path"), args.get("query")
        if (set(args) - {"session", "path", "query"} or not isinstance(path, str)
                or not re.fullmatch(ROUTE, path) or ("query" in args and not isinstance(query, dict))):
            raise ValueError
        if query and "_cursor" in query:
            if set(query) != {"_cursor"}:
                raise ValueError
            return self._continue(token, path, query["_cursor"])
        encoded = "" if query is None else quote(json.dumps(query, ensure_ascii=False, separators=(",", ":")), safe="")
        status, data = desk.DeskQuery(path, encoded).read(self.data)
        if isinstance(data, bytes):
            data = json.loads(data)
        self.sessions[token] = time.monotonic()
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
        if len(raw) > INLINE_BYTES:
            return self._part(token, path, status, raw, 0, self.data.generation[1])
        return reply("工作台只读查询完成。", status=status, data=data)

    def handle(self, method, params):
        if method == "initialize":
            version = params.get("protocolVersion")
            if version not in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"):
                version = "2025-11-25"
            return {"protocolVersion": version, "capabilities": {"tools": {}, "resources": {}},
                    "serverInfo": {"name": "haina-social-workspace", "version": bridge.VERSION}}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": TOOLS}
        if method == "resources/list":
            return {"resources": [RESOURCE]}
        if method == "resources/templates/list":
            return {"resourceTemplates": []}
        if method == "resources/read":
            if params.get("uri") != URI:
                raise ValueError
            return {"contents": [resource()]}
        if method == "tools/call":
            try:
                return self.tool(params.get("name"), params.get("arguments", {}))
            except Exception:
                return reply("无法读取，请检查工作台参数和本机资料绑定。", True)
        raise NotImplementedError


def serve():
    app = Workspace()
    try:
        for line in sys.stdin:
            response = {"jsonrpc": "2.0", "id": None}
            try:
                msg = json.loads(line)
                if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
                    raise ValueError
                if "id" not in msg:
                    continue
                response["id"] = msg["id"]
                response["result"] = app.handle(msg["method"], msg.get("params", {}))
            except json.JSONDecodeError:
                response["error"] = {"code": -32700, "message": "Parse error"}
            except NotImplementedError:
                response["error"] = {"code": -32601, "message": "Method not found"}
            except Exception:
                response["error"] = {"code": -32602, "message": "Invalid request parameters"}
            print(json.dumps(response, ensure_ascii=False, separators=(",", ":")), flush=True)
    finally:
        app.close()


if __name__ == "__main__":
    serve()
