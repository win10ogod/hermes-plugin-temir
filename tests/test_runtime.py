from copy import deepcopy
from support import Life, change, plan


class RuntimeTests(Life):
    def test_wire_order_and_copied_chain(self):
        t = self.begin()
        words = dict(role="user", content=t.cue)
        tools = [{"type":"function", "function":{"name":"computer"}}]
        request = dict(messages=[words], tools=tools, reasoning_effort="high")
        self.p.request(request, "s", "a")
        msgs = request["messages"]
        self.assertIs(msgs[1], words)
        self.assertTrue(msgs[0]["content"].startswith("Recalled"))
        self.assertTrue(msgs[2]["content"].startswith("Current runtime context"))
        self.assertIn("Temir preparation", msgs[3]["content"])
        old = msgs[2]
        self.choose()
        for name in ("deliberate", "computer", "computer"):
            self.p.receipt(name, result="observed", session_id="s")
            msgs += [dict(role="assistant", content=""), dict(role="tool", content="ok")]
            self.p.request(request, "s")
            self.assertEqual(msgs[-1]["role"], "tool")
            self.assertIs(old, msgs[2])
        self.assertIs(request["tools"], tools)
        self.assertEqual(request["reasoning_effort"], "high")
        self.assertIn(t.decision_id, msgs[2]["content"])
        copied = deepcopy(request)
        self.p.request(copied, "s")
        self.assertEqual(len(copied["messages"]), len(msgs))
        self.assertEqual(copied["messages"][-1]["role"], "tool")
        self.assertEqual(len(self.log.browse("user/message")), 1)

    def test_rebuilt_chain_and_state_changes(self):
        t = self.begin()
        raw = [dict(role="user", content=t.cue)]
        self.p.request(dict(messages=raw.copy()), "s")
        self.choose()
        raw += [dict(role="assistant", content=""), dict(role="tool", content="ok")]
        def step(**kwargs):
            return self.p.request(dict(messages=deepcopy(raw), **kwargs), "s")["request"]["messages"]
        self.assertEqual(step()[-1]["role"], "tool")
        for tool in ("self_revise", "opinion", "appraise"):
            raw += [dict(role="assistant", content=""), dict(role="tool", content="ok")]
            self.p.tool(tool, change(t.decision_id, topic="work", reconsider=False), "s")
            self.assertIn("Current runtime context", step()[-1]["content"])
        raw += [dict(role="assistant", content=""), dict(role="tool", content="ok")]
        self.assertEqual(step()[-1]["role"], "tool")
        self.assertEqual(step(permissions={"desktop":False})[-1]["role"], "user")

    def test_action_promise_continues_once(self):
        self.begin()
        self.choose()
        self.p.receipt("deliberate", result="done", session_id="s")
        draft = "好，我現在打開 Safari"
        answer = self.p.verify(draft, "s")
        self.assertEqual(answer["action"], "continue")
        self.assertIn("verify", answer["message"])
        self.assertIsNone(self.p.verify(draft, "s"))
        self.assertIn("no execution receipt", self.p.transform(draft, "s"))
        self.assertEqual(self.ctx.messages, [])

    def test_no_edit_stop_fallback_retains_decision(self):
        t = self.begin()
        self.choose()
        draft = "I'll open Safari now."
        replacement = self.p.transform(draft, "s")
        self.assertIn("queued", replacement)
        self.p.end("s","a", replacement)
        msg = self.ctx.messages[0][0]
        self.begin(msg, tid="retry")
        self.assertEqual(self.p.turn("s").decision_id, t.decision_id)
        self.assertIsNone(self.p.guard("computer", {"action":"click"}, "s"))
        self.assertIsNone(self.p.verify(draft, "s"))
        self.assertEqual(len(self.log.browse("user/message")), 1)

    def test_blocked_call_has_one_terminal_receipt(self):
        self.begin()
        ids = dict(session_id="s", turn_id="a", tool_call_id="unique")
        blocked = self.p.guard("write_file", {}, **ids)
        self.p.receipt("write_file", {}, blocked, status="blocked", **ids)
        self.assertEqual(len(self.log.browse("tool")), 1)
        self.assertEqual(self.log.data("tool")["status"], "refused")
        self.assertIn("receipt", self.p.transform("I wrote the file.", "s"))

    def test_no_promise_on_nonexecution_or_receipt(self):
        self.begin("Explain how to open Safari")
        self.choose()
        self.assertIsNone(self.p.verify("I'll open Safari", "s"))
        self.begin(tid="b")
        self.choose()
        for text in ("Should I open Safari?", "我現在無法打開 Safari", "我現在打開 Safari 嗎？"):
            self.assertIsNone(self.p.verify(text, "s"))
        self.p.receipt("computer", result="ok", session_id="s")
        self.assertIsNone(self.p.verify("I'll open Safari", "s"))
        self.assertEqual(self.p.transform("<think>omit</think>Visible", "s"), "Visible")

    def test_refusal_and_cross_topic_copy(self):
        self.begin()
        self.choose()
        self.p.receipt("computer", result="permission denied", status="error", session_id="s")
        self.assertIn("receipt", self.p.transform("我已經打開了 Safari", "s"))
        self.assertIsNone(self.p.transform("我沒有打開 Safari", "s"))
        old = "The old project report has many changes. " * 4
        self.log.append("assistant/message", {"text":old}, "s")
        self.assertIn("copied", self.p.transform(old, "s"))
        self.begin("repeat verbatim", tid="b")
        self.choose(plan("repeat verbatim"))
        self.assertIsNone(self.p.transform(old.rstrip(), "s"))

    def test_unanswered_review_cannot_be_skipped_by_speaking(self):
        self.begin()
        self.choose(plan(exclude=True))
        self.assertIn("review", self.p.verify("All set", "s")["message"])
        self.assertIn("incomplete", self.p.transform("All set", "s"))
        self.assertFalse(self.log.latest("rd/decision"))

    def test_incomplete_preparation_continuation_resumes_without_abandonment(self):
        self.begin()
        self.choose(plan(exclude=True))
        replacement = self.p.transform("All set", "s")
        self.assertIn("follow-up is queued", replacement)
        self.p.end("s", "a", replacement)
        msg = self.ctx.messages[0][0]
        self.assertIsNone(self.p.begin(session_id="s", turn_id="retry", user_message=msg))
        self.assertFalse(self.log.latest("rd/abandoned"))
        self.assertEqual(self.p.turn("s").prep.phase, "review")

    def test_looking_does_not_claim_a_write_or_suppress_promise(self):
        self.begin()
        self.p.receipt("computer_use", {"action":"capture"}, "image", "s")
        self.choose()
        self.assertIsNone(self.p.transform("I checked the display.", "s"))
        self.assertIsNone(self.p.transform("Safari 已開啟，目前正在無聲播放影片。", "s"))
        self.assertIn("receipt", self.p.transform("I opened Safari.", "s"))
        self.assertIn("receipt", self.p.transform("我已經打開了 Safari。", "s"))
        self.assertTrue(self.p.verify("I'll open Safari.", "s"))
