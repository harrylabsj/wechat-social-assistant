import _env_guard  # noqa: F401

from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from wsa import speech_time as st, timeline, workbuddy, group_friends, store
from wsa.observations import OCRObservation


class TimeReconstructionTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.fromisoformat("2026-02-10T13:00:00+08:00")
        self.db = Path(self.enterContext(TemporaryDirectory())).resolve() / "social.db"
        store.init_db(self.db, upgrade=True)

    def frame(self, rows, seconds=0):
        points = [("搜索", .05, .96), ("张三", .25, .96), ("侧栏", .10, .66)] + rows + [("输入区", .3, .04)]
        obs = [OCRObservation(s, .99, x, y, .09, .018) for s,x,y in points]
        store.ingest_capture(self.db, raw_text="\n".join(o.text for o in obs), observations=obs,
            captured_at=(self.now + timedelta(seconds=seconds)).isoformat(),
            distinct=True, source="workbuddy-watch", interaction_at=None)

    def ask(self, **args):
        return workbuddy.call(self.db, "secretary", dict(view="time_audit", **args))

    def test_missing_prefix_and_clock_tail(self):
        self.frame([("历史首行",.3,.86), ("昨天",.58,.76), ("昨天的计划",.3,.66),
                    ("10:25",.58,.51), ("这个时间合适",.3,.33)])
        coverage = self.ask()["coverage"]
        self.assertEqual((coverage["total"],coverage["range_only"],coverage["unknown"]), (3,1,1))
        self.assertEqual(coverage["sources"]["segment_clock"],1)
        row, = self.ask(state="unknown")["items"]
        self.assertEqual(row["date_bounds"], dict(earliest=None,latest="2026-02-09"))
        self.assertFalse(row["estimated_date"])
        hit, = workbuddy.call(self.db,"search_messages",{"query":"这个时间合适"})["items"]
        self.assertEqual(hit["date_source"], "segment_clock")
        self.assertEqual(hit["estimated_hour"],10)
        self.assertIsNone(hit["message_at"])
        self.assertNotIn("_ink", hit)

    def test_separate_relative_date_and_calendar_conflict(self):
        for token, day in (("昨天","2026-02-09"),("前天","2026-02-08"),("周一","2026-02-09")):
            self.assertEqual(timeline.separator(token,self.now)[0],day)
        self.assertIsNone(timeline.separator("2月10日 15:00",self.now))
        self.assertIsNone(timeline.separator("2026年2月9日星期日 11:00",self.now))

    def test_reversed_clocks_are_not_assigned_today(self):
        self.frame([("昨天",.58,.83),("昨日记录",.3,.74),("12:10",.58,.67),("新记录甲",.3,.58),
                    ("09:10",.58,.48),("新记录乙",.3,.31)])
        self.assertEqual(self.ask()["coverage"]["unknown_reasons"],{"order_conflict":2})

    def test_first_seen_requires_static_neighbours(self):
        rows = [("第一个长消息",.3,.78),("第二个长消息",.3,.60)]
        self.frame(rows)
        self.frame(rows+[("新出现的来信",.3,.37)],5)
        item, = self.ask(state="estimated",source="first_seen")["items"]
        self.assertEqual(item["estimated_hour"],13)
        self.assertEqual(item["estimated_date"],"2026-02-10")
        self.assertNotIn("summary",item)

    def test_scroll_into_history_does_not_borrow_day(self):
        self.frame([("第一个长消息",.3,.78),("第二个长消息",.3,.60)])
        self.frame([("刚刚翻到的历史",.3,.81),("第一个长消息",.3,.65),("第二个长消息",.3,.47)],5)
        self.assertEqual(self.ask()["coverage"]["unknown_reasons"]["history_scroll"],1)

    def test_multiframe_vote_and_conflict(self):
        def pair(cid,day):
            return [dict(capture_id=cid, evidence_id=str(j), direction="incoming",summary=text,
                         capture_date="2026-02-10",time_basis="dated" if day else "unknown",
                         time_anchor=day) for j,text in enumerate(("这周的项目计划","上次那份报价单"))]
        for conflict in (False,True):
            dst=pair(2,None)
            frames=[(1,self.now,pair(1,"2026-02-06")),(1,self.now+timedelta(seconds=3),[]),
                    (1,self.now+timedelta(seconds=6),dst)]
            if conflict:
                frames.append((1,self.now+timedelta(seconds=8),pair(3,"2026-02-07")))
            st.enrich_overlaps(frames)
            if conflict:
                self.assertEqual(dst[0]["date_uncertainty"],"overlap_conflict")
                self.assertFalse(dst[0].get("estimated_date"))
            else:
                self.assertEqual(dst[0]["estimated_date"],"2026-02-06")

    def test_review_scores_prior_estimate_and_undo(self):
        self.frame([("09:30",.58,.81),("核对时间的消息",.3,.67)])
        before=self.ask()["coverage"]
        self.assertIsNone(before["agreement_percent"])
        sample=self.ask(state="sample")
        self.assertEqual(sample,self.ask(state="sample"))
        item,=sample["items"]
        def save(change):
            args=dict(items=[change])
            preview=workbuddy.call(self.db,"preview_workspace",args)
            return workbuddy.call(self.db,"apply_workspace",dict(args,preview_ref=preview["preview_ref"],
                confirmed=True,confirmation_text="apply reviewed workspace changes"))
        result=save(dict(kind="time",name="张三",evidence_id=item["evidence_id"],value="2026-02-09T09:30+08:00"))
        verified=self.ask(state="verified")
        self.assertEqual(verified["coverage"]["verified_samples"],1)
        self.assertEqual(verified["coverage"]["agreement_percent"],0)
        self.assertEqual(verified["coverage"]["within_hour_percent"],0)
        self.assertIsNone(verified["items"][0]["estimated_hour"])
        save(dict(kind="undo",batch=result["batch"]))
        self.assertEqual(self.ask()["coverage"],before)

    def test_empty_frame_and_repeated_short_replies(self):
        stream=timeline.Stream()
        def bubble(text,y):
            return timeline.Bubble(text,"incoming","",None,(1,),position=(.3,y))
        a,b=bubble("收到",.7),bubble("收到",.55)
        self.assertEqual(list(stream.delta(1,self.now,[a])),[a])
        self.assertFalse(list(stream.delta(1,self.now+timedelta(seconds=5),[])))
        self.assertEqual(list(stream.delta(1,self.now+timedelta(seconds=10),[a,b])),[b])

    def test_long_continuation_keeps_changed_suffix(self):
        overlap="项目的具体需求需要在本周把所有细节讨论清楚"
        left=timeline.Bubble("前文"+overlap,"incoming","",None,(0,),position=(.3,.19))
        right=timeline.Bubble(overlap+"再提交","incoming","",None,(0,),position=(.3,.81))
        s=timeline.Stream()
        list(s.delta(1,self.now,[left]))
        self.assertEqual([b.body for b in s.delta(1,self.now+timedelta(seconds=10),[right])],["再提交"])
        right.position=(.3,.22)
        self.assertIsNone(timeline._continuation(left,right))

    def test_group_repeated_ack_and_midnight(self):
        def add(day):
            msg=group_friends.GroupFriendMessage("张三","张三","收到","项目群","10:30")
            return group_friends.ingest_group_friend_messages(self.db,[msg,msg],captured_at=day)
        self.assertEqual(add("2026-02-09T12:00:00+08:00")["inserted"],2)
        self.assertEqual(add("2026-02-09T12:01:00+08:00")["duplicates"],2)
        self.assertEqual(add("2026-02-10T11:00:00+08:00")["inserted"],2)

    def test_top_only_history_clock_is_not_assigned_today(self):
        self.frame([("昨天",.58,.88),("历史记录",.30,.81),("10:25",.58,.72),("上半屏消息",.30,.61)])
        self.assertEqual(self.ask()["coverage"]["unknown"],1)

    def test_long_gap_needs_matching_pixels_for_both_neighbours(self):
        def pair(cid,day,ink):
            return [dict(capture_id=cid,evidence_id=str(i),capture_date="2026-02-10",summary=t,
                         direction="incoming",_ink=ink,time_basis="dated" if day else "unknown",
                         time_anchor=day) for i,t in enumerate(("需要整理资料","下周一起讨论方案"))]
        for ink, expected in (("a",True),("b",False),(None,False)):
            new=pair(2,None,ink)
            st.enrich_overlaps([(1,self.now,pair(1,"2026-02-03","a")),
                                (1,self.now+timedelta(minutes=11),new)])
            self.assertEqual(bool(new[0].get("estimated_date")),expected)

    def test_group_uncertain_label_and_side_clock(self):
        def group(label_conf):
            rows=[OCRObservation("张三",label_conf,.34,.83,.06,.018),
                  OCRObservation("15:30",.98,.34,.79,.10,.022)]
            return group_friends.extract_group_friend_messages(rows,"项目群",{"张三":"张三"})
        self.assertFalse(group(.40))
        self.assertEqual(group(.98)[0].body,"15:30")

    def test_repeated_empty_ocr_is_reported_and_recovers(self):
        from unittest.mock import patch
        from wsa import watch_service
        info = dict(filtered=0,inserted=0)
        with patch.object(watch_service,"_write"):
            for i in range(3):
                watch_service._report(self.db,info,lambda *_:None,"filtered:empty_body")
            self.assertEqual(info["empty_streak"],3)
            self.assertTrue(info["last_gap_at"])
            watch_service._report(self.db,info,lambda *_:None,"inserted")
            self.assertEqual(info["empty_streak"],0)

    def test_small_vision_labels_need_independent_column_support(self):
        rows = [OCRObservation("张三",.30,.355,.82,.024,.015),
                OCRObservation("今天下午开会讨论",1,.354,.773,.225,.024),
                OCRObservation("陌生路人",.30,.355,.617,.047,.017),
                OCRObservation("其他成员消息",1,.354,.568,.13,.022)]
        def extract(points):
            return group_friends.extract_group_friend_messages(points,"项目群",{"张三":"张三"})
        self.assertFalse(extract(rows[:2]))
        self.assertEqual([m.body for m in extract(rows)],["今天下午开会讨论"])
        self.assertFalse(group_friends.extract_group_friend_messages(rows,"项目群",{"张三":"李四"}))
