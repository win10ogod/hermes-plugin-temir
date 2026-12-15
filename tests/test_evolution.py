from support import Life, change, plan, temir
from temir.judgments import procedures, active_matters


def verdict(result="adopt", noise=True, situation="S1"):
    return dict(verdict=result, text="I verify the details twice", reasons=[
        dict(situation=situation, difference="preview includes verification", beyondNoise=noise)])


class GateTests(Life):
    def setUp(self):
        super().setUp()
        self.t = self.begin()
        self.refs = self.t.prep.trigger["id"]

    def propose(self, name="deliberate"):
        return self.p.evolution.change("procedure_propose", change(self.refs, name=name), "s")["data"]

    def test_unprobed_no_activation(self):
        self.assertEqual(self.propose("integrate")["verdict"], "unprobed")
        self.assertEqual(procedures(self.log)["integrate"]["version"], 1)

    def test_controls_and_noisy_adoption_reasked(self):
        self.choose()
        self.ctx.answers.extend([plan(), plan(), plan("verify first"), verdict(noise=False), verdict()])
        result = self.propose()
        self.assertEqual(result["verdict"], "adopt")
        self.assertEqual(len(self.ctx.calls), 5)
        self.assertEqual(result["calls"], 5)
        self.assertEqual(procedures(self.log)["deliberate"]["version"], 2)
        self.assertEqual(len(self.log.data("procedure/probe")["current"]), 2)
        self.assertNotIn("not\":\"visible", self.log.log.read_text())
        self.assertIn("I look for confirmation", self.begin(sid="new").prep.notice())

    def test_unknown_case_cannot_adopt(self):
        self.choose()
        self.ctx.answers.extend([plan(), plan(), plan(), verdict(situation="S7"), verdict(noise=False)])
        self.assertEqual(self.propose()["verdict"], "invalid")
        self.assertEqual(len(self.log.browse("procedure/version")), 5)

    def test_revision_is_reprobed_with_same_controls(self):
        self.choose()
        self.ctx.answers.extend([plan(), plan(), plan(), verdict("revise"), plan("verify again"), verdict()])
        gate = self.propose()
        self.assertEqual((gate["reused"], gate["iteration"]), (2, 2))
        self.assertEqual(procedures(self.log)["deliberate"]["text"], "I verify the details twice")

    def test_invalid_probe_is_not_composed(self):
        self.choose()
        self.ctx.answers.extend([plan(), plan(), {"drive":"only"}, {}])
        self.assertEqual(self.propose()["verdict"], "invalid")
        self.assertFalse(any(c[1]["purpose"] == "temir.compose" for c in self.ctx.calls))

    def test_both_criteria_and_real_evidence(self):
        self.choose()
        bad = change(self.refs)
        bad["adaptability"]["holds"] = False
        self.assertEqual(self.p.tool("self_revise", bad, "s")["kind"], "self/proposal")
        self.assertEqual(self.log.data("self/model")["version"], 1)
        with self.assertRaises(ValueError):
            self.p.tool("narrate", change("missing"), "s")
        for name in ("narrate", "self_revise", "opinion", "goal"):
            self.p.tool(name, change(self.refs, topic="work", status="active"), "s")
        self.assertEqual(self.log.data("self/model")["version"], 2)
        self.assertIn("confirmation", temir.commands.slash(self.p, "opinions"))
        self.assertIn("active", temir.commands.slash(self.p, "goals"))

    def test_integration_and_release(self):
        self.choose()
        self.ctx.answers.append(dict(reflection="a test", contradictions=["a conflict"],
                                     changes=[change(self.refs, tool="narrate")], procedures=[]))
        self.p.tool("integrate", {"deep":True}, "s")
        self.assertEqual(self.log.data("self/narrative")["version"], 2)
        self.assertEqual(len(active_matters(self.log)), 1)
        self.p.tool("release", {"ids":list(active_matters(self.log)), "reason":"resolved"}, "s")
        self.assertEqual(active_matters(self.log), {})
