"""Profile-scoped adapter between Hermes callback payloads and a resident individual."""
from __future__ import annotations

import logging
import os
from threading import RLock, Thread
import time
import uuid

from .deliberate import Deliberation, looking
from .judgments import Judgments, active_matters, field, require, strings
from .ledger import Ledger, clean, encode, inline, visible
from .outcome_jitrl import Outcomes
from .runtime_guard import Turn
from .self_evolution import Evolution, SEEDS
from .senses_rhythm import Rhythm
from .super_agent import Router

logger = logging.getLogger(__name__)
WORK_TOOLS = {"create_goal", "get_goal", "update_goal"}
LOCAL_TOOLS = {"self_revise", "narrate", "opinion", "goal", "appraise", "integrate", "release", "procedure_propose"}


def session_key():
    try:
        from gateway.session_context import get_session_env
    except ImportError:
        return ""
    return get_session_env("HERMES_SESSION_KEY", "")


def text_of(value):
    if isinstance(value, list):
        return "\n".join(p.get("text", "") for p in value if isinstance(p, dict) and p.get("type") in ("text", "input_text"))
    return str(value or "")


def config(ctx, key, default=None):
    return getattr(ctx, "get_config", lambda k, d: d)(key, default)


class Individual:
    def __init__(self, ctx, home, executor=None):
        self.ctx = ctx
        self.log = Ledger(home, getattr(ctx, "redact_text", None))
        self.judge = Judgments(self.log, ctx)
        self.evolution = Evolution(self.judge)
        self.outcomes = Outcomes(self.judge, ctx.emit)
        self.router = Router(self.judge, self.evaluate, self.submit)
        self.rhythm = Rhythm(self.judge, self.router)
        self.turns = {}
        self.continuations = {}
        self.executor = executor
        self.epoch = 0
        self.lock = RLock()
        self.born = False

    def birth(self, persona=None):
        with self.lock:
            if not self.born:
                if persona is None:
                    persona = os.getenv("TEMIR_PERSONA_FILE") or config(self.ctx, "persona")
                self.log.birth(SEEDS, persona)
                self.born = True

    def submit(self, work):
        epoch = self.epoch

        def guarded():
            if epoch != self.epoch:
                return
            try:
                work()
            except Exception as exc:
                logger.warning("Temir background job failed (%s)", type(exc).__name__)

        if self.executor:
            self.executor(guarded)
            return
        try:
            from agent.memory_provider import spawn_context_thread
        except ImportError:
            thread = Thread(target=guarded, name="temir", daemon=True)
        else:
            thread = spawn_context_thread(guarded, name="temir")
        thread.start()

    def evaluate(self, decision, observation):
        self.submit(lambda: self.outcomes.evaluate(decision, observation))

    def extract(self, event):
        body = {"message": event["data"]["text"][:5000], "source": event["kind"]}
        if not body["message"]:
            return
        try:
            result = self.judge.ask("facts", body,
                "Return facts:[text] containing only durable explicit facts or commitments. "
                "Exclude secrets and identifiers. Use [] when none.",
                lambda a: strings(a, "facts"), event["session"], [event["id"]], procs={})
        except ValueError:
            return
        if self.log.latest(id=event["id"]):
            self.log.facts(event, result["facts"])

    def turn(self, sid, tid=""):
        turn = self.turns.get(sid)
        if turn and not turn.ended and (not tid or not turn.turn_id or turn.turn_id == tid):
            return turn

    def begin(self, session_id="", turn_id="", user_message="", parent_session_id="", platform="", **kw):
        self.birth()
        sid = session_id or ""
        cue = text_of(user_message)
        previous = self.turn(sid)
        if previous and turn_id and previous.turn_id == turn_id:
            return
        if previous and not previous.decision_id:
            self.log.append("rd/abandoned", dict(phase=previous.prep.phase), sid, [previous.prep.trigger["id"]])
        key = kw.get("session_key") or session_key()
        surface = self.ctx.session_surface() or platform or "cli"
        if cue.startswith("[Temir continuation "):
            ticket = self.continuations.pop(sid, None)
            if not ticket or ticket[0] != cue or self.turns.get(sid) is not ticket[1]:
                return {"action": "block", "message": "Expired Temir continuation."}
            t = ticket[1]
            t.turn_id, t.ended = turn_id, False
            self.router.busy.add(sid)
            return
        cause = None
        if cue.startswith("[Temir internal "):
            ticket = self.router.tickets.pop(cue, None)
            if not ticket or ticket[2] != sid or not self.router.proactive or self.router.busy:
                return {"action": "block", "message": "Autonomy paused or superseded by human input."}
            source, cause, _ = ticket
        elif parent_session_id:
            source = "task"
            cause = self.log.current("worker/start", "child").get(sid)
        elif platform in ("cron", "system"):
            source = "host"
        else:
            source = "user"
            self.router.busy.add(sid)
            self.router.routes[sid] = key or None
            cause = self.router.admissions.pop(key, None)
            self.continuations.pop(sid, None)
        self.rhythm.observe(human=source == "user")
        prior_speech = self.log.latest("user/message", session=sid) if source == "user" else None
        trigger = self.log.append("user/message" if source == "user" else "message/"+source,
                                  dict(text=cue, source=source, turn_id=turn_id, keyed=bool(key),
                                       preview=cause["data"].get("preview") if cause else None),
                                  sid, [cause and cause["id"]])
        if source == "user":
            for turn in list(self.turns.values()):
                if turn.source in ("goal", "thought", "host"):
                    turn.yielded = True
            self.router.yield_to_user(trigger)
            # A thought or autonomous round can occur between two human messages.
            # Only the response to the previous speech is eligible for this comparison.
            if prior_speech:
                before = self.log.latest("rd/decision", cause=prior_speech["id"], session=sid)
                if before:
                    self.evaluate(before, trigger)
        recalled = self.log.recall(cue, sid, before=trigger["seq"]) if cue else []
        recalled = [e for e in recalled if e["id"] != trigger["id"]]
        stim = {"user": "speech", "thought": "thought"}.get(source, "event")
        prep = Deliberation(self.log, trigger, self.ctx.emit, stim, recalled)
        self.turns[sid] = Turn(prep, turn_id, source, surface, [inline(e) for e in recalled],
                               thread=cause["data"].get("thread", "") if cause else "", key=key,
                               goal_id=cause["data"]["goal_id"] if source == "goal" else "")

    def request(self, request, session_id="", turn_id="", **kw):
        t = self.turn(session_id, turn_id)
        if t:
            return t.refresh(request)

    def guard(self, tool_name, args=None, session_id="", turn_id="", **kw):
        if looking(tool_name, args):
            return
        t = self.turn(session_id, turn_id)
        if not t:
            return {"action": "block", "message": "No active preparation for this turn."}
        if t.source in {"goal", "thought", "host"} and (t.yielded or self.router.busy or not self.router.proactive):
            return {"action": "block", "message": "Autonomous action paused. Yield to human input."}
        if t.source == "task" and tool_name in (LOCAL_TOOLS | {"send_message", "post_message"}):
            return {"action": "block", "message": "Return findings to the resident."}
        if t.source == "goal" and tool_name == "update_goal" and (args or {}).get("goal_id") != t.goal_id:
            return {"action": "block", "message": "This round belongs to another goal."}
        result = t.prep.guard(tool_name, args)
        # Hermes sends a terminal post_tool_call even for blocked tool calls. A
        # direct caller without a call ID may have no such observer.
        if result and not kw.get("tool_call_id"):
            self.receipt(tool_name, args, result["message"], session_id, turn_id, "refused")
        return result

    def receipt(self, tool_name, args=None, result=None, session_id="", turn_id="", status="ok", **kw):
        t = self.turn(session_id, turn_id)
        if not t:
            return
        if status in ("blocked", "denied", "refused", "cancelled") or (status == "error" and
                any(k in str(result).lower() for k in ("denied", "refused", "not permitted", "blocked"))):
            status = "refused"
            t.denied.add(tool_name)
        if tool_name in ("recall", "browse", "deliberate"):
            return
        if status in ("success", "ok"):
            t.denied.discard(tool_name)
        raw = result if isinstance(result, str) else encode(clean(result))
        acting = not looking(tool_name, args) and tool_name not in LOCAL_TOOLS
        data = dict(tool=tool_name, status=status, acting=acting, output=visible(raw[:6000]), call_id=kw.get("tool_call_id"))
        event = self.log.append("tool", data, session_id, [t.prep.trigger["id"], t.decision_id])
        t.receipts.append(dict(tool=tool_name, status=status, id=event["id"], acting=acting))

    def tool(self, name, args, session_id="", **kw):
        self.birth()
        sid = session_id or ""
        t = self.turn(sid, kw.get("turn_id"))
        if name == "recall":
            return [inline(e) for e in self.log.recall(field(args, "query"), sid,
                    limit=max(1, min(25, args.get("limit", 8))), hops=max(0, min(4, args.get("hops", 2))))]
        if name == "browse":
            if args.get("kind") == "matter":
                return active_matters(self.log)
            filters = {k: args[k] for k in ("id", "kind", "session", "cause", "before") if k in args}
            return self.log.browse(**filters, limit=max(1, min(30, args.get("limit", 10))))
        if name == "deliberate":
            require(t, "No active turn")
            return t.prep.answer(args)
        if not looking(name, args):
            block = self.guard(name, args, sid, kw.get("turn_id", ""))
            require(not block, (block or {}).get("message"))
        if name in WORK_TOOLS:
            return self.router.work(name, args, sid, t.source if t else "host", t and t.decision_id)
        if name == "temir_worker":
            return self.router.worker(sid, args)
        if name == "integrate":
            return self.evolution.integrate(sid, args.get("deep") is True)
        return self.evolution.change(name, args, sid)

    def verify(self, final_response="", session_id="", turn_id="", **kw):
        if t := self.turn(session_id, turn_id):
            return t.verify(final_response)

    def transform(self, response_text="", session_id="", turn_id="", **kw):
        t = self.turn(session_id, turn_id)
        text = visible(response_text)
        if t:
            if issue := t.problem(text):
                return issue + " I could not verify a result for this request."
            # Hermes 1.0.4 limits its stop hook to edited files. A single targeted queue
            # continuation also works on non-editing turns. Never replay an operation.
            pending = not t.decision_id and t.source == "user"
            if t.promise(text) or pending:
                directive = t.verify(text)
                if directive:
                    msg = f"[Temir continuation {uuid.uuid4().hex}] " + directive["message"]
                    self.continuations[session_id] = (msg, t)
                    try:
                        if self.ctx.inject_message(msg, session_key=t.key or None):
                            return ("Preparation is incomplete. A follow-up is queued." if pending else
                                    "No action has run yet. A verification step is queued.")
                    except Exception:
                        pass
                    self.continuations.pop(session_id, None)
                    return "No action has run. The host did not accept a continuation."
                if pending:
                    return f"Preparation is incomplete ({t.prep.phase}). No decision was recorded."
                return "The requested action still has no execution receipt. I could not verify it."
        if text != response_text:
            return text or "No visible answer was produced."

    def end(self, session_id="", turn_id="", assistant_response="", **kw):
        t = self.turn(session_id, turn_id)
        if not t:
            return
        t.ended = True
        self.router.busy.discard(session_id)
        if t.goal_id:
            self.router.round_ended(t.goal_id, session_id, t.decision_id)
        if not t.decision_id and session_id not in self.continuations:
            self.log.append("rd/abandoned", dict(phase=t.prep.phase), session_id, [t.prep.trigger["id"]])
        event = self.log.append("assistant/message", dict(text=visible(assistant_response), cue=t.cue[:600],
                                source=t.source, turn_id=turn_id), session_id, [t.prep.trigger["id"], t.decision_id])
        if t.source == "user" and session_id not in self.continuations:
            self.submit(lambda: self.extract(t.prep.trigger))
            self.submit(lambda: self.extract(event))

    def worker_start(self, parent_session_id="", child_session_id="", child_goal="",
                     parent_turn_id="", child_subagent_id=None, **kw):
        t = self.turn(parent_session_id, parent_turn_id)
        self.router.start(parent_session_id, child_session_id, child_goal, t and t.decision_id,
                          t and t.thread, child_subagent_id, t and t.prep.trigger["id"])

    def worker_stop(self, parent_session_id="", child_session_id="", child_status="", child_summary="", **kw):
        self.router.stop(parent_session_id, child_session_id, child_status, child_summary)

    def skill(self, kind, payload):
        self.birth()
        name = field(payload, "skill_name")
        decision = None
        with self.log.transaction():
            if kind == "executed":
                # Bind a resumed checkpoint to its original decision. The Blueprint has no
                # session on a receipt, so ambiguous simultaneous runs stay unassigned.
                run = field(payload, "run_id")
                earlier = self.log.current("skill/executed", "run_id").get(run)
                if earlier and earlier["causes"] and earlier["data"]["skill_name"] == name:
                    decision = self.log.latest("rd/decision", id=earlier["causes"][0])
                elif not earlier:
                    candidates = []
                    for e in self.log.browse("rd/decision", limit=-1):
                        if e["data"].get("chosen_skill") != name or e["data"].get("skill_version") != payload.get("version"):
                            continue
                        if self.log.latest("skill/executed", cause=e["id"]):
                            continue
                        last = self.log.latest("rd/outcome", cause=e["id"])
                        if not last or last["data"]["provisional"]:
                            candidates.append(e)
                    if len(candidates) == 1:
                        decision = candidates[0]
            receipt = self.log.append("skill/"+kind, payload, decision["session"] if decision else "",
                                      [decision and decision["id"]])
        if decision and payload.get("status") in ("complete", "failed"):
            self.evaluate(decision, receipt)

    def idle(self, run=None):
        if not self.log.latest("self/model"):
            return "Awaiting first contact"
        self.birth()
        if self.router.busy:
            return "Human turn active"
        log = self.log
        for speech in log.latest_per_session("user/message"):
            if self.router.busy:
                return "Human turn active"
            if speech["session"] in self.continuations:
                continue
            d = log.latest("rd/decision", cause=speech["id"])
            if not d or log.latest("rd/outcome", cause=d["id"]):
                continue
            reply = log.latest("assistant/message", cause=d["id"])
            if (reply and time.time()-reply["ts"] >= 600 and
                    not log.latest("rd/outcome-failed", cause=d["id"])):
                self.outcomes.evaluate(d)
        last = log.latest("self/integration")
        reconsider = any(log.data(k, after=last["seq"] if last else 0).get("reconsider")
                         for k in ("rd/outcome", "appraisal"))
        if reconsider:
            self.evolution.integrate("", deep=True)
        else:
            self.evolution.resume()
        return self.rhythm.idle()

    def watchdog(self, run=None):
        if not self.log.latest("self/model"):
            return "Awaiting first contact"
        self.birth()
        return f"{len(self.router.watchdog())} watchdog alerts"

    def admission(self, source, text="", session_key="", **kw):
        self.birth()
        return self.router.admit(source, text, session_key)

    def close(self, session_id="", session_key="", **kw):
        for sid, t in list(self.turns.items()):
            if sid == session_id or (session_key and t.key == session_key):
                self.turns.pop(sid, None)
                self.router.busy.discard(sid)
                self.router.routes.pop(sid, None)
                self.continuations.pop(sid, None)
