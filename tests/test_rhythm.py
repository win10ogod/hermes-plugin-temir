import time
from support import Life, temir
from temir.senses_rhythm import mac_sample, linux_sample, energy
from temir.judgments import active_matters


def thought(**kw):
    return dict(dict(thought="remember", intention="ask later", now=True, action="ask",
                     rest_minutes=0, released=[], replaces=[], forOther=True), **kw)


class BodyTests(Life):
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
