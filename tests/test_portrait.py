import _env_guard  # noqa: F401

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from wsa import crm, crm_review, group_friends, local_extract, local_model, portrait, workbuddy
from wsa.contact_directory import read_directory
from wsa.store import ingest_capture, init_db


class PortraitTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())).resolve() / "social.db"
        init_db(self.db, upgrade=True)
        self.add("张三：我在星河有限公司担任产品总监。我从事零售行业。我常驻上海。")

    def add(self, text, name="张三"):
        ingest_capture(self.db, raw_text=text, contact_hint=name, source="manual")

    def profile(self, **kw):
        return workbuddy.call(self.db, "get_contact_profile", dict(name="张三", portrait=True, **kw))

    def preview(self, **kwargs):
        return workbuddy.call(self.db, "preview_crm_changes", {"items":[dict(name="张三", **kwargs)]})

    def apply(self, p, rid="one"):
        return workbuddy.call(self.db, "apply_crm_changes", dict(
            preview_ref=p["preview_ref"], selected=["i1"], request_id=rid, confirmed=True,
            confirmation_text=crm_review.APPLY_CONFIRM))

    def test_new_fields_only_by_review_and_clear_is_respected(self):
        snap = self.db.read_bytes()
        q = workbuddy.call(self.db, "query_crm", {"view":"profiles"})
        self.assertEqual(q["total"], 1)
        result = self.profile()
        fields = {c["field"]: c for c in result["profile_candidates"]}
        self.assertEqual({k:v["value"] for k,v in fields.items()},
                         dict(company="星河有限公司", role="产品总监", industry="零售", region="上海"))
        self.assertFalse(result["fields"]["industry"])
        p = self.preview(candidate_ref=fields["industry"]["candidate_ref"])
        self.assertEqual(p["items"][0]["evidence_refs"], [fields["industry"]["evidence_id"]])
        self.assertEqual(self.db.read_bytes(),snap)
        self.assertEqual(self.apply(p)["written"], 1)
        self.assertTrue(self.apply(p)["duplicate"])
        self.assertEqual(self.profile()["portrait"]["confirmed"]["industry"],"零售")
        self.apply(self.preview(undo_latest=True), "undo")
        self.assertNotIn("industry",[x["field"] for x in self.profile()["profile_candidates"]])

    def test_changed_evidence_invalidates_preview_and_preserves_old_value(self):
        old = self.profile()
        ref = next(x for x in old["profile_candidates"] if x["field"]=="company")
        p = self.preview(candidate_ref=ref["candidate_ref"])
        self.add("张三：我现在就职于新城集团。")
        with self.assertRaises(crm_review.ReviewError):
            self.apply(p)
        new = next(x for x in self.profile()["profile_candidates"] if x["field"]=="company")
        self.assertEqual(new["value"], "新城集团")
        self.assertTrue(new["conflict"])
        self.assertEqual(new["history"][0]["value"],"星河有限公司")
        self.assertFalse(self.profile()["fields"]["company"])
        self.apply(self.preview(changes={"company":"手动公司"}), "manual")
        self.assertEqual(self.profile()["fields"]["company"],"手动公司")

    def test_exclude_unattributed_group_quoted_and_third_party(self):
        self.add("我：我在别的公司工作\n我现在常驻重庆\n张三：我以前在其他公司工作。\n张三：你是总经理吗？")
        group_friends.ingest_group_friend_messages(self.db,[
            group_friends.GroupFriendMessage("张三","张三","我常驻深圳。希望试用金卡。","项目群")])
        self.add("张三：[引用：我在无关公司工作] 收到")
        result = self.profile()
        self.assertNotIn("金卡",str(result["portrait"]))
        self.assertFalse(any(c["conflict"] for c in result["profile_candidates"]))
        self.assertNotIn("无关公司",str(result["profile_candidates"]))

    def test_refresh_and_cancellation(self):
        self.add("张三：我想了解AI报表，能否安排演示？")
        result = self.profile()["portrait"]
        self.assertEqual(result["stage"]["label"], "推进中")
        self.assertTrue(result["need"]["evidence_id"])
        self.assertEqual(result["next_step"]["source"], "建议")
        self.add("我：我会安排")
        self.assertIsNone(self.profile()["portrait"]["next_step"])
        self.add("张三：暂时不需要了")
        later = self.profile()["portrait"]
        self.assertNotEqual(result["evidence_version"],later["evidence_version"])
        self.assertIsNone(later["need"])
        self.assertIsNone(later["next_step"])

    def test_ai_selects_only_real_evidence_and_falls_back(self):
        self.add("张三：我需要报价。")
        with patch.object(local_extract,"_ollama_json",return_value={"selected":[1]}) as model:
            result = self.profile(provider="ollama")["portrait"]
            self.assertEqual(result["source"],"ollama")
            self.assertNotIn("张三",str(model.call_args.args[1]))
            self.assertEqual(result["need"]["excerpt"],"我需要报价。")
        for bad in ({"selected":[999]}, {"selected":[True]}, {"selected":[1],"write":"x"}):
            with patch.object(local_extract,"_ollama_json",return_value=bad):
                self.assertTrue(self.profile(provider="ollama")["portrait"]["fallback"])
        with patch.object(local_model,"_apple",side_effect=local_model.Unavailable("disabled")):
            self.assertTrue(self.profile(provider="apple")["portrait"]["fallback"])
        with self.assertRaises(ValueError):
            self.profile(provider="remote")

    def test_no_outreach_when_paused_and_no_profile_for_hidden(self):
        self.add("张三：能否安排演示？")
        workbuddy.call(self.db, "feedback", dict(person_name="张三", action="do_not_contact",
                       confirmed=True,confirmation_text="record local feedback"))
        self.assertTrue(self.profile()["portrait"]["outreach_paused"])
        self.assertIsNone(self.profile()["portrait"]["next_step"])
        workbuddy.call(self.db,"set_contact_visibility",dict(name="张三",visible=False,
                       confirmed=True,confirmation_text=crm.VISIBILITY_CONFIRM))
        self.assertEqual(workbuddy.call(self.db,"query_crm",{"view":"profiles"})["total"],0)
        with self.assertRaises(ValueError):
            self.profile()

    def test_card_changes_expose_labels_only(self):
        from wsa.store import connect
        with connect(self.db) as conn:
            conn.execute("create table contact_friend_card_events(id integer primary key, card_id, changed_at, changed_fields, action, before_json)")
            conn.execute("insert into contact_friend_card_events values(1,'card','2026-12-21',?,'update','private')",
                         (json.dumps(["phone","nickname","memo"]),))
            self.assertEqual(portrait.card_changes(conn,"card"),[dict(changed_at="2026-12-21",fields=["电话","昵称"])])
            self.assertFalse(portrait.card_changes(conn,"other"))

    def test_mixed_role_and_referral(self):
        self.add("张三：我是星河有限公司的产品总监。客户在星河集团担任总经理。")
        fields = {x["field"]:x["value"] for x in self.profile()["profile_candidates"]}
        self.assertEqual(fields["role"],"产品总监")
        self.assertEqual(fields["company"],"星河有限公司")

    def test_alias_suggestions_require_review(self):
        self.add("李四：收到。", "李四")
        for name in ["张三","李四"]:
            prof = workbuddy.call(self.db,"get_contact_profile",dict(name=name))
            workbuddy.call(self.db,"update_contact_profiles",dict(confirmed=True,confirmation_text=crm.CONFIRM,
                changes=[dict(name=name,version=prof["version"],wechat_id="demo_alpha")]))
        self.assertEqual(self.profile()["alias_candidates"][0]["name"],"李四")
        self.assertEqual(len(read_directory(self.db)["crm"]["contacts"]),2)
        self.assertFalse(portrait.identities([dict(name="张三",wechat_id="a"),dict(name="李四",wechat_id="b")],
            [dict(nickname="张三", remark="李四",wechat_id="b")]))
