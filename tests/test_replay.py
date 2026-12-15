import time
from unittest.mock import patch
from support import Life, outcome, plan
from temir.outcome_jitrl import adjust, DEFAULT, History, replay, params


class OutcomeTests(Life):
    def test_thought_between_speeches_cannot_steal_feedback(self):
        t = self.begin()
        self.choose()
        self.p.end("s", "a", "I tried.")
        self.log.append("rd/decision", dict(t.prep.decision["data"], stimulus="thought"), "s")
        self.ctx.answers.append(outcome())
        self.begin("Success", tid="b")
        self.assertEqual(self.log.data("rd/outcome")["decision_id"], t.decision_id)

    def test_quiet_sessions_are_compared_independently(self):
        for sid in ("first", "second"):
            self.begin(sid=sid)
            self.choose(sid=sid)
            self.p.end(sid, "a", "I tried.")
        self.ctx.answers.extend([outcome(matched="unknown") for _ in range(2)])
        self.ctx.answers.append(dict(thought="Still waiting", intention="", now=False,
                                     action="", rest_minutes=0, released=[]))
        with patch("time.time", return_value=time.time()+601):
            self.p.idle()
        events = self.log.browse("rd/outcome")
        self.assertEqual({e["session"] for e in events}, {"first", "second"})
        self.assertTrue(all(e["data"]["provisional"] for e in events))
        self.ctx.answers.append(outcome())
        self.begin("Got it", "first", "b")
        self.assertFalse(self.log.data("rd/outcome", session="first")["provisional"])
        self.assertTrue(self.log.data("rd/outcome", session="second")["provisional"])

    def test_silence_is_provisional_then_final(self):
        t = self.begin()
        self.choose()
        self.ctx.answers.extend([outcome(matched="unknown"), outcome(feeling="surprised", keepFeeling=True)])
        self.p.outcomes.evaluate(t.prep.decision)
        self.assertIsNone(self.log.data("rd/outcome")["reward"])
        self.assertEqual(History(self.log).at(), [])
        self.begin("Safari is open", tid="b")
        self.assertEqual(self.log.data("appraisal")["feeling"], "surprised")
        self.assertEqual(len(History(self.log).at()), 1)
        self.p.outcomes.evaluate(t.prep.decision)
        self.assertEqual(len(self.log.browse("rd/outcome")), 2)
        self.assertEqual(self.ctx.events[-1][0], "outcome_evaluated")
        self.assertEqual(set(self.ctx.events[-1][1]), {"decision_id","reward","actual","interpretation","lesson_ids"})
        self.assertTrue(self.ctx.events[-1][1]["lesson_ids"])

    def test_judgment_failure_no_reward(self):
        t = self.begin()
        self.choose()
        self.ctx.answers.extend([outcome(matched="no"), outcome(feeling="unsettled")])
        self.begin("not done", tid="b")
        self.assertTrue(self.log.latest("rd/outcome-failed", cause=t.decision_id))
        self.assertIsNone(self.log.latest("rd/outcome"))

    def test_jitrl_mask_and_judged_actions(self):
        near = [dict(id="e", action="open Safari", return_value=-1.)]
        choices = [dict(c, same_as=[]) for c in plan()["candidates"]]
        choices[1]["same_as"] = ["e"]
        scores, _ = adjust(choices, near, ["e"], DEFAULT, draw=lambda: .99)
        self.assertEqual([c["support"] for c in scores], [0, 1])
        choices[0]["excluded"] = True
        self.assertEqual(adjust(choices, near, [], DEFAULT)[1], 1)

    def test_replay_grid_uses_only_prefix_and_keeps_ties(self):
        self.p.birth()
        self.assertFalse(replay(self.log)["adopted"])
        with self.log.transaction():
            for i in range(42):
                a = plan("inspect docs" if i%2 else "compile code")
                a.update(through=self.log.latest()["seq"], chosen=0, judged=[], shown=[], situation="same")
                c = a["candidates"][0]
                c["same_as"] = []
                event = self.log.append("rd/decision", a, "s"+str(i))
                self.log.append("rd/outcome", dict(decision_id=event["id"], didAction=c["action"],
                                reward=1 if i%2 else -1, provisional=False, interpretation="test"),
                                event["session"], [event["id"]])
        self.assertEqual(len(History(self.log).at(event["seq"])), 41)
        report = replay(self.log)
        self.assertEqual(report["test"], 14)
        self.assertEqual(report["best"]["test_mse"], 0)
        self.assertEqual(params(self.log), DEFAULT)
        self.assertFalse(report["adopted"])
        self.assertEqual(self.ctx.calls, [])
        self.assertEqual(self.log.data("rd/replay"), report)

    def test_threshold_change_feeds_next_decision(self):
        self.p.birth()
        with self.log.transaction():
            for i in range(45):
                # Four shared words out of ten put cross-mode similarity between .35 and .5.
                label = "red" if i%2 else "blue"
                action = "open browser and inspect " + " ".join(label+str(n) for n in range(3))
                a = plan(action)
                a.update(through=self.log.latest()["seq"], chosen=0, judged=[], shown=[], situation="same")
                a["candidates"][0]["same_as"] = []
                d = self.log.append("rd/decision", a, "session"+str(i))
                self.log.append("rd/outcome", dict(decision_id=d["id"], didAction=action,
                                reward=1 if i%2 else -1, provisional=False, interpretation="test"),
                                d["session"], [d["id"]])
        report = replay(self.log)
        self.assertTrue(report["adopted"])
        self.assertGreater(report["gain"], report["noise"])
        self.assertEqual(self.begin().prep.params["action_threshold"], .5)
