from types import SimpleNamespace
import time

from support import Life, outcome, temir
from temir.super_agent import fast_path, thread_id, channel_hint

SOURCE = {"platform":"telegram", "thread_id":"topic", "chat_id":"room", "chat_type":"group"}


class RouterTests(Life):
    def test_fast_noise_and_slow_admission(self):
        event = dict(source=SOURCE, text="hello")
        self.assertEqual(fast_path(event, ["discord"])["action"], "skip")
        self.assertEqual(fast_path(dict(event, text=""), [])["action"], "skip")
        self.assertIsNone(fast_path(dict(event, text="", media_urls=["photo"]), []))
        self.assertIsNone(fast_path(event, ["telegram"]))
        self.assertIn("Brief", channel_hint("telegram"))
        self.assertIn("Structured", channel_hint("github"))
        self.assertFalse(self.ctx.calls)
        self.ctx.answers.append(dict(respond=False, preview=""))
        self.assertEqual(self.p.admission(SOURCE, "hello", "room"), {"action":"handled"})
        self.assertFalse(self.log.latest("router/trigger"))

    def test_thread_to_multiple_workers_and_stops(self):
        self.ctx.answers.append(dict(respond=True, preview="check results"))
        self.p.admission(SOURCE, "please check", "room")
        t = self.begin("please check", session_key="room")
        self.choose()
        for child in ("x", "y"):
            self.p.worker_start("s", child, "check")
        self.assertEqual(len(self.p.router.subscribers(thread_id(SOURCE))), 2)
        self.p.admission(SOURCE, "additional info", "room")
        self.assertEqual(len(self.ctx.calls), 1)
        for child in ("x", "y"):
            self.assertTrue(self.log.browse("worker/inbox", session=child))
        self.ctx.answers.append(outcome())
        self.p.worker_stop("s", "x", "completed", "receipt")
        self.assertTrue(self.log.latest("rd/outcome", cause=t.decision_id))
        self.p.worker_stop("s", "x", "completed", "duplicate")
        self.assertEqual(len(self.log.browse("worker/stop")), 1)
        self.assertEqual(len(self.p.router.subscribers(thread_id(SOURCE))), 1)

    def test_goal_authority_zero_and_yield(self):
        self.begin()
        self.choose()
        event = self.p.tool("create_goal", dict(text="ship"), "s")
        gid = event["data"]["goal_id"]
        args = dict(goal_id=gid, status="active", progress="")
        with self.assertRaises(ValueError):
            self.p.router.work("update_goal", args, "s", "thought")
        for i in range(2):
            self.p.tool("update_goal", args, "s")
        self.assertEqual(self.p.router.watchdog()[0]["data"]["issue"], "zero-progress")
        self.assertEqual(self.p.tool("get_goal", args, "s")["data"]["status"], "paused")
        other = self.p.router.work("create_goal", dict(text="read"), "s", "thought")
        self.begin(sid="other")
        self.assertEqual(self.p.router.work("get_goal", other["data"], "s", "user")["data"]["status"], "paused")

    def test_worker_stall_drift_and_no_duplicate_alert(self):
        self.p.worker_start("s", "child", "check a file")
        self.assertEqual(self.p.router.watchdog(now=time.time()+4000)[0]["data"]["issue"], "stalled")
        self.assertFalse(self.p.router.watchdog(now=time.time()+4000))
        self.log.append("tool", dict(tool="write", output="rearrange a calendar"), "child")
        self.ctx.answers.append(dict(drifting=True, reason="wrong project"))
        self.assertEqual(self.p.router.watchdog()[0]["data"]["issue"], "drift")
        self.assertTrue(self.log.latest("worker/inbox", session="child"))

    def test_linked_goal_uses_completion_instead_of_new_speech(self):
        t = self.begin()
        self.choose()
        event = self.p.tool("create_goal", dict(text="check"), "s")
        self.begin("What time is it?", tid="b")
        self.assertFalse(self.log.latest("rd/outcome"))
        self.ctx.answers.append(outcome())
        self.p.router.work("update_goal", dict(goal_id=event["data"]["goal_id"], status="completed",
                                              progress="checked"), "s", "user")
        self.assertTrue(self.log.latest("rd/outcome", cause=t.decision_id))

    def test_nonblocking_handle_and_worker_controls(self):
        self.begin()
        self.choose()
        jobs = []
        self.p.executor = jobs.append
        def launch(req):
            self.p.worker_start("s", "child", req["goal"], child_subagent_id="worker")
            return SimpleNamespace(subagent_id="worker", capability="nonpersistent-handle")
        self.ctx.subagent_lifecycle = SimpleNamespace(
            launch=launch, wait=lambda _: SimpleNamespace(completed=True),
            result=lambda _: SimpleNamespace(ready=True, terminal_state=SimpleNamespace(value="SUCCEEDED"), summary="ok"),
            steer=lambda h, text: True, cancel=lambda h, reason: SimpleNamespace(accepted=True))
        response = self.p.tool("temir_worker", dict(action="start", goal="inspect"), "s")
        self.assertEqual(response["status"], "started")
        self.assertTrue(self.p.tool("temir_worker", dict(action="steer", worker_id="worker", text="later"), "s")["accepted"])
        self.assertFalse(self.log.latest("worker/stop"))
        jobs.pop(0)()
        self.assertEqual(self.log.data("worker/stop")["summary"], "ok")
        self.assertNotIn("nonpersistent-handle", self.log.log.read_text())

    def test_watchdog_off_and_human_interrupt(self):
        self.begin()
        self.choose()
        self.p.tool("create_goal", dict(text="check"), "s")
        self.p.end("s", "a", "started")
        self.p.watchdog()
        self.assertEqual(self.ctx.messages, [])
        temir.commands.slash(self.p, "proactive on")
        self.p.watchdog()
        self.assertEqual(len(self.ctx.messages), 1)
        self.begin(tid="second")
        response = self.p.begin("s", "third", self.ctx.messages[0][0])
        self.assertEqual(response["action"], "block")

    def test_missing_goal_round_update_and_foreground_priority(self):
        self.begin()
        self.choose()
        goal = self.p.tool("create_goal", {"text":"verify"}, "s")
        self.p.end("s", "a", "queued")
        temir.commands.slash(self.p, "proactive on")
        self.p.watchdog()
        ticket = self.ctx.messages[-1][0]
        self.begin(ticket, tid="auto")
        self.choose()
        self.p.end("s", "auto", "no progress")
        current = self.p.router.work("get_goal", goal["data"], "s", "user")
        self.assertEqual(current["data"]["zero"], 1)
        self.assertFalse(current["data"]["scheduled"])
        self.assertEqual(len(self.log.browse("user/message")), 1)

    def test_speculation_has_no_effects_and_needs_admission(self):
        self.p.birth()
        temir.commands.slash(self.p, "proactive on")
        self.log.append("opinion", dict(topic="bridge", text="recent design"))
        self.ctx.answers.append(dict(respond=True, preview="bridge"))
        self.p.admission(SOURCE, "question", session_key="test")
        self.assertTrue(self.log.data("router/trigger")["preview"]["leads"])
        self.assertFalse(self.ctx.messages)
        self.assertIsNone(self.log.latest("tool"))
