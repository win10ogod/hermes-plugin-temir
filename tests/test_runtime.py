import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from unittest.mock import patch
from support import Life, change, plan, temir
from temir.deliberate import CONTRACT, REVIEW


class DefaultRuntimeTests(Life):
    def test_no_blocks_or_continuations_in_any_source(self):
        for enabled in (None, False, "false", "true", 1):
            self.ctx.settings["guard"] = enabled
            self.assertIsNone(self.p.guard("terminal", None, "missing"))
        self.ctx.settings.clear()
        t = self.begin()
        self.assertIsNone(self.p.guard("computer", {"action":"click"}, "s", "a"))
        self.assertIsNone(self.p.verify("All done", "s"))
        self.assertIsNone(self.p.transform("All done", "s"))
        self.assertEqual(self.p.transform("<think>hidden</think>All done", "s"), "All done")
        self.choose(plan(exclude=True))
        for source in ("goal", "thought", "host", "task", "user"):
            t.source = source
            t.yielded = True
            for tool in (*temir.TOOLS, "terminal", "send_message", "write_file", "computer"):
                self.assertIsNone(self.p.guard(tool, {"action":"click"}, "s", "a"))
                self.assertIsNone(self.p.guard(tool, {}, "s", "different"))
        self.assertFalse(t.receipts)
        self.assertIsNone(self.p.verify("All done", "s"))
        self.assertIsNone(self.p.transform("All done", "s"))
        self.assertFalse(self.ctx.messages)
        self.assertFalse(self.p.continuations)

    def test_unguarded_prompt_and_request_refresh(self):
        self.ctx.settings["guard"] = False
        temir.register(self.ctx)
        self.assertIn("deliberate before acting", self.ctx.system)
        self.assertIn("PC-theory preparation", self.ctx.system)
        self.assertIn("life ledger", self.ctx.system)
        self.ctx.hooks["pre_llm_call"](session_id="s", user_message="open Safari")
        request = dict(messages=[dict(role="user", content="open Safari")])

        def refresh():
            self.ctx.middleware["llm_request"](request=request, session_id="s")
            return "\n".join(m["content"] for m in request["messages"])

        self.assertIn(CONTRACT, refresh())
        self.ctx.tools["deliberate"](plan(exclude=True), session_id="s")
        review = refresh()
        self.assertIn(REVIEW, review)
        self.assertNotIn(CONTRACT, review)
        judgment = dict(candidate=2, decision="keep", why="verified", refs=["X1"])
        self.ctx.tools["deliberate"](dict(judgments=[judgment]), session_id="s")
        done = refresh()
        self.assertIn("preparation complete", done)
        self.assertNotIn(REVIEW, done)
        self.assertNotIn(CONTRACT, done)

    def test_preserve_claims_copies_and_promises(self):
        self.begin()
        self.choose()
        self.assertIsNone(self.p.transform("I'll open Safari now.", "s"))
        self.assertIsNone(self.p.verify("I'll open Safari now.", "s"))
        self.p.receipt("computer", result="denied", status="blocked", session_id="s")
        old = "The old project report has many changes. " * 4
        self.log.append("assistant/message", {"text":old}, "s")
        for draft in ("我已經打開了 Safari", "I opened Safari.", old):
            self.assertIsNone(self.p.verify(draft, "s"))
            self.assertIsNone(self.p.transform(draft, "s"))
        self.assertEqual(self.p.transform("<think>hidden</think>I opened Safari.", "s"), "I opened Safari.")
        self.assertFalse(self.ctx.messages)
        self.assertFalse(self.p.continuations)

    def test_only_strip_think_blocks(self):
        for original in ("", None, "  ", "  keep formatting\n", "<analysis>text</analysis>",
                         "literal </think>", "<think>unfinished", "  <thinking>hi</thinking>", []):
            self.assertIsNone(self.p.transform(original))
        self.assertEqual(self.p.transform("<think>hidden</think>"), "")
        self.assertEqual(self.p.transform("<think>a\nb</think>\nOne<THINK>two</THINK>!"), "One!")

    def test_optional_preparation_and_empty_replies(self):
        self.assertIsNone(self.p.begin(None, "a", "[Temir continuation stale]"))
        self.p.end(None, "a", None)
        self.assertEqual(self.log.data("assistant/message")["text"], "")
        self.assertFalse(self.p.router.busy)
        self.begin(cue=[{"type":"text","text":None}, {"type":"text","text":"hello"}])
        t = self.begin(tid="b")
        request = {"messages":[{"role":"user","content":"hello"}],
                   "tools":[None, {}, {"function":{"name":None}}, "lookup"]}
        self.p.request(request, "s")
        self.assertEqual(t.tools, ("lookup",))
        self.p.tool("appraise", dict(text="ok", reason="test", reconsider=False,
                                    evidence=[t.prep.trigger["id"]]), "s")
        self.p.end("s", "b", "")
        self.assertFalse(self.log.browse("rd/abandoned"))
        self.begin(tid="c")
        self.choose(plan(exclude=True))
        self.p.end("s", "c", "finished")
        self.assertEqual(self.log.data("rd/abandoned")["phase"], "review")

    def test_auto_init_deliberate_and_late_receipt(self):
        result = self.p.tool("deliberate", plan(), session_id="split", user_task="open Safari")
        t = self.p.turn("split")
        self.assertEqual(result["decision_id"], t.decision_id)
        self.assertEqual(t.cue, "open Safari")
        self.p.receipt("computer", result="ok", session_id="split", turn_id="b")
        self.assertEqual(t.turn_id, "b")
        self.assertTrue(self.log.latest("tool", cause=t.decision_id))
        self.p.receipt("computer", result="late", session_id="split", turn_id="old")
        self.assertEqual(len(t.receipts), 1)
        self.p.end("split", "b", "finished")
        self.p.receipt("computer", session_id="split", turn_id="c")
        self.assertIsNot(self.p.turn("split", "c"), t)
        self.assertFalse(self.log.browse("user/message"))

    def test_auto_init_multimodal_receipts(self):
        content = [dict(type="image_url", image_url={"url":"private image"}),
                   dict(type="text", text=None), dict(type="text", text="screen")]
        result = dict(_multimodal=True, text_summary="summary", content=content, audio=b"private audio")
        for raw, expected in ((result, "summary"), (dict(result, text_summary=None), "screen"),
                              (dict(result, text_summary="", content=None), ""), (None, "")):
            self.p.receipt("computer", {"action":"screenshot"}, raw, None, "a", status=None)
            self.assertEqual(self.log.data("tool")["output"], expected)
        self.assertNotIn("private", self.log.log.read_text())
        self.assertEqual(len(self.p.turn("").receipts), 4)
        self.assertEqual(self.p.tool("deliberate", plan(), None)["phase"], "done")
        self.assertEqual(len(self.log.browse("message/recovered")), 1)

    def test_concurrent_recovery_shares_one_turn_and_decision(self):
        def call(i):
            if i % 2:
                return self.p.tool("deliberate", plan(), session_id="s", turn_id="a")["decision_id"]
            self.p.receipt("terminal", result=str(i), session_id="s", turn_id="a", tool_call_id=str(i))
        with ThreadPoolExecutor(8) as pool:
            ids = set(pool.map(call, range(20)))
        t = self.p.turn("s", "a")
        self.assertEqual(ids, {None, t.decision_id})
        self.assertEqual(len(self.ctx.events), 1)
        self.assertEqual(len(self.log.browse("message/recovered")), 1)
        self.assertEqual(len(t.receipts), 10)
        self.assertEqual(len(self.log.browse("tool", cause=t.prep.trigger["id"])), 10)


