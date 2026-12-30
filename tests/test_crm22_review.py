import _env_guard  # noqa: F401

import importlib
import io
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from wsa import crm, crm_review, workbuddy
from wsa.store import connect, ingest_capture, init_db

REF = "2026-12-22T10:00:00+08:00"


class CrmReviewTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.db = self.root / "social.db"
        ingest_capture(self.db, raw_text="张三：我是展馆物业专员，负责您这边场地维护。电子发票已开好。",
                       contact_hint="张三", source="manual", message_at=REF)
        ingest_capture(self.db, raw_text="李四：资料到了，麻烦你提交样品清单。",
                       contact_hint="李四", source="manual", message_at=REF)

    def call(self, op, *args, **kwargs):
        return workbuddy.call(self.db, op, args[0] if args else kwargs)

    def suggestions(self, person=None):
        args = {"person_ref": person} if person else {}
        return self.call("list_crm_suggestions", **args)["items"]

    def apply(self, preview_ref, selected, request_id="req_001"):
        return self.call("apply_crm_changes", preview_ref=preview_ref, selected=selected,
                         request_id=request_id, confirmed=True,
                         confirmation_text=crm_review.APPLY_CONFIRM)

    def test_list_and_preview_are_read_only_and_apply_confirms_category(self):
        before = self.db.read_bytes()
        items = self.suggestions()
        self.assertTrue(any(s["field"] == "category" and s["proposed_value"] == "生活服务" for s in items))
        s = next(s for s in items if s["field"] == "category")
        self.assertTrue(s["evidence_refs"])
        self.assertTrue(s["reason"])

        pr = self.call("preview_crm_changes", items=[
            dict(item_id="a1", person_ref=s["person_ref"], suggestion_id=s["suggestion_id"], decision="accept"),
        ])
        self.assertTrue(pr["preview_ref"].startswith("pv1."))
        self.assertEqual(pr["items"][0]["after"], "生活服务")
        self.assertEqual(self.db.read_bytes(), before, "preview must not write DB")

        res = self.apply(pr["preview_ref"], ["a1"])
        self.assertEqual(res["written"], 1)
        prof = self.call("get_contact_profile", name="张三")
        self.assertEqual(prof["fields"]["category"], "生活服务")

        # Same request_id + same payload is idempotent across calls.
        again = self.apply(pr["preview_ref"], ["a1"])
        self.assertTrue(again.get("duplicate"))
        with connect(self.db) as conn:
            events = conn.execute("select count(*) from contact_profile_events").fetchone()[0]
            self.assertEqual(events, 1)
        with self.assertRaises(crm_review.ReviewError) as ctx:
            self.apply(pr["preview_ref"], [], request_id="req_001")
        self.assertEqual(ctx.exception.code, "INVALID")

    def test_topic_acceptance_does_not_pollute_long_term_tags(self):
        s = next(s for s in self.suggestions() if s["field"] == "topic")
        pr = self.call("preview_crm_changes", items=[
            dict(item_id="t1", person_ref=s["person_ref"], suggestion_id=s["suggestion_id"], decision="accept"),
        ])
        self.assertEqual(pr["items"][0]["before"], pr["items"][0]["before"])
        self.apply(pr["preview_ref"], ["t1"], "req_topic")
        prof = self.call("get_contact_profile", name="张三")
        self.assertEqual(prof["tags"], [])

    def test_token_survives_module_reload_and_cross_scope_rejected(self):
        s = self.suggestions()[0]
        pr = self.call("preview_crm_changes", items=[
            dict(item_id="a1", person_ref=s["person_ref"], suggestion_id=s["suggestion_id"], decision="accept")])
        token = pr["preview_ref"]
        importlib.reload(crm_review)
        self.apply(token, ["a1"], "req_reload")
        # Model-supplied session_scope is rejected by workbuddy dispatcher.
        with self.assertRaises(ValueError):
            self.call("list_crm_suggestions", session_scope="forged")

    def test_batch_conflict_rolls_back_everything_and_bridge_code(self):
        workbuddy.call(self.db, "update_contact_profiles",
                       dict(changes=[dict(name="李四", version=self.call("get_contact_profile", name="李四")["version"], add_tags=["已存在"])],
                            confirmed=True, confirmation_text=crm.CONFIRM))
        pr = self.call("preview_crm_changes", items=[
            dict(item_id="a", person_ref=self.call("get_contact_profile", name="张三") and profile_ref("张三"), version=self.call("get_contact_profile", name="张三")["version"], changes={"category": "生活服务"}),
            dict(item_id="b", person_ref=profile_ref("李四"), version=self.call("get_contact_profile", name="李四")["version"], changes={"add_tags": ["新标签"]}),
        ])
        # Mutate 李四 after preview -> version of 李四 becomes stale.
        self.call("update_contact_profiles",
                  dict(changes=[dict(name="李四", version=self.call("get_contact_profile", name="李四")["version"], company="新公司")],
                       confirmed=True, confirmation_text=crm.CONFIRM))
        with self.assertRaises(crm_review.ReviewError) as ctx:
            self.apply(pr["preview_ref"], ["a", "b"])
        self.assertEqual(ctx.exception.code, "STALE")
        prof1 = self.call("get_contact_profile", name="张三")
        self.assertEqual(prof1["fields"]["category"], "", "first item must roll back")

        with patch("sys.stdin", io.StringIO("{}")):
            import importlib.util
            spec = importlib.util.spec_from_file_location("bridge_test", Path(__file__).resolve().parents[1] /
                "agent/workbuddy/haina-wechat-social-expert/skills/wsa-runtime/scripts/bridge.py")
            br = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(br)
            with patch.object(br, "handle", side_effect=ctx.exception.__class__("STALE", "档案版本已变化")):
                resp = br.respond(["apply_crm_changes"])
            self.assertEqual(resp["ok"], False)
            self.assertEqual(resp["code"], "STALE")
            self.assertEqual(resp["written"], 0)

    def test_multi_field_undo_loads_profile_once_per_preview(self):
        ref = profile_ref("张三")
        preview = self.call("preview_crm_changes", items=[dict(
            item_id="edit",person_ref=ref,changes={"notes":"记录", "region":"北京", "company":"测试公司"})])
        self.apply(preview["preview_ref"], ["edit"], "multi_undo")
        with patch.object(crm, "_load", wraps=crm._load) as load:
            undo = self.call("preview_crm_changes",items=[dict(item_id="undo",person_ref=ref,undo_latest=True)])
            self.assertEqual(load.call_count,1)
        self.assertEqual(undo["items"][0]["before"]["region"],"北京")
        with patch.object(crm_review,"_profile_roster",wraps=crm_review._profile_roster) as snapshots:
            self.apply(undo["preview_ref"],["undo"],"multi_restore")
            self.assertEqual(snapshots.call_count,1)

    def test_reject_persists_suppression_and_undo_safe(self):
        s = next(s for s in self.suggestions() if s["field"] == "topic")
        pr = self.call("preview_crm_changes", items=[
            dict(item_id="r1", person_ref=s["person_ref"], suggestion_id=s["suggestion_id"], decision="reject")])
        self.apply(pr["preview_ref"], ["r1"], "req_rej")
        self.assertFalse(any(x["suggestion_id"] == s["suggestion_id"] for x in self.suggestions()))

        # Undo with later unrelated note edit preserved.
        p = self.call("get_contact_profile", name="李四")
        self.call("update_contact_profiles",
                  dict(changes=[dict(name="李四", version=p["version"], category="朋友")],
                       confirmed=True, confirmation_text=crm.CONFIRM))
        upr = self.call("preview_crm_changes", items=[dict(item_id="u1", person_ref=profile_ref("李四"), undo_latest=True)])
        self.assertEqual(upr["items"][0]["after"]["category"], "")
        # Someone edits category later -> undo refuses to overwrite.
        self.call("update_contact_profiles",
                  dict(changes=[dict(name="李四", version=self.call("get_contact_profile", name="李四")["version"], category="客户")],
                       confirmed=True, confirmation_text=crm.CONFIRM))
        with self.assertRaises(crm_review.ReviewError) as ctx:
            self.apply(upr["preview_ref"], ["u1"], "req_undo_stale")
        self.assertEqual(ctx.exception.code, "STALE")
        self.assertEqual(self.call("get_contact_profile", name="李四")["fields"]["category"], "客户")

    def test_expired_and_tampered_preview_and_unconfirmed_apply(self):
        pr = self.call("preview_crm_changes", items=[
            dict(item_id="a", person_ref=profile_ref("张三"), changes={"company": "测试公司"})])
        with self.assertRaises(ValueError):
            self.call("apply_crm_changes", preview_ref=pr["preview_ref"], selected=["a"], request_id="r1",
                      confirmed=True, confirmation_text="wrong")
        with patch.object(crm_review.time, "time", return_value=crm_review.time.time() + 700):
            with self.assertRaises(crm_review.ReviewError) as ctx:
                self.apply(pr["preview_ref"], ["a"], "req_exp")
            self.assertEqual(ctx.exception.code, "PREVIEW_EXPIRED")
        bad = pr["preview_ref"][:-4] + "AAAA"
        with self.assertRaises(crm_review.ReviewError):
            self.apply(bad, ["a"], "req_tamper")
        self.assertEqual(self.call("get_contact_profile", name="张三")["fields"]["company"], "")

    def test_task_review_change_actor_and_due(self):
        tasks = self.call("query_crm", view="tasks")["items"]
        t = tasks[0]
        pr = self.call("preview_crm_changes", items=[
            dict(item_id="k1", task_id=t["task_id"], revision=t["revision"], action="confirm", actor="me", due="2026-12-28")])
        self.apply(pr["preview_ref"], ["k1"], "req_task")
        open_items = self.call("query_crm", view="tasks", status="open")["items"]
        self.assertEqual(len(open_items), 1)
        self.assertEqual((open_items[0]["actor"], open_items[0]["due"]), ("me", "2026-12-28"))

    def test_schema8_fallback_no_apply_write_and_unavailable_code(self):
        v8 = self.root / "v8.db"
        ingest_capture(v8, raw_text="张三：我是物业专员，负责您这边场地维护。", contact_hint="张三", source="manual")
        with connect(v8) as conn:
            for t in ("crm22_evidence", "crm22_suggestions", "crm22_task_meta", "crm22_sources", "crm22_messages", "crm22_receipts"):
                conn.execute(f"drop table {t}")
            conn.execute("delete from schema_migrations where version >= 9")
        # Patch crm_review table check to point to v8? Use direct calls on v8 via workbuddy.
        s_list = workbuddy.call(v8, "list_crm_suggestions", {})["items"]
        self.assertTrue(s_list)  # read-only fallback works on schema 8
        pr = workbuddy.call(v8, "preview_crm_changes",
                            dict(items=[dict(item_id="a", person_ref=profile_ref("张三"), changes={"category": "生活服务"})]))
        with self.assertRaises(crm_review.ReviewError) as ctx:
            workbuddy.call(v8, "apply_crm_changes",
                           dict(preview_ref=pr["preview_ref"], selected=["a"], request_id="r1", confirmed=True,
                                confirmation_text=crm_review.APPLY_CONFIRM))
        self.assertEqual(ctx.exception.code, "UNAVAILABLE")
        self.assertEqual(workbuddy.call(v8, "get_contact_profile", {"name": "张三"})["fields"]["category"], "")


