import _env_guard  # noqa: F401

import base64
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
from wsa.store import connect, ingest_capture
from wsa import crm, friend_card, windows_capture, workbuddy


@unittest.skipUnless(shutil.which("node"), "Node.js required for WorkBuddy MCP launcher")
class EmbeddedWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        root = self.home / "WorkBuddy expert/plugins/cache/my-experts/haina-wechat-social-expert/3.20.3"
        build(self.home / "expert.zip")
        with zipfile.ZipFile(self.home / "expert.zip") as z:
            z.extractall(root)
        manifest = json.loads((root / ".codebuddy-plugin/plugin.json").read_text())
        # An old marketplace copy with the same launcher must not win over the new ZIP.
        old = self.home / "WorkBuddy expert/plugins/marketplaces/experts/plugins/haina-wechat-social-expert"
        (old / ".codebuddy-plugin").mkdir(parents=True)
        (old / ".codebuddy-plugin/plugin.json").write_text(json.dumps(dict(manifest, version="3.19.9")))
        shutil.copy2(root / "workspace.mjs", old / "workspace.mjs")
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

    def tool(self, tool_name="social_open_workspace", **args):
        return self.call("tools/call", name=tool_name, arguments=args)

    def test_no_init_no_capture(self):
        self.assertTrue(self.tool()["isError"])
        self.assertFalse(list(self.home.rglob("social.db")))
        self.assertFalse((self.home / "wrong.db").exists())
        self.assertTrue(self.tool("watch_start", confirmed=True)["isError"])

    def test_avatar_route_accepts_card_ids_but_respects_visibility(self):
        person = ingest_capture(self.db, contact_hint="张三", raw_text="核对资料", source="manual")
        self.link.parent.mkdir(parents=True)
        self.link.write_text(str(self.db))
        card = "fc_1234567890abcdef1234"
        photo = windows_capture.encode_png_rgba(1, 1, bytes([20, 104, 94, 255]))
        with connect(self.db) as conn:
            for ddl in friend_card.CARD_DDL:
                conn.execute(ddl)
            conn.execute("""insert into contact_friend_cards
                (card_id,dedupe_key,person_id,nickname,display_name,photo_mime,photo_blob,
                 source_image_sha256,source_image_name,imported_at,updated_at)
                values(?,?,?,'张三','张三','image/png',?,'sample','sample.png','2026-01-01','2026-01-01')""",
                (card, card, person.person_id, photo))
        read = "social_workspace_read"
        token = self.tool()["_meta"]["session"]
        listing = self.tool(read, session=token, path="/directory")["_meta"]["data"]
        self.assertNotIn("base64,", str(listing))
        path = "/avatar/" + card
        schema = self.call("tools/list")["tools"][1]["inputSchema"]
        self.assertRegex(path, schema["properties"]["path"]["pattern"])
        result = self.tool(read, session=token, path=path)
        self.assertNotIn("base64,", str(result["content"]))
        self.assertEqual(result["_meta"]["data"]["photo_data_url"],
                         "data:image/png;base64," + base64.b64encode(photo).decode())
        for bad in [path+"/more", path+"?file=1", "/avatar/../directory", "/avatar/fc_"]:
            self.assertTrue(self.tool(read, session=token, path=bad)["isError"])
        workbuddy.call(self.db, "set_contact_visibility", dict(name="张三", visible=False,
                       confirmed=True, confirmation_text=crm.VISIBILITY_CONFIRM))
        self.assertEqual(self.tool(read, session=token, path=path)["_meta"]["status"], 404)

    def test_large_directory_chunks_are_private_and_invalidated(self):
        person = ingest_capture(self.db, contact_hint="张三", raw_text="测试", source="manual")
        self.link.parent.mkdir(parents=True)
        self.link.write_text(str(self.db))
        value = "大段中文资料🌿" * 18000
        with connect(self.db) as conn:
            for ddl in friend_card.CARD_DDL:
                conn.execute(ddl)
            conn.execute("""insert into contact_friend_cards
                (card_id,dedupe_key,person_id,nickname,display_name,signature,
                 source_image_sha256,source_image_name,imported_at,updated_at)
                values('fc_large','test',?,'张三','张三',?,'test','test.png','2026-01-01','2026-01-01')""",
                (person.person_id, value))
        token = self.tool()["_meta"]["session"]
        def read(cursor=None, session=token):
            result = self.tool("social_workspace_read", session=session, path="/directory",
                               query={"_cursor": cursor} if cursor else {})
            self.assertLess(len(json.dumps(result["_meta"]).encode()), 262144)
            self.assertNotIn("大段中文", str(result["content"]))
            return result
        part = read()["_meta"]
        cursor = part["cursor"]
        self.assertTrue(read(cursor, self.tool()["_meta"]["session"])["isError"])
        raw = bytearray()
        while True:
            raw.extend(base64.b64decode(part["chunk"], validate=True))
            if not part["cursor"]:
                break
            part = read(part["cursor"])["_meta"]
        self.assertEqual(json.loads(raw)["crm"]["friend_cards"][0]["signature"], value)
        self.assertTrue(read(cursor)["isError"])
        cursor = read()["_meta"]["cursor"]
        workbuddy.call(self.db, "set_contact_visibility", dict(name="张三",visible=False,
                       confirmed=True,confirmation_text=crm.VISIBILITY_CONFIRM))
        self.assertTrue(read(cursor)["isError"])
        self.assertEqual(read()["_meta"]["data"]["crm"]["contacts"], [])

    def test_resource_private_reads_and_refresh(self):
        ingest_capture(self.db, contact_hint="张三", raw_text="内部核对材料", source="manual")
        self.link.parent.mkdir(parents=True)
        self.link.write_text(str(self.db))
        before = self.db.read_bytes()
        tools = self.call("tools/list")["tools"]
        self.assertEqual([t["name"] for t in tools],
                         ["social_open_workspace","social_workspace_read","social_set_visibility"])
        self.assertEqual(tools[2]["_meta"]["ui"]["visibility"], ["app"])
        self.assertFalse(tools[2]["annotations"]["readOnlyHint"])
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

    def test_panel_visibility_write_and_memory_exclusion(self):
        from wsa import memory_cards
        ingest_capture(self.db, contact_hint="张三", raw_text="今天聊得不错", source="manual")
        self.link.parent.mkdir(parents=True)
        self.link.write_text(str(self.db))
        with connect(self.db) as conn:
            memory_cards.install(conn)
        workbuddy.call(self.db, "update_memory_card", dict(
            name="张三", action="add", category="other", content="喜欢喝茶",
            confirmed=True, confirmation_text=memory_cards.CONFIRM))
        self.assertIn("喜欢喝茶", json.dumps(workbuddy.call(self.db, "get_memory_card", {"name": "张三"}), ensure_ascii=False))

        token = self.tool()["_meta"]["session"]
        tool = "social_set_visibility"
        self.assertTrue(self.tool(tool, session="bad", name="张三", visible=False, confirmed=True)["isError"])
        self.assertTrue(self.tool(tool, session=token, name="张三", visible=False, confirmed=False)["isError"])
        self.assertTrue(self.tool(tool, session=token, name="张三", visible=False, confirmed=True, extra=1)["isError"])

        hidden = self.tool(tool, session=token, name="张三", visible=False, confirmed=True)
        self.assertFalse(hidden["isError"], hidden)
        self.assertFalse(hidden["_meta"]["data"]["visible"])
        listing = self.tool("social_workspace_read", session=token, path="/directory")["_meta"]["data"]
        self.assertEqual(listing["crm"]["contacts"], [])
        with self.assertRaises(ValueError):
            workbuddy.call(self.db, "get_memory_card", {"name": "张三"})
        with self.assertRaises(ValueError):
            workbuddy.call(self.db, "update_memory_card", dict(
                name="张三", action="add", category="other", content="新的记忆",
                confirmed=True, confirmation_text=memory_cards.CONFIRM))
        self.assertEqual(workbuddy.call(self.db, "list_commitments", {})["items"], [])

        restored = self.tool(tool, session=token, name="张三", visible=True, confirmed=True)
        self.assertFalse(restored["isError"], restored)
        listing = self.tool("social_workspace_read", session=token, path="/directory")["_meta"]["data"]
        self.assertEqual([c["name"] for c in listing["crm"]["contacts"]], ["张三"])
        self.assertIn("喜欢喝茶", json.dumps(workbuddy.call(self.db, "get_memory_card", {"name": "张三"}), ensure_ascii=False))
