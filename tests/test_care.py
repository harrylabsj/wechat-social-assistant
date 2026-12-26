import _env_guard  # noqa: F401

import json
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from wsa import care, crm, feedback, group_friends, maintenance, workbuddy
from wsa.store import connect, ingest_capture, init_db


class CareTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())).resolve() / "social.db"
        init_db(self.db, upgrade=True)
        self.now = datetime.now().astimezone().replace(microsecond=0)

    def stamp(self, days):
        return (self.now - timedelta(days=days)).isoformat()

    def add(self, name="张三", days=40, text="最近在研究经营报表", *, dated=True):
        stamp = self.stamp(days)
        ingest_capture(self.db, raw_text=name+"："+text, contact_hint=name, source="manual",
                       captured_at=stamp, message_at=stamp if dated else None, interaction_at=None, distinct=True)

    def set_profile(self,name="张三",**fields):
        version=workbuddy.call(self.db,"get_contact_profile",{"name":name})["version"]
        workbuddy.call(self.db,"update_contact_profiles",dict(confirmed=True,confirmation_text=crm.CONFIRM,
            changes=[dict(name=name,version=version,**fields)]))

    def get(self,**data):
        return maintenance.maintenance_due(self.db,data,now=self.now+timedelta(seconds=2))

    def one(self,name="张三"):
        return self.get(name=name)["detail"]

    def record(self,action,**kwargs):
        return workbuddy.call(self.db,"feedback",dict(person_name="张三",action=action,
            confirmed=True,confirmation_text="record local feedback",**kwargs))

    def test_private_rhythm_independent_days_and_priority(self):
        for day in (18,15,12,9):
            self.add(days=day)
        self.add(days=9,text="门店运营")
        self.set_profile(priority="核心")
        r=self.one()
        self.assertEqual(r["usual_gap_days"],3)
        self.assertEqual(r["health_state"],"cooling")
        self.assertEqual(r["cadence_days"],7)
        self.assertTrue(r["evidence_id"])
        self.assertIn(r["topic"],r["draft"])
        self.assertEqual(self.get(state="important")["total"],1)
        self.assertEqual(self.get(state="cooling")["total"],1)
        self.assertEqual(self.get(state="due_soon")["total"],0)

    def test_important_and_soon_filters(self):
        self.add(days=12)
        self.set_profile(priority="重要")
        self.assertEqual(self.one()["health_state"],"due_soon")
        self.assertEqual(self.get(include_soon=False)["due_soon"],[])
        self.assertFalse(self.one()["draft"])
        self.set_profile(cadence_days=0)
        self.assertEqual(self.one()["health_state"],"exempt")
        self.assertEqual(self.get()["total"],0)

    def test_feedback_is_per_person_bounded_and_reversible(self):
        self.add(days=65)
        self.add("李四",days=65)
        for _ in range(3):
            self.record("too_pushy")
        self.assertEqual(self.one()["cadence_days"],45)
        self.assertIn("有空再聊",self.one()["draft"])
        self.assertEqual(self.one("李四")["cadence_days"],30)
        self.set_profile(cadence_days=9)
        self.assertEqual(self.one()["cadence_days"],9)
        self.record("good_draft")
        self.assertEqual(self.one()["tone"],"standard")
        self.assertEqual(self.one()["cadence_days"],9)
        self.record("mark_done")
        self.assertEqual(self.one()["health_state"],"healthy")
        self.assertEqual(self.one()["days_since_last"],65)
        self.assertEqual(self.get()["total"],1)

    def test_confirmed_date_and_clear_never_rewrite_chat(self):
        self.add(dated=False)
        self.assertEqual(self.one()["health_state"],"unknown_time")
        with self.assertRaises(ValueError):
            self.record("contacted",contacted_on=self.stamp(-1)[:10])
        with self.assertRaises(ValueError):
            workbuddy.call(self.db,"feedback",dict(person_name="张三",action="contacted",contacted_on=self.stamp(10)[:10]))
        self.record("contacted",contacted_on=self.stamp(8)[:10])
        self.assertEqual(self.one()["time_source"],"confirmed_contact")
        self.assertEqual(self.one()["days_since_last"],8)
        self.record("clear_contacted")
        self.assertEqual(self.one()["health_state"],"unknown_time")
        with connect(self.db) as c:
            self.assertIsNone(c.execute("select interaction_at from capture_interactions").fetchone()[0])
            self.assertEqual(c.execute("select count(*) from captures").fetchone()[0],1)

    def test_estimated_date_never_promoted_to_a_draft(self):
        card=dict(name="张三",priority="核心")
        e=dict(kind="text",direction="incoming",summary="经营报表",evidence_id="m1",
               time_anchor=self.stamp(60),time_basis="inferred_year",captured_at=self.stamp(0))
        r=care.describe(card,[e],{},self.now)
        self.assertEqual((r["health_state"],r["due_state"],r["draft"]),("review","cooling",""))
        self.assertEqual(r["action"],"verify_date")
        self.assertEqual(care.describe(card,[dict(e,time_basis="inferred_day")],{},self.now)["health_state"],"unknown_time")
        self.assertNotIn("evidence_id",care.public(r))

    def test_group_and_hidden_contacts_not_promoted(self):
        self.add(days=45)
        msg=group_friends.GroupFriendMessage("张三","张三","来聊聊招聘","群甲")
        group_friends.ingest_group_friend_messages(self.db,[msg],captured_at=self.stamp(0))
        self.assertEqual(self.one()["days_since_last"],45)
        self.assertEqual(self.one()["topic"],"经营报表")
        workbuddy.call(self.db,"set_contact_visibility",dict(name="张三",visible=False,confirmed=True,
                       confirmation_text=crm.VISIBILITY_CONFIRM))
        self.assertFalse(self.get()["items"])
        with self.assertRaises(ValueError):
            self.record("contacted",contacted_on=self.stamp(0)[:10])

    def test_morning_is_read_only_and_respects_quiet_and_snooze(self):
        self.add()
        before=self.db.read_bytes()
        digest=maintenance.daily_followup_digest(self.db,now=self.now)
        self.assertEqual([r["name"] for r in digest["maintenance_picks"]],["张三"])
        self.assertEqual(self.db.read_bytes(),before)
        self.record("snooze",until_at=self.stamp(-2))
        self.assertFalse(maintenance.daily_followup_digest(self.db,now=self.now)["maintenance_picks"])
        later=self.now+timedelta(days=3)
        self.assertEqual(maintenance.maintenance_due(self.db,now=later)["total"],1)
        self.record("do_not_contact")
        self.assertEqual(maintenance.maintenance_due(self.db,now=later)["total"],0)

    def test_decline_sensitive_open_request_and_wrong_person(self):
        self.add(text="经营报表暂不考虑")
        self.add("李四",text="跑步之后住院了")
        self.add("王五",text="请提交经营报表")
        self.assertEqual(self.get()["total"],0)
        self.assertTrue(all(not row["draft"] for row in self.get(state="review")["items"]))
        self.record("wrong_person")
        self.assertIn("归属",self.one()["reason"])

    def test_scope_and_limits(self):
        self.add(days=45)
        self.add("李四",days=40)
        self.set_profile(priority="重要",category="同事")
        self.assertEqual(self.get(priority="重要",category="同事")["total"],1)
        self.assertTrue(self.get(limit=1)["more"])
        self.assertEqual(self.get(limit=1)["items"][0]["name"],"张三")
        for args in (dict(limit=False),dict(state="invalid"),dict(priority="错误"),dict(category=3)):
            with self.assertRaises(ValueError):
                self.get(**args)