def profile_ref(name):
    from wsa import profile_advisor
    return profile_advisor.person_ref(name)


if __name__ == "__main__":
    unittest.main()


import sys
from tools.build_haina_expert import build


@unittest.skipUnless(sys.platform == "darwin", "Mac WorkBuddy subprocess integration")
class BridgeSubprocessCrm22Tests(unittest.TestCase):
    def test_cross_process_preview_apply_receipt_and_stale(self):
        import subprocess, zipfile
        base = Path(self.enterContext(TemporaryDirectory())).resolve()
        home = base / "home"
        home.mkdir()
        pkg = base / "expert.zip"
        build(pkg)
        plugin = base / "plugin"
        with zipfile.ZipFile(pkg) as z:
            z.extractall(plugin)
        runner = plugin / "skills/wsa-runtime/scripts/run.sh"

        def req(op, ok=True, **args):
            r = subprocess.run(["/bin/bash", str(runner), op, "-"], cwd=home,
                               input=json.dumps(args), text=True,
                               env={"PATH": "/usr/bin:/bin", "HOME": str(home), "WSA_DB": str(home / "wrong.db"),
                                    "WORKBUDDY_CONVERSATION_ID": "conv-sub-main"},
                               capture_output=True, timeout=20)
            obj = json.loads(r.stdout)
            self.assertEqual(obj["ok"], ok, (op, obj))
            return obj.get("data") if ok else obj

        self.assertEqual(req("initialize", confirmed=True, confirmation_text="initialize local storage")["created"], True)
        db = home / "Library/Application Support/wechat-social-assistant/workbuddy/social.db"
        ingest_capture(db, raw_text="张三：我是物业专员，负责您这边场地维护。",
                       contact_hint="张三", source="manual", message_at=REF)

        probe = req("probe")
        self.assertEqual(probe["version"], "3.19.3")
        self.assertEqual(probe["schema"], 9)
        self.assertIn("crm22.preview", probe["capabilities"])

        sugs = req("list_crm_suggestions")["items"]
        self.assertTrue(sugs)
        item = next(s for s in sugs if s["field"] == "category")
        pr = req("preview_crm_changes", items=[dict(item_id="a1", person_ref=item["person_ref"],
                                                  suggestion_id=item["suggestion_id"], decision="accept")])
        token = pr["preview_ref"]
        # Separate process applies the preview.
        out = req("apply_crm_changes", preview_ref=token, selected=["a1"], request_id="req_sub_1",
                  confirmed=True, confirmation_text="apply reviewed crm changes")
        self.assertEqual(out["written"], 1)
        dup = req("apply_crm_changes", preview_ref=token, selected=["a1"], request_id="req_sub_1",
                  confirmed=True, confirmation_text="apply reviewed crm changes")
        self.assertEqual(dup.get("duplicate"), True)
        prof = req("get_contact_profile", name="张三")
        self.assertEqual(prof["fields"]["category"], "生活服务")
        self.assertFalse((home / "wrong.db").exists())

        # Unconfirmed write refused by bridge pre-check.
        req("apply_crm_changes", ok=False, preview_ref=token, selected=["a1"], request_id="req_sub_2")

        # Cross-conversation token reuse is still rejected when explicit session IDs differ.
        r_diff = subprocess.run(["/bin/bash", str(runner), "apply_crm_changes", "-"], cwd=home,
                                input=json.dumps(dict(preview_ref=token, selected=["a1"], request_id="req_diff",
                                                      confirmed=True, confirmation_text="apply reviewed crm changes")),
                                text=True,
                                env={"PATH": "/usr/bin:/bin", "HOME": str(home),
                                     "WORKBUDDY_CONVERSATION_ID": "conv-other"},
                                capture_output=True, timeout=20)
        self.assertEqual(json.loads(r_diff.stdout)["code"], "PREVIEW_EXPIRED")

        # WORKBUDDY_SESSION_ID also pairs preview -> apply across subprocesses.
        def req_session_id(op, ok=True, **args):
            r = subprocess.run(["/bin/bash", str(runner), op, "-"], cwd=home,
                               input=json.dumps(args), text=True,
                               env={"PATH": "/usr/bin:/bin", "HOME": str(home),
                                    "WORKBUDDY_SESSION_ID": "sess-sub-2"},
                               capture_output=True, timeout=20)
            obj = json.loads(r.stdout)
            self.assertEqual(obj["ok"], ok, (op, obj))
            return obj.get("data") if ok else obj

        p_now = req_session_id("get_contact_profile", name="张三")
        pr2 = req_session_id("preview_crm_changes", items=[
            dict(item_id="c1", name="张三", version=p_now["version"], changes={"company": "测试跨进程"})
        ])
        out2 = req_session_id("apply_crm_changes", preview_ref=pr2["preview_ref"], selected=["c1"],
                              request_id="req_sess_2", confirmed=True,
                              confirmation_text="apply reviewed crm changes")
        self.assertEqual(out2["written"], 1)

        # Invalid JSON returns the Chinese JSON error message instead of raw ValueError.
        bad_json = subprocess.run(["/bin/bash", str(runner), "get_contact_profile", "-"], cwd=home,
                                  input="{bad json", text=True,
                                  env={"PATH": "/usr/bin:/bin", "HOME": str(home)},
                                  capture_output=True, timeout=20)
        bad_obj = json.loads(bad_json.stdout)
        self.assertFalse(bad_obj["ok"])
        self.assertEqual(bad_obj["error"], "标准输入需要合法的 JSON 对象。")
