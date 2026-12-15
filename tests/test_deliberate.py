from support import Life, plan, outcome
from temir.deliberate import looking


class DeliberationTests(Life):
    def test_mandatory_fields_and_sum(self):
        t = self.begin()
        for name in plan():
            a = plan()
            del a[name]
            self.assertIn("retry", self.choose(a))
            self.assertIsNone(t.decision_id)
        for key, value in [("excluded", 1), ("confidence", True), ("confidence", 40), ("prediction", " ")]:
            a = plan()
            a["candidates"][0][key] = value
            self.assertIn("retry", self.choose(a))
        self.assertEqual(self.choose({"experiences":[]})["phase"], "done")

    def test_all_excluded_review_never_defaults(self):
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
