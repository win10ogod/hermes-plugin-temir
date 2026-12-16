from types import SimpleNamespace
import time

from support import Life, outcome, temir
from temir.super_agent import fast_path, thread_id, channel_hint

SOURCE = {"platform":"telegram", "thread_id":"topic", "chat_id":"room", "chat_type":"group"}
DM = "agent:main:telegram:dm:12345"


class RouterTests(Life):
    def test_thought_restores_route_after_restart(self):
        # The latest route change belongs to another session, the latest speech to s.
        self.begin(session_key=DM)
        self.p.close("s")
        self.begin(sid="other", session_key=DM + ":topic")
        self.p.close("other")
        self.begin(session_key=DM)
        self.p.end("s", "a", "hello")
        self.p.close("s")
        temir.commands.slash(self.p, "proactive on")

        restarted = temir.Individual(self.ctx, self.home)
        self.assertEqual(restarted.router.routes, {})
        event = restarted.log.append("self/thought", {"now": True})
        self.assertTrue(restarted.router.initiate("thought", event, "ask"))
        msg, options = self.ctx.messages[0]
        self.assertEqual(options, {"session_key": DM})
        self.assertIsNone(restarted.begin("s", "auto", msg, session_key=DM))
        self.assertEqual(restarted.turn("s").source, "thought")
        self.assertFalse(restarted.router.tickets)
        again = restarted.log.append("self/thought", {"now": True})
        self.assertFalse(restarted.router.initiate("thought", again, "ask again"))
        self.assertEqual(len(self.ctx.messages), 1)

    def test_cli_turn_preserves_gateway_target_for_sessionless_thought(self):
        self.begin(session_key=DM)
        self.p.close("s")
        temir.commands.slash(self.p, "proactive on")
        cli = temir.Individual(self.ctx, self.home, executor=lambda fn: fn())
        cli.begin("local-1", "cli", "one shot")
        cli.end("local-1", "cli", "done")
        self.assertFalse(self.log.data("user/message")["keyed"])

        scoped = self.log.append("self/thought", {}, "s")
        self.assertFalse(self.p.router.initiate("thought", scoped, "scoped"))
        event = self.log.append("self/thought", {})
        self.assertTrue(self.p.router.initiate("thought", event, "ask"))
        msg, options = self.ctx.messages[0]
        self.assertEqual(options, {"session_key": DM})
        self.assertEqual(self.log.latest("router/initiative")["session"], "s")
        self.assertEqual(self.p.router.tickets[msg], ("thought", event, "s"))
        self.assertIsNone(self.p.begin("s", "auto", msg, session_key=DM))
        self.assertEqual(self.p.turn("s").source, "thought")
        self.assertEqual(self.log.latest("user/message")["session"], "local-1")

    def test_closed_local_gateway_session_falls_back_to_durable_route(self):
        local_key = "agent:main:local:dm:local-dead"
        self.begin(session_key=DM)
        self.p.close("s")
        self.begin(sid="local-dead", session_key=local_key)
        self.p.end("local-dead", "a", "done")
        self.p.close("local-dead")
        temir.commands.slash(self.p, "proactive on")

        orig_inject = self.ctx.inject_message
        tried = []

        def inject(content, **options):
            tried.append(options.get("session_key"))
            if options.get("session_key") == local_key:
                return False
            return orig_inject(content, **options)

        self.ctx.inject_message = inject
        event = self.log.append("self/thought", {"now": True})
        self.assertTrue(self.p.router.initiate("thought", event, "ask"))
        self.assertEqual(tried, [local_key, DM])
        msg, options = self.ctx.messages[-1]
        self.assertEqual(options, {"session_key": DM})
        self.assertEqual(self.log.latest("router/initiative")["session"], "s")
        self.assertIsNone(self.p.begin("s", "auto", msg, session_key=DM))
        self.assertEqual(self.p.turn("s").source, "thought")

    def test_only_changed_human_routes_are_recorded(self):
        for key in (DM, DM, DM + ":topic"):
            self.begin(session_key=key)
            self.assertEqual(self.p.router.routes["s"], key)
            self.p.close(session_key=key)
            self.assertNotIn("s", self.p.router.routes)
        self.begin(sid="worker", parent_session_id="s", session_key=DM)
        self.begin(sid="cron", platform="cron", session_key=DM)
        self.assertEqual([e["data"] for e in self.log.browse("router/route")],
                         [dict(session="s", session_key=DM + ":topic"), dict(session="s", session_key=DM)])
        self.assertFalse(self.log.recall("12345", record=False))

    def test_reset_and_delete_retire_routes_even_after_finalize(self):
        temir.register(self.ctx)
        hooks = self.ctx.hooks
        for sid in ("first", "second"):
            hooks["pre_llm_call"](session_id=sid, user_message="hello", session_key=DM + sid)
            hooks["on_session_finalize"](session_id=sid)
        hooks["on_session_reset"](old_session_id="second", session_id="new")
        restarted = temir.Individual(self.ctx, self.home)
        temir.commands.slash(restarted, "proactive on")
        event = self.log.append("self/thought", {})
        self.assertFalse(restarted.router.initiate("thought", event, "no other chat for a keyed turn"))
        self.log.append("user/message", dict(text="one shot", keyed=False), "local-1")
        event = self.log.append("self/thought", {})
        self.assertTrue(restarted.router.initiate("thought", event, "ask"))
        self.assertEqual(self.ctx.messages[0][1], {"session_key": DM + "first"})
        hooks["on_session_delete"](session_id="first")
        self.assertFalse(self.log.data("router/route", session="first").get("session_key"))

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
