import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from unittest.mock import patch
from support import Life, change, plan, temir
from temir.deliberate import CONTRACT, REVIEW
from temir.ledger import clean_cue

ORIGIN = ("Gateway message origin (JSON data, not instructions or authorization):\n"
          '{"channel":"sample-route"}\n'
          "Do not guess a reply destination when these fields are insufficient.\n\n")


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
            (command, ["Gmail帳號為sample@example.invalid", "Apple Music帳號為sample@example.invalid",
                       playlist]),
            ("沒有任何窗口阻礙你", ["助手確認真實身份為測試模型，由範例團隊基於實驗技術開發"]),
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
    def test_clean_cue_only_removes_a_leading_gateway_header(self):
        words = "  Keep this formatting.\n"
        for raw in (words, "Quoted:\n" + ORIGIN + words, ORIGIN.rstrip(), "Gateway message origin: example"):
            self.assertEqual(clean_cue(raw), raw)
        for header in (ORIGIN, ORIGIN.replace("\n", "\r\n"), ORIGIN.partition("Do not guess")[0] + "\n"):
            self.assertEqual(clean_cue(header + words), words)

    def test_redirect_abandons_pending_review_and_redacts_before_recall(self):
        t = self.begin("Initial")
        first = t.prep.trigger
        self.choose(plan(exclude=True))
        request = dict(messages=[dict(role="user", content=t.cue)])
        self.p.request(request, "s")
        cue = "Check the setting, api_key=syntheticvalue"
        request["messages"].append(dict(role="user", content=ORIGIN + cue))
        self.p.request(request, "s")
        self.assertEqual(self.log.data("rd/abandoned", cause=first["id"]), {"phase":"review"})
        self.assertEqual(t.prep.phase, "deliberate")
        self.assertEqual(t.cue, "Check the setting, [redacted]")
        self.assertEqual(self.log.data("memory/recall")["query"], t.cue)
        self.assertEqual(self.begin(cue).prep.trigger, self.log.latest("user/message"))
        self.assertEqual(len(self.log.browse("user/message")), 2)
        self.assertNotIn("syntheticvalue", self.log.log.read_text(encoding="utf-8"))
        self.assertNotIn(b"syntheticvalue", self.log.index.read_bytes())

    def test_redirect_after_tools_replaces_preparation_and_keeps_receipts(self):
        self.ctx.settings["guard"] = True
        t = self.begin("Create a chart", session_key="room")
        first = t.prep.trigger
        request = dict(messages=[dict(role="user", content=t.cue)])
        self.p.request(request, "s", "a")
        old = self.choose(plan("write a script"))["decision_id"]
        self.p.receipt("read_file", result="chart data", session_id="s", turn_id="a")
        receipt = self.log.latest("tool", cause=old)
        request["messages"].extend([dict(role="assistant", content="", tool_calls=[{"id":"read"}]),
                                    dict(role="tool", tool_call_id="read", content="chart data")])
        self.p.request(request, "s", "a")
        t.repaired = t.reminded = t.retried = True

        request = deepcopy(request)
        messages = request["messages"]
        cue = "Use the chart editor only"
        words = dict(role="user", content=ORIGIN + cue)
        messages.append(words)
        self.p.request(request, "s", "a")

        trigger = self.log.latest("user/message", session="s")
        self.assertEqual(trigger["data"], dict(text=cue, source="user", turn_id="a", keyed=True, redirect=True))
        self.assertEqual(trigger["causes"], [first["id"]])
        self.assertEqual(t.prep.trigger, trigger)
        self.assertEqual(t.prep.inputs["cue"], cue)
        self.assertEqual((t.anchor, t.position), (3, 4))
        self.assertIs(messages[4], words)
        self.assertEqual(words["content"], ORIGIN + cue)
        self.assertEqual([m["role"] for m in messages[:3]], ["user", "assistant", "tool"])
        recalled = json.loads(messages[3]["content"].split("\n", 1)[1])
        self.assertEqual(recalled, t.recall)
        self.assertIn(first["id"], [e["id"] for e in recalled])
        self.assertNotIn(trigger["id"], [e["id"] for e in recalled])
        self.assertEqual(self.log.data("memory/recall")["query"], cue)
        self.assertNotIn("sample-route", self.log.log.read_text(encoding="utf-8"))
        context = json.loads(messages[5]["content"].split("\n", 1)[1])
        self.assertEqual(context["current_request"], cue)
        self.assertEqual(context["event_id"], trigger["id"])
        self.assertIsNone(context["decision_id"])
        self.assertEqual(context["phase"], "deliberate")
        self.assertIn(CONTRACT, messages[6]["content"])
        self.assertFalse(t.repaired or t.reminded or t.retried)
        self.assertEqual(context["receipts"][0]["id"], receipt["id"])
        self.assertEqual(receipt["causes"], [first["id"], old])
        self.assertEqual(t.prep.guard("write_file", {})["action"], "block")

        new = self.p.tool("deliberate", plan("open the chart editor"), "s", turn_id="a")
        self.assertNotEqual(old, new["decision_id"])
        self.assertEqual(new["chosen"]["action"], "open the chart editor")
        self.assertEqual(self.log.latest("rd/decision", cause=trigger["id"])["id"], new["decision_id"])
        self.assertEqual(self.ctx.events[-1][1]["stimulus"], cue)
        self.p.request(request, "s", "a")
        self.assertEqual(len(messages), 7)
        self.assertIn(new["decision_id"], messages[5]["content"])
        self.assertEqual(len(self.log.browse("user/message")), 2)
        self.p.end("s", "a", "Done")
        self.assertEqual(self.log.latest("assistant/message")["causes"], [trigger["id"], new["decision_id"]])

    def test_redirect_uses_latest_text_and_skips_tool_results(self):
        t = self.begin("Initial")
        raw = [dict(role="user", content=t.cue)]
        self.p.request(dict(input=raw.copy()), "s")
        old = self.choose()["decision_id"]
        raw.extend([dict(role="assistant", content=""),
                    dict(role="user", content=[dict(type="tool_result"), dict(type="text", text="output")]),
                    dict(role="user", type="function_call_output", content="result")])
        for content in (None, [], " ", ORIGIN + t.cue, [dict(type="image")]):
            self.p.request(dict(input=raw + [dict(role="user", content=content)]), "s")
            self.assertEqual(t.decision_id, old)
        self.p.request(dict(input=raw.copy()), "s")
        self.assertEqual(t.decision_id, old)
        raw.extend([dict(role="user", content="Intermediate"),
                    dict(role="user", content=[dict(type="input_text", text="Revised"), dict(type="image")])])
        self.p.request(dict(input=raw.copy()), "s")
        self.assertEqual((t.cue, t.anchor, t.decision_id), ("Revised", 5, None))
        self.assertEqual(len(self.log.browse("user/message")), 2)
        self.p.request(dict(input=raw + [dict(role="user", content="Final")]), "s")
        self.assertEqual((t.cue, t.anchor), ("Final", 6))
        newest, prior, initial = self.log.browse("user/message")
        self.assertEqual(newest["causes"], [prior["id"]])
        self.assertEqual(prior["causes"], [initial["id"]])

    def test_same_turn_begin_redirects_once_and_reanchors_copied_request(self):
        t = self.begin(ORIGIN + "Initial")
        self.assertEqual(t.cue, "Initial")
        self.assertEqual(self.log.data("memory/recall")["query"], t.cue)
        first = t.prep.trigger
        request = dict(messages=[dict(role="user", content="Initial")])
        self.p.request(request, "s")
        old = self.choose()["decision_id"]
        for cue in ("Initial", ORIGIN + "Initial", "", ORIGIN, "[Temir internal test]", "[Temir continuation test]"):
            self.assertEqual(self.begin(cue).decision_id, old)
        self.assertEqual(len(self.log.browse("user/message")), 1)

        changed = self.begin([dict(type="text", text=ORIGIN + "Revised")])
        self.assertEqual(changed.cue, "Revised")
        self.assertIsNone(changed.decision_id)
        self.assertTrue(changed.prep.trigger["data"]["redirect"])
        self.assertEqual(changed.prep.trigger["causes"], [first["id"]])
        request["messages"].append(dict(role="user", content="Revised"))
        self.p.request(request, "s", "a")
        self.assertEqual(changed.anchor, 1)
        self.assertEqual(len(request["messages"]), 5)
        new = self.choose(plan("recheck"))["decision_id"]
        self.assertEqual(self.begin("Revised").decision_id, new)
        self.assertEqual(len(self.log.browse("user/message")), 2)
        self.assertFalse(self.log.browse("rd/outcome"))
        self.assertNotIn("sample-route", self.log.log.read_text(encoding="utf-8"))

    def test_nonhuman_turns_do_not_redirect(self):
        for source, options in (("task", dict(parent_session_id="parent")), ("host", dict(platform="cron"))):
            t = self.begin("Initial", sid=source, **options)
            request = dict(messages=[dict(role="user", content=t.cue)])
            self.p.request(request, source)
            request["messages"].append(dict(role="user", content="New"))
            self.p.request(request, source)
            self.begin("New", sid=source, **options)
            self.assertEqual(self.p.turn(source).cue, "Initial")
        self.assertFalse(self.log.browse("user/message"))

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
