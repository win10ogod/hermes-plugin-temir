import time
from unittest.mock import ANY, patch

from support import Life, temir
from temir.senses_rhythm import mac_sample, linux_sample, energy
from temir.judgments import active_matters


def thought(**kw):
    return dict(dict(thought="remember", intention="ask later", now=True, action="ask",
                     rest_minutes=0, released=[], replaces=[], forOther=True), **kw)


class BodyTests(Life):
    def test_reflection_registration_in_minutes(self):
        for settings, interval, idle in (
            ({}, 1.0, .25),
            (dict(reflection_interval_minutes=90, reflection_min_idle_minutes=7.5), 1.5, .125),
            (dict(reflection_interval_minutes=0, reflection_min_idle_minutes=-1), 5/60, 1/60),
            (dict(reflection_interval_minutes=None, reflection_min_idle_minutes=float("inf")), 1.0, .25),
        ):
            with self.subTest(settings=settings), patch.object(self.ctx, "register_idle_task") as register:
                self.ctx.settings = settings
                temir.register(self.ctx)
                register.assert_any_call("reflection", ANY, interval_hours=interval, min_idle_hours=idle)
                register.assert_any_call("watchdog", ANY, interval_hours=1, min_idle_hours=0)

    def test_bad_integration_still_queues_thought(self):
        self.begin(session_key="agent:main:telegram:dm:12345")
        self.p.end("s", "a", "hello")
        temir.commands.slash(self.p, "proactive on")
        self.log.append("appraisal", {"reconsider": True})
        # The auxiliary model fails validation on both attempts, then supplies a valid thought.
        self.ctx.answers.extend([{"reflection": []}, {"reflection": None}, thought()])
        with self.assertLogs("temir.individual", level="WARNING") as warnings:
            self.assertEqual(self.p.idle(), "Queued thought")
        self.assertIn("reflection must be str", warnings.output[0])
        self.assertNotIn("agent:main:telegram:dm:12345", str(self.ctx.calls))
        self.assertFalse(self.log.latest("self/integration"))
        self.assertTrue(self.log.data("self/thought")["now"])
        self.assertEqual(len(self.ctx.messages), 1)
        self.assertEqual(self.ctx.messages[0][1]["session_key"], "agent:main:telegram:dm:12345")

    def test_outcome_and_resume_errors_do_not_prevent_thought(self):
        self.begin()
        self.choose()
        self.p.end("s", "a", "hello")
        self.ctx.answers.append(thought())
        with (patch("temir.individual.time.time", return_value=time.time()+601),
              patch.object(self.p.outcomes, "evaluate", side_effect=ValueError("bad outcome")) as evaluate,
              patch.object(self.p.evolution, "resume", side_effect=ValueError("bad proposal")) as resume,
              self.assertLogs("temir.individual", level="WARNING") as warnings):
            self.assertEqual(self.p.idle(), "Private reflection")
        evaluate.assert_called_once()
        resume.assert_called_once()
        self.assertEqual(len(warnings.output), 2)
        self.assertTrue(self.log.latest("self/thought"))

    def test_idle_before_first_contact_preserves_persona_choice(self):
        self.p.idle()
        self.p.watchdog()
        self.assertFalse(self.log.latest("self/model"))
        path = self.home / "persona.json"
        path.write_text('{"model":"I enjoy sailing."}')
        temir.commands.slash(self.p, "persona "+str(path))
        self.assertEqual(self.log.data("self/model")["text"], "I enjoy sailing.")

    def test_telemetry_parsers(self):
        def run(cmd, *args):
            if "pmset" in cmd:
                return "Now drawing from 'AC Power'\n -InternalBattery-0 (id=3) 55%; charging; 3:00"
            return "kern.memorystatus_vm_pressure_level: 2\nkern.sleeptime: { sec = 20, }\nkern.waketime: { sec = 30, }"
        s = mac_sample(run)
        self.assertEqual((s["battery"], s["memory_pressure"], s["wake"]), (55, "warning", 30))
        dev = self.home/"BAT0"
        dev.mkdir()
        for k, v in dict(type="Battery", capacity="19", status="Discharging").items():
            (dev/k).write_text(v)
        self.assertEqual(linux_sample(self.home), dict(battery=19, charging="discharging"))

    def test_sleep_budget_and_wake(self):
        now = time.time()
        self.p.birth()
        self.log.append("user/message", dict(text="hello"), "s")
        state = self.log.append("body/rhythm", dict(state="awake", credit=0))
        self.assertEqual(energy(state, state["ts"]+3600)["credit"], 1800)
        self.ctx.answers.append(thought(intention="", rest_minutes=60, now=False, action=""))
        self.p.rhythm.idle(now+4000)
        self.assertEqual(self.log.data("body/rhythm")["state"], "sleep")
        self.p.rhythm.observe(True, now+4200)
        self.assertEqual(self.log.data("body/rhythm")["state"], "awake")

    def test_private_thought_no_loop_and_contact_limit(self):
        self.p.birth()
        self.log.append("user/message", {"text":"hello"}, "s")
        self.ctx.answers.append(thought())
        self.p.idle()
        self.assertFalse(self.ctx.messages)
        self.assertTrue(active_matters(self.log))
        self.assertEqual(self.p.idle(), "No new experience")
        restarted = temir.Individual(self.ctx, self.home)
        self.assertEqual(restarted.idle(), "No new experience")
        temir.commands.slash(self.p, "proactive on")
        for i in range(2):
            self.log.append("self/integration", {"reflection":"curious"})
            self.ctx.answers.append(thought())
            self.p.idle()
            self.p.router.tickets.clear()
        self.assertEqual(len(self.ctx.messages), 1)
