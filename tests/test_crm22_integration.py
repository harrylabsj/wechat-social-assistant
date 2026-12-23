import _env_guard  # noqa: F401

import json
import os
from datetime import date
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools.build_haina_expert import build
from wsa import local_model, store, workbuddy
from wsa.contact_directory import read_directory
from wsa.observations import OCRObservation
from wsa.store import ingest_capture

REF = "2026-12-22T10:00:00+08:00"


class GeometryRegressionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.db = self.root / "social.db"

    def ingest_window(self, bubbles_spec, name="张三", at="2026-12-22T10:00:00+08:00"):
        """bubbles_spec: list of (text, x, y, w, h)."""
        rows = [OCRObservation("搜索", 1, .05, .96, .04, .02),
                OCRObservation(name, .99, .25, .96, .1, .02)]
        rows += [OCRObservation(t, .99, x, y, w, h) for t, x, y, w, h in bubbles_spec]
        ingest_capture(self.db, raw_text="\n".join(r.text for r in rows), observations=rows,
                       source="workbuddy-watch", captured_at=at, interaction_at=None, distinct=True)
        return read_directory(self.db, name=name)["contact"]

    def test_geometry_media_voice_file_and_image_cluster(self):
        card = self.ingest_window([
            ("•转文字", .41, .80, .04, .016),
            ('1）28"', .30, .80, .03, .017),
            ('29"（（', .88, .68, .04, .017),
            ("资料汇总表_V2.pdf", .78, .56, .11, .017),
            ("PDF", .92, .56, .015, .012),
            ("2.4M", .78, .54, .03, .014),
            ("微信电脑版", .80, .50, .05, .014),
            ("请看付款流程", .30, .40, .07, .011),
            ("内部说明第二行", .30, .388, .07, .01),
            ("内部说明第三行", .30, .376, .07, .012),
            ("麻烦了，把合同清单发我一下", .30, .28, .12, .018),
        ])
        kinds = [m["kind"] for m in card["timeline"]]
        self.assertIn("voice", kinds)
        self.assertIn("image", kinds)
        # File attachment bubbles are recognized as kind='file' in bubble grouping
        # but filtered out of the workbench timeline (text-only view policy).
        self.assertNotIn("file", kinds)
        text_summaries = [m["summary"] for m in card["timeline"] if m["kind"] == "text"]
        joined_text = " ".join(text_summaries)
        self.assertNotIn("转文字", joined_text)
        self.assertNotIn("内部说明", joined_text)
        self.assertNotIn("PDF", text_summaries)
        self.assertNotIn("资料汇总表_V2.pdf", joined_text)
        self.assertNotIn("2.4M", text_summaries)
        for m in card["timeline"]:
            if m["kind"] in ("voice", "image"):
                self.assertFalse(m["extractable"])
        tasks = card["tasks"]
        self.assertTrue(any("合同清单" in t["title"] and t["suggested_actor"] == "me" for t in tasks))
        self.assertFalse(any("请付款流程" in t["title"] or "语音" in t["title"] for t in tasks))
        for t in tasks:
            self.assertIn(t["primary_message"], [m["evidence_id"] for m in card["timeline"]])

    def test_adjacent_capture_duplicate_request_merges_and_preserves_sources(self):
        self.ingest_window([("麻烦你把报价表发我一下", .30, .60, .12, .018)], at="2026-12-22T10:00:00+08:00")
        self.ingest_window([("麻烦你把报价表发我一下", .30, .60, .12, .018)], at="2026-12-22T10:00:20+08:00")
        r1 = workbuddy.call(self.db, "scan_crm_tasks", dict(confirmed=True, confirmation_text="extract private tasks"))
        tasks = read_directory(self.db, name="张三")["contact"]["tasks"]
        self.assertEqual(len(tasks), 1)
        r2 = workbuddy.call(self.db, "scan_crm_tasks", dict(confirmed=True, confirmation_text="extract private tasks"))
        self.assertEqual(r2["added"], 0)
        with store.connect(self.db) as conn:
            src_cnt = conn.execute("select count(*) from commitment_sources where task_id=?", (tasks[0]["task_id"],)).fetchone()[0]
            self.assertGreaterEqual(src_cnt, 2, "duplicate frames should attach as sources of one candidate")
            # Non-candidate formal tasks are never merged.
            t = tasks[0]
            workbuddy.call(self.db, "update_commitment", dict(task_id=t["task_id"], revision=t["revision"],
                           action="confirm", actor="me", confirmed=True, confirmation_text="update local commitment"))
        ingest_capture(self.db, raw_text="张三：麻烦你把报价表发我一下", contact_hint="张三", source="manual",
                       captured_at="2026-12-22T11:00:00+08:00", message_at="2026-12-22T11:00:00+08:00")
        statuses = [x["status"] for x in read_directory(self.db, name="张三")["contact"]["tasks"]]
        self.assertIn("open", statuses)


class LifecycleAndOralTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.db = self.root / "social.db"

    def m(self, name, text, hour=10):
        at = f"2026-12-22T{hour:02d}:00:00+08:00"
        ingest_capture(self.db, raw_text=text, contact_hint=name, source="manual", captured_at=at, message_at=at)
        return read_directory(self.db, name=name)["contact"]

    def test_oral_requests_and_status_or_opinion_questions(self):
        card = self.m("张三", "张三：麻烦把样品清单发我一下。\n张三：你看看这个设计可行不？")
        titles = [t["title"] for t in card["tasks"]]
        self.assertTrue(titles)
        self.assertTrue(all(t["suggested_actor"] == "me" for t in card["tasks"] if t["suggested_actor"] != "other"))

        before = len(card["tasks"])
        for neg in ("张三：样品到了吗？", "张三：合同签了吗？", "张三：你觉得这套配色好看吗？", "我：我团队开发了新产品"):
            self.m("张三", neg, hour=12)
        after = read_directory(self.db, name="张三")["contact"]["tasks"]
        self.assertEqual(len(after), before, [t["title"] for t in after if t["title"] not in titles])

        oral_out = self.m("李四", "我：你看看这个设计可行不？", hour=11)
        self.assertTrue(any(t["suggested_actor"] == "other" for t in oral_out["tasks"]))

    def test_joint_meeting_and_historical_review_flags(self):
        clock = self.enterContext(patch("wsa.commitments.date", wraps=date))
        clock.today.return_value = date(2026, 12, 22)
        # The fixture was captured on Dec 22. Evaluate both sides of its due date.
        c1 = self.m("王五", "王五：明天九点在展馆见面。")
        clock.today.return_value = date(2026, 12, 24)
        past = self.m("示例乙", "示例乙：明天九点在展馆见面。")
        self.assertTrue(any(t["joint"] and t["due"] == "2026-12-23" and t["historical_review"]
                            for t in past["tasks"]))
        jt = [t for t in c1["tasks"] if t["joint"]]
        self.assertTrue(jt and jt[0]["due"] == "2026-12-23" and not jt[0]["historical_review"])

        # Past segment anchor + 楼下见 oral meeting, no reliable message timestamp -> historical review, not alert.
        rows = [OCRObservation("搜索", 1, .05, .96, .04, .02), OCRObservation("赵六", .99, .25, .96, .06, .02),
                OCRObservation("星期五 10:31", .99, .60, .81, .06, .014), OCRObservation("行，11点楼下见", .99, .86, .64, .07, .018)]
        ingest_capture(self.db, raw_text="\n".join(r.text for r in rows), observations=rows,
                       source="workbuddy-watch", captured_at="2026-12-22T10:00:00+08:00", interaction_at=None)
        workbuddy.call(self.db, "scan_crm_tasks", dict(confirmed=True, confirmation_text="extract private tasks"))
        c2 = read_directory(self.db, name="赵六")["contact"]
        hist = [t for t in c2["tasks"] if t["joint"] and t["historical_review"]]
        self.assertTrue(hist, c2["tasks"])
        self.assertNotEqual(hist[0]["stage"], "overdue")