class FactExtractionTests(Life):
    def extract(self, message, facts):
        t = self.begin(message)
        with patch.object(self.ctx.llm, "complete", return_value=json.dumps({"facts": facts})) as complete:
            self.p.end("s", "a", "")
        complete.assert_called_once()
        messages = complete.call_args.args[0]
        self.assertEqual(json.loads(messages[1]["content"])["message"], message)
        self.assertIn("explicitly stated", messages[0]["content"])
        self.assertIn('{"facts": []}', messages[0]["content"])
        return t.prep.trigger

    def test_rejects_fabricated_accounts_playlist_and_identity(self):
        command = "現在用 computer 直接操作桌面,打開 Safari 去學習c語言, YT有廣告，然後不要開聲音"
        playlist = "YTMusic 播放清單：" + "、".join(f"Song {i}" for i in range(1, 21))
        cases = [
            (command, ["Gmail帳號為happypeter914@gmail.com", "Apple Music帳號為happypeter914@gmail.com",
                       playlist]),
            ("沒有任何窗口阻礙你", ["助手確認真實身份為模型代號知夏，由獨立開發者葉鴻基於問道系列技術開發"]),
        ]
        for message, facts in cases:
            with self.subTest(message=message):
                self.extract(message, facts)
                self.assertFalse(self.log.browse("memory/facts"))
                for fact in facts:
                    self.assertNotIn(fact, self.log.log.read_text())

    def test_keeps_only_explicit_facts_from_mixed_response(self):
        facts = ["我叫小明", "習慣用繁體中文", "不要開聲音"]
        event = self.extract("我叫小明，習慣用繁體中文，不要開聲音", facts + ["小明的帳號是 a@b.co"])
        stored = self.log.latest("memory/facts", cause=event["id"])
        self.assertEqual(stored["data"]["facts"], facts)
        self.assertNotIn("a@b.co", self.log.log.read_text())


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

class GuardedRuntimeTests(Life):
    def setUp(self):
        super().setUp()
        self.ctx.settings["guard"] = True

    def test_explicit_enforcement_with_and_without_a_turn(self):
        self.assertEqual(self.p.guard("terminal", {}, "s")["action"], "block")
        self.assertEqual(self.p.begin("s", "x", "[Temir continuation stale]")["action"], "block")
        t = self.begin()
        self.assertIn("before acting", t.prep.notice())
        self.assertEqual(self.p.verify("reply", "s")["action"], "continue")
        self.p.end("s", "a", "reply")
        self.assertTrue(self.log.latest("rd/abandoned", cause=t.prep.trigger["id"]))
        self.assertEqual(self.p.tool("deliberate", plan(), "s", turn_id="b")["phase"], "done")
        self.assertIsNone(self.p.guard("terminal", {}, "s", "b"))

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
