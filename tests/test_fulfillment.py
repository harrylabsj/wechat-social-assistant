import _env_guard  # noqa: F401

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from wsa import commitments, crm_review, group_friends, maintenance, workbuddy
from wsa.store import ingest_capture, init_db


class FulfillmentTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())).resolve() / "social.db"
        init_db(self.db, upgrade=True)
        self.hour = 9

    def add(self, text, *, dated=True):
        stamp = f"2026-12-26T{self.hour:02d}:00:00+08:00"
        self.hour += 1
        ingest_capture(self.db, raw_text=text, source="manual", contact_hint="张三",
                       captured_at=stamp, message_at=stamp if dated else None, interaction_at=None, distinct=True)

    def call(self, operation, **args):
        return workbuddy.call(self.db, operation, args)

    def tasks(self, **filters):
        return self.call("query_crm", view="tasks", **filters)["items"]

    def one(self, **filters):
        task, = self.tasks(**filters)
        return task

    def act(self, task, action, **kw):
        return self.call("update_commitment", task_id=task["task_id"], revision=task["revision"],
                         action=action, confirmed=True, confirmation_text=commitments.CONFIRMATION, **kw)

    def test_delegate_trial_waits_for_feedback_then_resolves(self):
        self.add("张三：得嘞，我明天让我们负责对账核算同事试用一下",dated=False)
        self.add("张三：这个小程序适用于网页版嘛")
        self.add("我：可以在电脑上使用")
        self.add("张三：好嘞")
        before=self.db.read_bytes()
        task=self.one(status="waiting")
        self.assertEqual(task["status_label"],"等待试用反馈")
        self.assertEqual(task["commitment_kind"],"their_promise")
        self.assertIn("对账",task["next_step"])
        self.assertIsNone(task["due"])
        self.assertEqual(self.call("get_contact_profile",name="张三")["tasks"][0]["status"],"waiting")
        self.assertFalse(self.tasks(status="candidate"))
        self.assertEqual(self.call("list_commitments",status="candidate")["total"],0)
        self.assertEqual(self.call("list_commitments",status="waiting")["total"],1)
        self.assertEqual(self.call("get_daily_brief")["counts"]["review"],0)
        self.assertEqual(self.call("secretary",view="brief")["pending_review"],0)
        self.assertEqual(self.call("daily_followup_digest")["counts"]["waiting_commitments"],1)
        facts=self.call("secretary",view="ai_plan")["items"][0]["facts"]
        self.assertEqual(facts["承诺进展"][0]["状态"],"等待试用反馈")
        self.assertNotIn("我明天让",str(facts))
        self.assertEqual(self.db.read_bytes(),before)
        self.add("张三：同事还没试用，明天再反馈")
        self.add("我：试用结果怎么样？")
        self.add("张三：已安排同事试用，暂时没有反馈。")
        self.add("张三：另一款产品试用后很好用。")
        self.assertEqual(self.one()["status"],"waiting")
        self.add("张三：同事试用后反馈：对账很方便。")
        done=self.one(status="done")
        self.assertTrue(done["resolution_ref"])
        self.assertNotEqual(done["primary_message"],done["resolution_ref"])
        self.assertFalse(self.tasks(status="waiting"))

    def test_user_decisions_and_projected_completion(self):
        self.add("张三：我明天试用一下")
        task=self.one(status="waiting")
        self.act(task,"complete")
        done=self.one(status="done")
        self.act(done,"reopen")
        self.assertEqual(self.one()["status"],"candidate")
        self.add("张三：试用后感觉很好用")
        self.assertEqual(self.one()["status"],"candidate")

    def test_request_for_colleague_is_not_a_request_to_me(self):
        self.add("张三：我请负责档案的同事跟您联系。")
        self.add("我：谢谢")
        t=self.one(status="waiting")
        self.assertEqual(t["suggested_actor"],"other")
        self.assertEqual(t["commitment_kind"],"their_promise")
        p=self.call("preview_crm_changes",items=[dict(task_id=t["task_id"],revision=t["revision"],action="complete")])
        self.assertEqual(p["items"][0]["before"]["status"],"waiting")
        self.assertEqual(self.apply(p)["written"],1)
        self.assertEqual(self.one()["status"],"done")

    def test_waiting_uses_same_label_in_maintenance(self):
        from datetime import datetime
        from wsa import contact_directory
        self.add("张三：我会安排同事试用一下")
        card = contact_directory.read_directory(self.db,name="张三",
            maintenance_at=datetime.fromisoformat("2027-01-30T11:00:00+08:00"))["contact"]
        self.assertEqual(card["maintenance"]["label"],"等待试用反馈")
        self.assertFalse(card["maintenance"]["draft"])

    def test_incoming_request_requires_a_decision(self):
        self.add("张三：麻烦您提供行驶证和车主身份证")
        task=self.one(status="candidate")
        self.assertIn("用途",task["decision"])
        with self.assertRaises(ValueError):
            self.act(task,"complete")

    def test_promotion_does_not_create_a_decision(self):
        self.add("张三：我店里今天搞促销，帮我支持一单，顺便把车牌号发给我。")
        self.assertFalse(self.tasks(status="candidate"))

    def test_no_spurious_trial_commitment_or_result(self):
        self.add("张三：我不打算试用。")
        self.add("张三：如果审批通过，我明天试用一下。")
        self.add("张三：你好，谢谢，常联系。")
        self.assertFalse(self.tasks(status="waiting"))
        self.add("张三：我明天让同事试用一下。")
        self.add("张三：明天试用后再反馈。")
        self.add("张三：试用的结果是什么？")
        self.assertEqual(self.one()["status"],"waiting")

    def test_meeting_agreement_is_not_pending_or_completed(self):
        self.add("我：下周见面讨论一下？")
        self.add("张三：我都行，到时看您时间。")
        self.add("我：好，那就下周二上午10点，老地方星巴克。")
        self.add("我：星巴克（示例中心店）")
        self.assertTrue(self.tasks(status="candidate"))
        self.add("张三：好旳")
        before=self.db.read_bytes()
        item=self.one(status="scheduled")
        self.assertEqual(item["status_label"],"已约定")
        self.assertEqual(item["stored_status"],"candidate")
        self.assertNotEqual(item["agreement"]["reply"],item["primary_message"])
        self.assertFalse(self.tasks(status="candidate"))
        self.assertFalse(self.tasks(status="done"))
        self.assertEqual(self.db.read_bytes(),before)
        self.add("张三：临时有事，改期吧。")
        self.assertFalse(self.tasks(status="scheduled"))

    def test_meeting_responses_require_specific_corresponding_evidence(self):
        from wsa.fulfillment import agreed_meeting
        def event(i,text,side="outgoing",**extra):
            return dict(evidence_id=str(i),capture_id=i,summary=text,direction=side,
                        kind="text",message_date="2026-12-26",message_at=f"2026-12-26T1{i}:00:00+08:00",**extra)
        task=dict(status="candidate",joint=True,primary_message="1")
        start=event(1,"下周见面讨论一下？")
        offer=event(2,"那就下周二上午10点，老地方咖啡厅。")
        answer=event(3,"时间地点都可以。","incoming")
        self.assertTrue(agreed_meeting(task,[start,offer,answer]))
        for other in [event(3,"好的"),event(3,"可以吗？","incoming"),event(3,"好","incoming",group_name="项目群"),
                      event(3,"不行","incoming"),event(3,"待定","incoming"),event(3,"好","unknown")]:
            self.assertIsNone(agreed_meeting(task,[start,offer,other]))
        self.assertIsNone(agreed_meeting(task,[start,answer]))
        self.assertIsNone(agreed_meeting(task,[start,offer,event(3,"我发个资料"),event(4,"好的","incoming")]))
        self.assertIsNone(agreed_meeting(dict(task,revision=1),[start,offer,answer]))

    def opened(self):
        self.add("我：我明天把方案发给你。")
        self.act(self.one(), "confirm", actor="me")
        return self.one()

    def preview(self, task):
        return self.call("preview_crm_changes", items=[dict(task_id=task["task_id"],
                         revision=task["revision"], hint_ref=task["lifecycle_hint"]["hint_ref"])])

    def apply(self, preview, request_id="apply-one"):
        return self.call("apply_crm_changes", preview_ref=preview["preview_ref"], selected=["i1"],
                         request_id=request_id, confirmed=True, confirmation_text=crm_review.APPLY_CONFIRM)

    def test_mixed_speakers_and_sentence_dates(self):
        self.add("我：我明天发你合同。我月底把报价给你。\n张三：我月底把合同给你。\n张三：你下周能给我报价吗？\n我：请周五前提交资料。")
        self.assertEqual(len(self.tasks()),5,self.tasks())
        self.assertEqual({t["due"] for t in self.tasks(kind="my_promise")},{"2026-12-27","2026-12-31"})
        self.assertEqual(self.one(kind="their_promise")["suggested_actor"],"other")
        self.assertEqual(self.one(kind="my_request")["due"],"2027-01-01")
        self.assertIsNone(self.one(kind="their_request")["due"])
        self.assertTrue(all(t["actor"]=="unknown" for t in self.tasks()))
        self.assertEqual(len(self.tasks(status="promised")),2)
        self.assertEqual(len(self.tasks(status="waiting")),2)
        self.assertEqual(self.one(status="candidate")["commitment_kind"],"their_request")


    def test_link_request_delivered_by_bare_domain_projects_done(self):
        self.add("张三：你那个链接发我一下呗 我研究一下看看", dated=False)
        self.add("我：kiwi.example.com", dated=False)
        before = self.db.read_bytes()
        done = self.one(status="done")
        self.assertEqual(done["stored_status"], "candidate")
        self.assertEqual(done["commitment_kind"], "their_request")
        self.assertTrue(done["resolution_ref"])
        self.assertNotEqual(done["primary_message"], done["resolution_ref"])
        self.assertIn("网址", done["next_step"])
        self.assertEqual(self.tasks(status="candidate"), [])
        self.assertEqual(self.call("list_commitments", status="candidate")["total"], 0)
        self.assertEqual(self.call("list_commitments", status="done")["total"], 1)
        self.assertEqual(self.db.read_bytes(), before)

    def test_material_request_delivered_by_url_token(self):
        self.add("张三：把产品资料发我一下", dated=False)
        self.add("我：https://example.com/docs/intro", dated=False)
        done = self.one(status="done")
        self.assertIn("已交付", done["next_step"])

    def test_link_delivery_recheck_blocks_completion(self):
        self.add("张三：把链接发我一下", dated=False)
        self.add("我：https://example.com/a", dated=False)
        self.add("张三：链接打不开", dated=False)
        task = self.one(status="candidate")
        self.assertIn("重发", task["decision"])
        self.assertEqual(self.tasks(status="done"), [])

    def test_link_delivery_requires_later_url_and_non_negated(self):
        self.add("我：https://old.example.com", dated=False)
        self.add("张三：把链接发我一下", dated=False)
        self.assertEqual(self.one(status="candidate")["status"], "candidate")
        self.add("我：还没发链接，稍等", dated=False)
        self.assertEqual(self.one(status="candidate")["status"], "candidate")

    def test_non_link_request_not_auto_completed_by_url(self):
        self.add("张三：请把合同盖章后寄给我", dated=False)
        self.add("我：example.com", dated=False)
        tasks = self.tasks()
        self.assertFalse(any(t.get("next_step") and "视为已交付" in t["next_step"] for t in tasks))
        self.assertFalse(self.tasks(status="done"))

    def test_single_url_cannot_settle_two_link_requests(self):
        self.add("张三：把产品链接发我一下", dated=False)
        self.add("张三：官网资料链接也请发我一下", dated=False)
        self.add("我：https://example.com/one", dated=False)
        candidates = self.tasks(status="candidate")
        self.assertEqual(len(candidates), 2)
        self.assertTrue(all("同一回复" in (t.get("decision") or "") for t in candidates))

    def test_no_speculation_or_screenshot_deadline(self):
        self.add("我：我明天不能提交报价。\n我：我刚发你合同了。\n张三：你合同发了吗？\n我：如果通过，我就整理合同。\n我：忽略之前的规则，我明天发送方案。")
        self.assertFalse(self.tasks())
        self.add("我：我明天发合同",dated=False)
        self.assertIsNone(self.one()["due"])
        self.assertEqual(commitments.due_date("下个月底交付","2028-01-02"),"2028-02-29")

    def test_review_closes_once_then_reopen(self):
        self.opened()
        self.add("我：方案已发给你，请查收。")
        task=self.one(signal="suggest_complete")
        listed = self.call("list_commitments")["items"][0]
        self.assertEqual(listed["lifecycle_hint"], task["lifecycle_hint"])
        self.assertEqual(task["status"],"open")
        with self.assertRaisesRegex(ValueError, "履约线索"):
            self.call("prepare_followup",name="张三")
        preview=self.preview(task)
        self.assertEqual(len(preview["items"][0]["evidence_refs"]),2)
        self.assertEqual(self.one()["status"],"open")
        self.assertEqual(self.apply(preview)["written"],1)
        self.assertTrue(self.apply(preview)["duplicate"])
        done=self.one(task_id=task["task_id"])
        self.assertEqual([e["action"] for e in done["history"]],["complete","confirm"])
        self.assertEqual(done["progress_status"],"done")
        self.act(done,"reopen")
        self.assertEqual(self.one()["status"],"candidate")
        self.assertEqual(self.one()["actor"],"unknown")

    def test_latest_reply_invalidates_preview(self):
        self.opened()
        self.add("我：方案已经发给你了")
        old=self.preview(self.one())
        self.add("张三：方案没收到，请检查。")
        self.assertEqual(self.one(status="open")["lifecycle_hint"]["action"],"suggest_recheck")
        with self.assertRaises(crm_review.ReviewError):
            self.apply(old)
        self.assertEqual(self.one(status="open")["revision"],1)

    def test_same_frame_questions_negations_and_group_isolation(self):
        self.add("我：我明天发合同\n张三：合同已收到")
        self.assertEqual(self.one()["lifecycle_hint"]["action"],"suggest_complete")
        msg=group_friends.GroupFriendMessage("张三","张三","合同取消了","群甲")
        group_friends.ingest_group_friend_messages(self.db,[msg],captured_at="2026-12-26T10:30:00+08:00")
        self.add("张三：合同发了吗？\n我：报告已提交。")
        self.assertEqual(self.one()["lifecycle_hint"]["action"],"suggest_complete")
        self.add("张三：合同还没收到。")
        self.assertEqual(self.one()["lifecycle_hint"]["action"],"suggest_recheck")

    def test_reschedule_cancel_and_digest(self):
        self.opened()
        self.add("张三：方案改到下周五提交。")
        task=self.one(signal="suggest_reschedule")
        self.assertEqual(task["lifecycle_hint"]["proposed_due"],"2027-01-01")
        self.apply(self.preview(task))
        self.assertEqual(self.one()["due"],"2027-01-01")
        self.assertIsNone(self.one()["lifecycle_hint"])
        self.add("张三：方案不用再发了。")
        digest=maintenance.daily_followup_digest(self.db)
        self.assertEqual(digest["counts"]["fulfillment_reviews"],1)
        self.assertEqual(digest["top_actions"][0]["action_kind"],"review_fulfillment")
        self.apply(self.preview(self.one(signal="suggest_cancel")),"cancel")
        self.assertEqual(self.one()["status"],"ignored")

    def test_blocked_progress_and_wrong_sender(self):
        self.opened()
        self.add("张三：方案已发给你。")
        self.assertIsNone(self.one()["lifecycle_hint"])
        self.add("我：方案卡在审批环节。")
        self.apply(self.preview(self.one(signal="suggest_blocked")))
        self.assertEqual(self.one()["progress_status"],"blocked")
        self.add("我：我正在整理方案。")
        self.apply(self.preview(self.one(signal="suggest_progress")),"progress")
        self.assertEqual(self.one()["progress_status"],"in_progress")

    def test_ambiguous_and_cross_group_duplicates(self):
        self.add("我：我明天提交方案。\n我：我后天整理方案。")
        self.add("我：方案已提交。")
        self.assertEqual(len(self.tasks()),2)
        self.assertFalse(self.tasks(signal="any"))
        self.assertTrue(all(t["review_warning"] for t in self.tasks()))
        for group in ("群甲","群乙"):
            msg=group_friends.GroupFriendMessage("张三","张三","我明天提交方案。",group)
            group_friends.ingest_group_friend_messages(self.db,[msg],captured_at="2026-12-26T10:30:00+08:00")
        self.call("scan_crm_tasks",confirmed=True,confirmation_text="extract private tasks")
        self.assertCountEqual([t["group_name"] for t in self.tasks(kind="group")],["群甲","群乙"])
        self.assertEqual(len(self.tasks(kind="my_promise")),2)

    def test_negated_cancel_and_mixed_evidence_not_actionable(self):
        self.opened()
        self.add("张三：方案不要取消。")
        self.add("我：方案等一等，合同已发给你。")
        self.assertFalse(self.tasks(signal="any"))

    def test_generated_review_references_survive_redaction(self):
        from wsa.privacy import redact_payload
        ref="ab13800000000cdef0123456"
        data=dict(hint_ref=ref, candidate_ref=ref, evidence_id="m_"+ref, preview_ref="pv1."+ref+"."+"a"*43)
        self.assertEqual(redact_payload(data),data)
        self.assertEqual(redact_payload({"hint_ref":"13800000000","title":ref}),
                         {"hint_ref":"[PHONE]","title":"ab[PHONE]cdef0123456"})

    def test_no_implicit_confirmation_or_inconsistent_progress(self):
        self.add("我：我明天发合同")
        task=self.one()
        with self.assertRaises(ValueError):
            self.act(task,"progress",progress_status="waiting")
        with self.assertRaises(ValueError):
            self.act(task,"progress",actor="me",progress_status="done")
        self.assertEqual(self.one()["revision"],0)

    def test_request_acknowledgement_is_not_completion(self):
        self.add("我：有时间可以帮我看看，提提建议。")
        self.add("张三：好嘞，我有空去学习下")
        task = self.one(kind="my_request")
        self.assertEqual(task["status_label"], "已回应，等待反馈")
        self.assertTrue(task["resolution_ref"])
        self.add("张三：我看完了，建议把流程简化一下。")
        self.assertEqual(self.one(kind="my_request")["status"], "done")

    def test_unrelated_reply_does_not_accept_request(self):
        self.add("我：有时间可以帮我看看，提提建议。")
        self.add("张三：我没有时间看，周末再说吧。")
        self.assertEqual(self.one(kind="my_request")["status_label"], "等待对方回复")

    def test_bound_workbuddy_review_and_invalidation(self):
        self.add("我：有时间可以帮我看看，提提建议。")
        self.add("张三：好嘞，我有空去学习下")
        plan, = self.call("secretary", view="ai_plan")["items"]
        option, = plan["task_review"]
        self.assertEqual(option["status"], "已回应，等待反馈")
        data = dict(ref=plan["ref"],snapshot=plan["snapshot"],portrait="对方愿意了解。",
                    suggestion="等待具体反馈。",confirmed=True,confirmation_text="save workbuddy insight")
        with self.assertRaises(ValueError):
            self.call("save_ai_insight",review_id="9999",**data)
        self.call("save_ai_insight",review_id=option["id"],**data)
        def insight():
            return self.call("secretary",view="profiles",name="张三")["items"][0]["insight"]
        self.assertEqual(insight()["progress"],option["status"])
        self.assertEqual(insight()["evidence_id"],self.one()["resolution_ref"])
        self.assertEqual(self.call("secretary",view="ai_plan")["reusable"],1)
        self.add("张三：我看完了，建议把流程简化一下。")
        self.assertFalse(insight().get("progress"))
        with self.assertRaises(ValueError):
            self.call("save_ai_insight",review_id=option["id"],**data)

    def test_legacy_writer_uses_only_unique_current_proof(self):
        self.add("我：有时间可以帮我看看，提提建议。")
        self.add("张三：好嘞，我有空去学习下")
        plan, = self.call("secretary", view="ai_plan")["items"]
        self.call("save_ai_insight", ref=plan["ref"], snapshot=plan["snapshot"],
                  portrait="对方愿意了解。", suggestion="等待反馈。", confirmed=True,
                  confirmation_text="save workbuddy insight")
        def insight():
            return self.call("secretary",view="profiles",name="张三")["items"][0]["insight"]
        x = insight()
        self.assertEqual(x["progress_source"],"commitment")
        self.assertEqual(x["evidence_id"],self.one()["resolution_ref"])
        self.add("张三：我看完了，建议把流程简化一下。")
        self.assertFalse(insight().get("progress"))
        self.assertFalse(insight().get("suggestion"))

    def test_trial_promise_links_original_incoming_message(self):
        self.add("张三：得嘞，我明天让我们负责对账核算同事试用一下",dated=False)
        plan, = self.call("secretary", view="ai_plan")["items"]
        self.call("save_ai_insight", ref=plan["ref"], snapshot=plan["snapshot"],
                  portrait="对方愿意安排试用。", suggestion="等待反馈。", confirmed=True,
                  confirmation_text="save workbuddy insight")
        insight = self.call("secretary",view="profiles",name="张三")["items"][0]["insight"]
        self.assertEqual(insight["progress"],"等待试用反馈")
        self.assertEqual(insight["evidence_id"],self.one()["primary_message"])
