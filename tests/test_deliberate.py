import json
from support import Life, change, plan, outcome
from temir.deliberate import CONTRACT, REVIEW, looking


class DeliberationTests(Life):
    def appraise_and_open_matter(self, evidence):
        # Integration opens a matter for a contradiction found after appraisal.
        self.p.tool("appraise", dict(text="uncertain", reason="conflicting reports",
                                    evidence=[evidence], reconsider=True), "s")
        self.ctx.answers.append(dict(reflection="check the reports", contradictions=["results differ"],
                                     changes=[], procedures=[]))
        self.p.tool("integrate", {}, "s")
        matter, = self.p.tool("browse", {"kind": "matter"}, "s")
        return matter

    def test_mid_turn_matter_on_first_deliberation(self):
        t = self.begin()
        notice = t.prep.notice()
        matter = self.appraise_and_open_matter(t.prep.trigger["id"])
        self.assertIn(matter, t.context({})[0])
        self.assertEqual(t.prep.notice(), notice)

        self.assertEqual(self.choose(dict(plan(), activated=[matter]))["phase"], "done")
        self.assertEqual(t.prep.decision["data"]["activated"], [matter])
        self.assertEqual(self.log.data("memory/aux")["input"]["active"],
                         self.p.tool("browse", {"kind": "matter"}, "s"))

    def test_mid_turn_matter_on_replanning_keeps_shown_experiences(self):
        previous = self.begin()
        self.choose()
        self.ctx.answers.append(outcome())
        t = self.begin(tid="b")
        a = dict(plan(), experiences=[dict(id="E1", sameSituation=True, sameAction=[1])])
        first = self.choose(a)
        self.assertEqual(first["phase"], "done")
        through = t.prep.through

        # A new outcome is eligible for future turns, but was never shown in this one.
        work = self.p.tool("create_goal", dict(text="compare reports"), "s")["data"]["goal_id"]
        self.ctx.answers.append(outcome())
        self.p.tool("update_goal", dict(goal_id=work, status="completed", progress="compared"), "s")
        self.assertEqual(self.log.data("rd/outcome")["decision_id"], first["decision_id"])
        matter = self.appraise_and_open_matter(first["decision_id"])
        second = self.choose(dict(a, activated=[matter]))
        self.assertEqual(second["phase"], "done")
        self.assertNotEqual(second["decision_id"], first["decision_id"])
        data = t.prep.decision["data"]
        self.assertEqual(data["activated"], [matter])
        self.assertEqual(data["through"], through)
        self.assertEqual(data["shown"], [previous.decision_id])
        self.assertEqual(data["candidates"][0]["same_as"], [previous.decision_id])
        self.assertEqual(t.prep.decision["causes"], [t.prep.trigger["id"], previous.decision_id])

    def test_mid_turn_goals_follow_current_status(self):
        t = self.begin()
        evidence = t.prep.trigger["id"]
        goal = self.p.tool("goal", change(evidence, status="active"), "s")["data"]
        gid = goal["goal_id"]
        self.assertEqual(self.choose(dict(plan(), activated=[gid]))["phase"], "done")

        work = self.p.tool("create_goal", dict(text="compare reports"), "s")["data"]["goal_id"]
        paused = self.p.tool("update_goal", dict(goal_id=work, status="paused", progress="waiting"), "s")
        self.p.tool("goal", change(evidence, goal_id=gid, status="achieved"), "s")
        self.assertEqual(self.choose(dict(plan(), activated=[gid, work]))["retry"], "Unknown activated ID")
        self.assertEqual(self.choose(dict(plan(), activated=[work]))["phase"], "done")
        self.assertEqual(self.log.data("memory/aux")["input"]["active"], {work: paused["data"]})

    def test_mid_turn_release_rejects_previously_open_matter(self):
        self.p.birth()
        matter = self.log.append("matter/open", dict(text="check result", forOther=False))["id"]
        t = self.begin()
        self.assertIn(matter, t.prep.inputs["active"])
        self.p.tool("release", dict(ids=[matter], reason="verified"), "s")
        self.assertEqual(self.choose(dict(plan(), activated=[matter]))["retry"], "Unknown activated ID")
        self.assertNotIn(matter, t.prep.inputs["active"])
        self.assertIsNone(t.decision_id)

    def test_nonexistent_activated_id_is_rejected(self):
        self.begin()
        self.assertEqual(self.choose(dict(plan(), activated=["missing"]))["retry"], "Unknown activated ID")
        self.assertFalse(self.log.browse("rd/decision"))
        self.assertFalse(self.log.browse("memory/aux"))

    def test_done_queries_are_idempotent_and_new_candidates_replace_decision(self):
        t = self.begin()
        first = self.choose()
        for query in ({}, None, [], {"situation": "status"}):
            self.assertEqual(self.p.tool("deliberate", query, "s"), first)
        self.assertEqual(len(self.ctx.events), 1)

        revised = dict(plan("inspect the page"), situation="page already open")
        revised["candidates"] = json.dumps(revised["candidates"])
        second = self.choose(revised)
        self.assertEqual(second["phase"], "done")
        self.assertEqual(second["chosen"]["action"], "inspect the page")
        self.assertNotEqual(second["decision_id"], first["decision_id"])
        self.assertEqual(t.decision_id, second["decision_id"])
        self.assertEqual(self.p.tool("deliberate", {}, "s"), second)
        decisions = self.log.browse("rd/decision", cause=t.prep.trigger["id"])
        self.assertEqual([d["id"] for d in decisions], [second["decision_id"], first["decision_id"]])
        self.assertEqual(decisions[0]["data"]["situation"], revised["situation"])
        self.assertEqual(decisions[1]["data"]["chosen_action"], first["chosen"]["action"])
        self.assertEqual([payload["decision_id"] for event, payload in self.ctx.events
                          if event == "deliberation_completed"], [first["decision_id"], second["decision_id"]])

    def test_replanning_with_the_same_actions_checks_the_whole_plan(self):
        t = self.begin()
        first = self.choose()
        revised = dict(plan(), situation="new evidence")
        second = self.choose(revised)
        self.assertNotEqual(first["decision_id"], second["decision_id"])
        self.assertEqual(self.choose(revised), second)
        revised["candidates"][0]["excluded"] = 0
        self.assertIn("retry", self.choose(revised))
        self.assertIsNone(t.decision_id)
        self.assertEqual(len(self.ctx.events), 2)

    def test_replanning_requires_validation_and_fresh_review(self):
        self.ctx.settings["guard"] = True
        t = self.begin()
        self.choose(plan(exclude=True))
        judgment = dict(candidate=2, decision="keep", why="verified", refs=["X1"])
        first = self.choose(dict(judgments=[judgment]))
        invalid = self.choose({"candidates": []})
        self.assertEqual(invalid["phase"], "deliberate")
        self.assertIn("retry", invalid)
        self.assertIsNone(t.decision_id)
        self.assertIsNotNone(t.prep.guard("terminal", {}))
        revised = plan("inspect the page", exclude=True)
        self.assertEqual(self.choose(dict(revised, experiences=[{}]))["phase"], "experiences")
        review = self.choose(dict(experiences=[]))
        self.assertEqual(review["phase"], "review")
        self.assertEqual(review["candidates"][0]["action"], "inspect the page")
        self.assertIsNotNone(t.prep.guard("terminal", {}))
        self.assertEqual(len(self.log.browse("rd/decision")), 1)
        second = self.choose(dict(judgments=[judgment]))
        self.assertNotEqual(second["decision_id"], first["decision_id"])
        self.assertEqual(second["chosen"]["action"], "inspect the page")
        self.assertIsNone(t.prep.guard("terminal", {}))

    def test_default_notice_follows_preparation_without_enforcement(self):
        prep = self.begin().prep
        self.assertFalse(prep.guarded)
        notice = prep.notice()
        self.assertIn("call deliberate before acting", notice.lower())
        self.assertIn("look", notice.lower())
        self.assertIn(CONTRACT, notice)
        self.assertNotIn(REVIEW, notice)
        self.assertIsNone(prep.guard("write_file", {}))

        review = self.choose(plan(exclude=True))
        self.assertEqual(review["phase"], "review")
        notice = prep.notice()
        self.assertIn(REVIEW, notice)
        self.assertNotIn(CONTRACT, notice)
        self.assertIn("deliberate", notice)
        self.assertIn(prep.trigger["id"], notice)
        self.assertIsNone(prep.guard("write_file", {}))

        self.choose(dict(judgments=[dict(candidate=2, decision="keep", why="verified", refs=["X1"])]))
        self.assertEqual(prep.phase, "done")
        notice = prep.notice()
        self.assertIn("complete", notice)
        self.assertIn("verify", notice)
        self.assertLess(len(notice), 120)
        self.assertNotIn(CONTRACT, notice)
        self.assertNotIn(REVIEW, notice)

    def test_mandatory_fields_and_sum(self):
        t = self.begin()
        for name in plan().keys() - {"experiences"}:
            a = plan()
            del a[name]
            self.assertIn("retry", self.choose(a))
            self.assertIsNone(t.decision_id)
        for key, value in [("excluded", 1), ("confidence", True), ("confidence", 40), ("prediction", " ")]:
            a = plan()
            a["candidates"][0][key] = value
            self.assertIn("retry", self.choose(a))
        self.assertEqual(self.choose()["phase"], "done")

    def test_all_excluded_review_never_defaults(self):
        self.ctx.settings["guard"] = True
        t = self.begin()
        a = plan(exclude=True)
        a["candidates"][0].update(excluded=True, reason="unclear")
        self.assertEqual(self.choose(a)["phase"], "excluded")
        self.assertEqual(self.choose(a)["phase"], "excluded")
        self.assertEqual(self.choose(plan(exclude=True))["phase"], "review")
        for bad in ([], [dict(candidate=2, decision="keep", why="yes", refs=["E1"])],
                    [dict(candidate=2, decision="keep", why="", refs=["X1"])]):
            self.assertEqual(self.choose({"judgments":bad})["phase"], "review")
            self.assertIsNotNone(t.prep.guard("terminal", {}))
        final = self.choose(dict(judgments=[dict(candidate=2, decision="lift", why="new cue", refs=["X1"])]))
        self.assertEqual(final["phase"], "done")
        self.assertIn("verify", final["message"])
        self.assertFalse(t.prep.decision["data"]["candidates"][1]["excluded"])
        self.assertEqual(self.choose(), final)
        self.assertEqual(len(self.ctx.events), 1)

    def test_partial_experience_and_past_subtraction(self):
        t = self.begin()
        self.choose(plan(exclude=True))
        self.choose(dict(judgments=[dict(candidate=2, decision="keep", why="verified", refs=["X1"])]))
        self.ctx.answers.append(outcome())
        self.begin(tid="b")
        self.assertEqual(self.choose(plan(exclude=True))["phase"], "experiences")
        j = dict(id="E1", sameSituation=True, sameAction=[1])
        self.assertIn("retry", self.choose(dict(experiences=[j])))
        j["sameExcluded"] = [2]
        self.assertIn("retry", self.choose(dict(experiences=[j, j])))
        review = self.choose(dict(experiences=[j]))
        self.assertEqual(review["evidence"]["X1"]["id"], t.decision_id)
        self.choose(dict(judgments=[dict(candidate=2, decision="keep", why="observed", refs=["X1"])]))
        self.assertEqual(self.log.data("rd/decision")["candidates"][0]["support"], 1)

    def test_guard_is_per_session_turn_and_action(self):
        self.ctx.settings["guard"] = True
        self.begin()
        self.begin(sid="other")
        for name in ("emacs_observe", "read_file", "recall", "browse", "web_search", "desktop_inspect"):
            self.assertIsNone(self.p.guard(name, {}, "s"))
        for name in ("computer", "kiseki_desktop", "screen"):
            for read_action in ("screenshot", "desktop", "windows", "apps", "state"):
                self.assertTrue(looking(name, {"action": read_action}))
            self.assertFalse(looking(name, {"action": "click"}))
            self.assertFalse(looking(name, {"action": "focus"}))
            self.assertFalse(looking(name, {"action": "launch"}))
        self.assertFalse(looking("computer", {"action":"inspect","actions":[{"action":"click"}]}))
        self.assertEqual(self.p.guard("write_file", {}, "s")["action"], "block")
        self.choose()
        self.assertIsNone(self.p.guard("terminal", {}, "s"))
        self.assertTrue(self.p.guard("terminal", {}, "other"))
        self.assertTrue(self.p.guard("terminal", {}, "s", "old"))
        self.begin(tid="b")
        self.assertTrue(self.p.guard("terminal", {}, "s"))

    def test_encoded_fields_and_hermes_wrappers(self):
        self.p.birth()
        active = self.log.append("matter/open", dict(text="remember", forOther=True))["id"]
        self.p.skill("adopted", dict(skill_name="inspect", version=1))
        for wrapped in (False, True):
            with self.subTest(wrapped=wrapped):
                t = self.begin(sid=str(wrapped))
                a = plan(exclude=True)
                a["activated"] = [active]
                a["people"] = ["user", dict(name="Sam", facts="prefers notes")]
                a["candidates"][0].update(skill="inspect", skill_input='{"file":"report"}')
                def encoded(v):
                    return [json.dumps(v)] if wrapped else json.dumps(v)
                for key in ("activated", "people", "candidates", "experiences"):
                    a[key] = encoded(a[key])
                self.assertEqual(self.choose(a, sid=str(wrapped))["phase"], "review")
                row = dict(candidate="2", decision="keep", refs="X1", why="observed")
                reply = dict(a, judgments=encoded([row]), extra="irrelevant")
                self.assertEqual(self.choose(reply, sid=str(wrapped))["phase"], "done")
                data = t.prep.decision["data"]
                self.assertEqual(data["activated"], [active])
                self.assertEqual(data["chosen_skill_input"], {"file":"report"})
                self.assertEqual(data["people"], [dict(who="user", relevant=[]),
                                                 dict(who="Sam", relevant=["prefers notes"])])
                self.assertEqual(data["candidates"][1]["judgment"], dict(row, candidate=2, refs=["X1"]))
                self.assertEqual(set(self.log.data("memory/aux")["output"]), {"judgments"})

    def test_people_shapes(self):
        for tid, (people, relevant) in enumerate([
                ("user", []), (["user"], []), (dict(name="user"), []),
                ('{"name":"user","facts":["a"]}', ["a"]),
                ([dict(who="user", relevant="a")], ["a"]),
                ([json.dumps(dict(name="user", facts='["a","b"]'))], ["a","b"])]):
            with self.subTest(people=people):
                t = self.begin(tid=str(tid))
                self.assertEqual(self.choose(dict(plan(), people=people))["phase"], "done")
                self.assertEqual(t.prep.plan["people"], [dict(who="user", relevant=relevant)])

    def test_no_shown_experiences_and_partial_retry(self):
        for tid, value in enumerate([None, [], "[]", ["[]"], ""]):
            t = self.begin(tid=str(tid))
            self.assertEqual(self.choose(dict(plan(), experiences=value))["phase"], "done")
            self.assertEqual(t.prep.plan["experiences"], [])
        self.begin(tid="unknown")
        retry = self.choose(dict(plan(), experiences=[{"id":"E1"}]))
        self.assertEqual(retry["retry"], "No past experiences were shown; pass experiences: []")
        self.assertEqual(self.choose(dict(experiences="[]"))["phase"], "done")
        self.begin(tid="omitted")
        a = plan()
        del a["experiences"]
        self.assertEqual(self.choose(a)["phase"], "done")

    def test_shown_experiences_require_valid_encoded_judgment(self):
        first = self.begin()
        self.choose()
        self.ctx.answers.append(outcome())
        t = self.begin(tid="b")
        a = plan()
        del a["experiences"]
        self.assertEqual(self.choose(a)["phase"], "experiences")
        row = dict(id=first.decision_id, sameSituation=True, sameAction="[1]", sameExcluded=["[]"])
        self.assertIn("retry", self.choose(dict(experiences=[json.dumps([row, dict(row, id="E1")])])))
        self.assertEqual(self.choose(dict(experiences=[json.dumps([row])]))["phase"], "done")
        self.assertEqual(t.prep.plan["experiences"], [dict(row, id="E1", sameAction=[1], sameExcluded=[])])

    def test_review_third_candidate_and_strict_evidence(self):
        t = self.begin()
        a = plan()
        a["candidates"].append(dict(action="skip", prediction="missed", confidence=0,
                                    excluded=True, reason="I want to help"))
        self.assertEqual(self.choose(a)["required"], {"3":["X1"]})
        j = dict(candidate="3", decision="lift", refs="X1", why="reconsidered")
        for invalid in (dict(j, refs="E1"), dict(j, candidate="3.0"), dict(j, candidate=True)):
            self.assertIn("retry", self.choose(dict(judgments=json.dumps(invalid))))
        self.assertEqual(self.choose(dict(phase="review", judgments=[json.dumps(j)]))["phase"], "done")
        self.assertFalse(t.prep.plan["candidates"][2]["excluded"])

    def test_bad_encoded_fields_retry_without_persisting_a_decision(self):
        t = self.begin()
        for key, value in (("people", ["[bad"]), ("people", [None]), ("candidates", "[broken"),
                           ("candidates", ["{}"]), ("activated", '["unknown"]')):
            self.assertIn("retry", self.choose(dict(plan(), **{key:value})))
        self.assertIn("retry", self.p.tool("deliberate", None, "s"))
        self.assertIsNone(t.decision_id)

    def test_experiences_accept_canonical_event_id_as_alias_for_e_label(self):
        self.begin("Open Safari to read notes")
        self.choose(plan("Open Safari to read notes", exclude=True))
        self.choose(dict(judgments=[dict(candidate=2, decision="keep", why="stay safe", refs=["X1"])]))
        self.ctx.answers.append(outcome())
        t2 = self.begin("Open Safari to read notes again", tid="b")
        e1_event_id = t2.prep.inputs["shown"]["E1"]["id"]
        a = plan("Open Safari to read notes again", exclude=True)
        a["experiences"] = [dict(id=e1_event_id, sameSituation=True, sameAction=[1], sameExcluded=[2])]
        review = self.choose(a)
        self.assertEqual(review["phase"], "review")
        self.assertEqual(t2.prep.plan["experiences"][0]["id"], "E1")
        # Duplicate via mixing E1 and its hex id must still be rejected
        t3 = self.begin("Open Safari to read notes once more", tid="c")
        a2 = plan("Open Safari to read notes once more", exclude=True)
        a2["experiences"] = [
            dict(id="E1", sameSituation=True, sameAction=[1], sameExcluded=[2]),
            dict(id=t3.prep.inputs["shown"]["E1"]["id"], sameSituation=True, sameAction=[1], sameExcluded=[2]),
        ]
        self.assertIn("retry", self.choose(a2))
