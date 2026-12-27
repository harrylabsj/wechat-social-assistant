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

    def test_meeting_agreement_is_not_pending_or_completed(self):
        self.add("我：下周见面讨论一下？")
        self.add("张三：我都行，到时看您时间。")
        self.add("我：好，那就下周二上午10点，老地方星巴克。")
        self.add("我：星巴克（示例中心店）")
        self.assertTrue(self.tasks(status="candidate"))
        self.add("张三：好旳")
        before=self.db.read_bytes()
        item=self.one(status="scheduled")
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
        self.assertTrue(all(t["actor"]=="unknown" and t["status"]=="candidate" for t in self.tasks()))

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