class SessionScopeAndUpgradeGuardTests(unittest.TestCase):
    def test_host_conversation_session_isolation_and_no_context_no_cross_process(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        home = base / "home"
        home.mkdir()
        pkg = base / "expert.zip"
        build(pkg)
        plugin = base / "plugin"
        import zipfile
        with zipfile.ZipFile(pkg) as z:
            z.extractall(plugin)
        runner = plugin / "skills/wsa-runtime/scripts/run.sh"

        def call_in_session(session_id, op, data=None, ok=True):
            env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "WSA_DB": str(home / "decoy.db")}
            if session_id is not None:
                env["WORKBUDDY_CONVERSATION_ID"] = session_id
            cmd = ["/bin/bash", str(runner), op] + (["-"] if data is not None else [])
            r = subprocess.run(cmd, env=env, input=json.dumps(data or {}), text=True, capture_output=True, timeout=20)
            obj = json.loads(r.stdout)
            self.assertEqual(obj["ok"], ok, (session_id, op, obj))
            return obj["data"] if ok else obj

        call_in_session("conv-setup", "initialize", {"confirmed": True, "confirmation_text": "initialize local storage"})
        db = home / "Library/Application Support/wechat-social-assistant/workbuddy/social.db"
        store.ingest_capture(db, raw_text="张三：我是物业专员，负责您这边场地维护。", contact_hint="张三",
                             source="manual", message_at=REF, captured_at=REF)

        # Two conversations on the same DB.
        s_a = run_op = call_in_session("conv-A", "list_crm_suggestions")
        item_a = next(s for s in s_a["items"] if s["field"] == "category")
        pr = call_in_session("conv-A", "preview_crm_changes", {"items": [
            dict(item_id="a", person_ref=item_a["person_ref"], suggestion_id=item_a["suggestion_id"], decision="accept")]})
        # Same request_id in conv B must not collide with or reveal conv A receipts.
        cross = call_in_session("conv-B", "apply_crm_changes", {
            "preview_ref": pr["preview_ref"], "selected": ["a"], "request_id": "shared_req_id",
            "confirmed": True, "confirmation_text": "apply reviewed crm changes"}, ok=False)
        self.assertEqual(cross["written"], 0)
        prof_b = call_in_session("conv-B", "get_contact_profile", {"name": "张三"})
        self.assertEqual(prof_b["fields"]["category"], "")

        # Same conversation across separate subprocesses succeeds with same request_id and scope.
        pr_b = call_in_session("conv-B", "preview_crm_changes", {"items": [
            dict(item_id="a", person_ref=item_a["person_ref"], suggestion_id=item_a["suggestion_id"], decision="accept")]})
        applied_b = call_in_session("conv-B", "apply_crm_changes", {
            "preview_ref": pr_b["preview_ref"], "selected": ["a"], "request_id": "shared_req_id",
            "confirmed": True, "confirmation_text": "apply reviewed crm changes"})
        self.assertEqual(applied_b["written"], 1)

        # No host session context -> cross-process preview reuse is forbidden.
        pr_c = call_in_session(None, "preview_crm_changes", {"items": [
            dict(item_id="c", person_ref="张三", changes={"company": "不应跨进程写入"})]})
        before_bytes = db.read_bytes()
        fail_no_ctx = call_in_session(None, "apply_crm_changes", {
            "preview_ref": pr_c["preview_ref"], "selected": ["c"], "request_id": "no_ctx_req",
            "confirmed": True, "confirmation_text": "apply reviewed crm changes"}, ok=False)
        self.assertEqual(fail_no_ctx["written"], 0)
        self.assertEqual(db.read_bytes(), before_bytes)
        prof_nc = call_in_session("conv-none-check", "get_contact_profile", {"name": "张三"})
        self.assertNotEqual(prof_nc["fields"]["company"], "不应跨进程写入")

    def test_old_db_default_init_and_first_write_refuse_implicit_migration(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        db = root / "v8.db"
        store.init_db(db)
        store.ingest_capture(db, raw_text="张三：明天聊", contact_hint="张三", source="manual")
        with store.connect(db) as conn:
            for t in ("crm22_evidence", "crm22_suggestions", "crm22_task_meta", "crm22_sources", "crm22_messages", "crm22_receipts"):
                conn.execute(f"drop table {t}")
            conn.execute("delete from schema_migrations where version >= 9")
        before = db.read_bytes()

        self.assertEqual(store.schema_version(db), 8)
        self.assertEqual(db.read_bytes(), before, "schema_version must be read-only")
        with self.assertRaises(store.DatabaseMigrationError):
            store.init_db(db)
        self.assertEqual(db.read_bytes(), before)
        with self.assertRaises(store.DatabaseMigrationError):
            store.ingest_capture(db, raw_text="李四：追加消息", contact_hint="李四", source="manual")
        self.assertEqual(db.read_bytes(), before, "first write on old DB must not implicitly migrate or write")

        store.init_db(db, upgrade=True)
        self.assertEqual(store.schema_version(db), 9)
        store.init_db(db, upgrade=True)
        self.assertEqual(store.schema_version(db), 9)


class LocalModelBusinessIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.db = self.root / "social.db"
        store.ingest_capture(self.db, raw_text="张三：请把样品清单整理一下发我。", contact_hint="张三",
                             source="manual", message_at=REF, captured_at=REF)
        workbuddy.call(self.db, "scan_crm_tasks", dict(confirmed=True, confirmation_text="extract private tasks"))

    def _chat_resp(self, content):
        return {"done": True, "message": {"role": "assistant", "content": json.dumps(content, ensure_ascii=False)}}

    def test_task_model_used_from_workbuddy_scan_and_invalid_evidence_falls_back(self):
        def fake_ollama_valid(path, payload=None, timeout=None):
            user_msg = json.loads(payload["messages"][1]["content"])
            allowed = user_msg["allowed_evidence_ids"]
            return self._chat_resp({
                "outcome": "candidate", "executor": "other", "joint": False, "due": "2026-12-24",
                "title": "模型提取：核对样品参数表", "evidence_refs": [allowed[0]]})

        with patch.dict(os.environ, {"WSA_EXTRACT_PROVIDER": "ollama"}), \
                patch.object(local_model, "_installed_model", return_value="qwen2.5:0.5b"), \
                patch.object(local_model, "_ollama", side_effect=fake_ollama_valid) as http_mock:
            res = workbuddy.call(self.db, "scan_crm_tasks",
                                 dict(confirmed=True, confirmation_text="extract private tasks"))
            self.assertGreater(http_mock.call_count, 0, "business scan path must call model adapter")
            self.assertGreater(res["model"]["model_candidates"], 0, res)
            tasks = workbuddy.call(self.db, "query_crm", dict(view="tasks"))["items"]
            self.assertTrue(any(t["title"] == "模型提取：核对样品参数表" for t in tasks), [t["title"] for t in tasks])

        # Cross-person / fabricated evidence IDs are rejected and fall back with MODEL_FALLBACK.
        def fake_ollama_bad_ev(path, payload=None, timeout=None):
            return self._chat_resp({
                "outcome": "candidate", "executor": "me", "joint": False, "due": None,
                "title": "伪造证据任务", "evidence_refs": ["m_not_allowed_cross_person"]})

        with patch.dict(os.environ, {"WSA_EXTRACT_PROVIDER": "ollama"}), \
                patch.object(local_model, "_installed_model", return_value="qwen2.5:0.5b"), \
                patch.object(local_model, "_ollama", side_effect=fake_ollama_bad_ev):
            res = workbuddy.call(self.db, "scan_crm_tasks",
                                 dict(confirmed=True, confirmation_text="extract private tasks"))
            self.assertEqual(res["model"]["model_code"], "MODEL_FALLBACK", res)
            self.assertEqual(res["model"]["model_candidates"], 0)
            tasks = workbuddy.call(self.db, "query_crm", dict(view="tasks"))["items"]
            self.assertFalse(any(t["title"] == "伪造证据任务" for t in tasks))

    def test_profile_model_used_and_fallback_in_suggestions_entry(self):
        from wsa import profile_advisor

        # Add property text so contexts exist for model validation.
        store.ingest_capture(self.db, raw_text="张三：我是园区物业专员，负责您这边场地维护。", contact_hint="张三",
                             source="manual", message_at="2026-12-22T11:00:00+08:00",
                             captured_at="2026-12-22T11:00:00+08:00")

        def fake_profile_ollama(path, payload=None, timeout=None):
            req = json.loads(payload["messages"][1]["content"])
            first_eid = req["items"][0]["evidence_id"]
            return self._chat_resp([{"field": "tag", "proposed_value": "物业", "evidence_refs": [first_eid]}])

        with patch.dict(os.environ, {"WSA_EXTRACT_PROVIDER": "ollama"}), \
                patch.object(local_model, "_installed_model", return_value="qwen2.5:0.5b"), \
                patch.object(local_model, "_ollama", side_effect=fake_profile_ollama) as m:
            out = workbuddy.call(self.db, "list_crm_suggestions", {})
            self.assertGreater(m.call_count, 0)
            model_items = [s for s in out["items"] if s.get("source") == "ollama"]
            self.assertTrue(model_items, out)
            self.assertTrue(all(set(s["evidence_refs"]) for s in model_items))

        # Unavailable model falls back cleanly with MODEL_FALLBACK flag and rules still present.
        with patch.dict(os.environ, {"WSA_EXTRACT_PROVIDER": "ollama"}), \
                patch.object(local_model, "_installed_model", side_effect=local_model.Unavailable("offline")), \
                patch.object(local_model, "_ollama", side_effect=local_model.Unavailable("offline")):
            out = workbuddy.call(self.db, "list_crm_suggestions", {})
            self.assertEqual(out["model"]["model_code"], "MODEL_FALLBACK", out.get("model"))
            self.assertGreater(out["total"], 0, "rule suggestions must remain available on model failure")


class BridgeEntryModelTests(unittest.TestCase):
    def test_bridge_handle_to_model_adapter_and_fallback(self):
        import importlib.util
        from wsa import watch_service

        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        app = base / "Library/Application Support/wechat-social-assistant"
        db = app / "data-v22/social.db"
        scripts_dir = base / ".workbuddy/skills/wechat-watch/scripts"
        scripts_dir.mkdir(parents=True)
        (scripts_dir / "checkout").write_text(str(base / "versions/2.2.0"))
        (scripts_dir / "database").write_text(str(db))
        store.ingest_capture(db, raw_text="张三：我是园区物业专员，负责您这边场地维护。",
                             contact_hint="张三", source="manual", message_at=REF, captured_at=REF)

        spec = importlib.util.spec_from_file_location(
            "bridge_model_test",
            Path(__file__).resolve().parents[1] / "agent/workbuddy/haina-wechat-social-expert/skills/wsa-runtime/scripts/bridge.py")
        br = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(br)

        def fake_model(path, payload=None, timeout=None):
            req = json.loads(payload["messages"][1]["content"])
            eid = req["items"][0]["evidence_id"]
            return {"done": True, "message": {"content": json.dumps([
                {"field": "tag", "proposed_value": "物业", "evidence_refs": [eid]}], ensure_ascii=False)}}

        import io, sys
        with patch.object(Path, "home", return_value=base),                 patch.object(watch_service, "login_db", return_value=db),                 patch.dict(os.environ, {"WSA_EXTRACT_PROVIDER": "ollama"}),                 patch.object(local_model, "_installed_model", return_value="qwen2.5:0.5b"),                 patch.object(local_model, "_ollama", side_effect=fake_model) as m:
            with patch("sys.stdin", io.StringIO("{}")):
                out = br.handle(["list_crm_suggestions", "-"])
            self.assertGreater(m.call_count, 0)
            self.assertTrue(any(s.get("source") == "ollama" for s in out["items"]), out)

        with patch.object(Path, "home", return_value=base),                 patch.object(watch_service, "login_db", return_value=db),                 patch.dict(os.environ, {"WSA_EXTRACT_PROVIDER": "ollama"}),                 patch.object(local_model, "_installed_model", side_effect=local_model.Unavailable("offline")):
            with patch("sys.stdin", io.StringIO("{}")):
                out = br.handle(["list_crm_suggestions", "-"])
            self.assertEqual(out["model"]["model_code"], "MODEL_FALLBACK")
            self.assertGreater(out["total"], 0)


if __name__ == "__main__":
    unittest.main()
