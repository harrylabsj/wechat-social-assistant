import _env_guard  # noqa: F401

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

from tools.build_haina_expert import build
from wsa.store import ingest_capture
from wsa import crm, workbuddy


@unittest.skipUnless(shutil.which("node"), "Node.js required for WorkBuddy MCP launcher")
class EmbeddedWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        root = self.home / "WorkBuddy expert/plugins/cache/my-experts/haina-wechat-social-expert/3.20.0"
        build(self.home / "expert.zip")
        with zipfile.ZipFile(self.home / "expert.zip") as z:
            z.extractall(root)
        manifest = json.loads((root / ".codebuddy-plugin/plugin.json").read_text())
        config = json.loads((root / manifest["dependencies"]["mcpServers"]).read_text())
        server, = config["mcpServers"].values()
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                   WORKBUDDY_CONFIG_DIR=str(self.home / "WorkBuddy expert"),
                   WSA_PYTHON=sys.executable, WSA_DB=str(self.home / "wrong.db"))
        self.proc = subprocess.Popen([server["command"], *server["args"]], cwd=self.home,
                                     env=env, text=True, encoding="utf-8", stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE)
        self.addCleanup(self.stop)
        self.seq = 0
        self.call("initialize", protocolVersion="2025-11-25", capabilities={})
        parent = {"darwin": "Library/Application Support", "win32": "AppData/Local"}.get(
            sys.platform, ".local/share")
        self.db = self.home / parent / "wechat-social-assistant/data/social.db"
        self.link = self.home / ".workbuddy/skills/wechat-watch/scripts/database"

    def stop(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=10)
        self.proc.stdout.close()
        self.assertEqual(self.proc.returncode, 0)

    def call(self, method, **params):
        self.seq += 1
        self.proc.stdin.write(json.dumps(dict(jsonrpc="2.0", method=method, params=params, id=self.seq))+"\n")
        self.proc.stdin.flush()
        response = json.loads(self.proc.stdout.readline())
        self.assertEqual(response["id"], self.seq)
        return response["result"]

    def tool(self, name="social_open_workspace", **args):
        return self.call("tools/call", name=name, arguments=args)

    def test_no_init_no_capture(self):
        self.assertTrue(self.tool()["isError"])
        self.assertFalse(list(self.home.rglob("social.db")))
        self.assertFalse((self.home / "wrong.db").exists())
        self.assertTrue(self.tool("watch_start", confirmed=True)["isError"])

    def test_resource_private_reads_and_refresh(self):
        ingest_capture(self.db, contact_hint="张三", raw_text="内部核对材料", source="manual")
        self.link.parent.mkdir(parents=True)
        self.link.write_text(str(self.db))
        before = self.db.read_bytes()
        tools = self.call("tools/list")["tools"]
        self.assertEqual([t["name"] for t in tools], ["social_open_workspace","social_workspace_read"])
        self.assertEqual(tools[1]["_meta"]["ui"]["visibility"], ["app"])
        uri = tools[0]["_meta"]["ui"]["resourceUri"]
        resource, = self.call("resources/read", uri=uri)["contents"]
        self.assertEqual(resource["mimeType"], "text/html;profile=mcp-app")
        self.assertIn("ui/initialize", resource["text"])
        self.assertNotIn("张三", resource["text"])
        self.assertNotIn("__APP_VERSION__", resource["text"])
        opened = self.tool()
        self.assertFalse(opened["isError"])
        token = opened["_meta"]["session"]
        self.assertNotIn(token, resource["text"])
        read = "social_workspace_read"
        self.assertTrue(self.tool(read, session="bad", path="/directory")["isError"])
        for path in ("/ready", "/contacts", "/watch_start", "/person/../directory"):
            self.assertTrue(self.tool(read, session=token, path=path)["isError"])
        result = self.tool(read, session=token, path="/directory")
        self.assertNotIn("张三", str(result["content"]))
        contact, = result["_meta"]["data"]["crm"]["contacts"]
        self.assertEqual(contact["name"], "张三")
        path = "/person/"+contact["ref"]
        detail = self.tool(read, session=token, path=path, query={})
        self.assertEqual(detail["_meta"]["status"], 200)
        self.assertIn("内部核对材料", str(detail["_meta"]))
        self.assertEqual(before, self.db.read_bytes())
        workbuddy.call(self.db,"set_contact_visibility",dict(name="张三",visible=False,
                       confirmed=True,confirmation_text=crm.VISIBILITY_CONFIRM))
        self.assertEqual(self.tool(read, session=token,path=path)["_meta"]["status"],404)
        self.assertEqual(self.tool(read, session=token,path="/directory")["_meta"]["data"]["crm"]["contacts"],[])
