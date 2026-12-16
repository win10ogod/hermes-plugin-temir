"""Profile-scoped adapter between Hermes callback payloads and a resident individual."""
from __future__ import annotations

import logging
import os
from functools import wraps
from threading import Thread
import time
import uuid

from .deliberate import Deliberation, looking
from .judgments import Judgments, active_matters, field, require, strings
from .ledger import Ledger, clean, encode, grounded_facts, inline, text_parts, visible
from .outcome_jitrl import Outcomes
from .runtime_guard import Turn, strip_think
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
        return text_parts(value)
    return str(value or "")


def receipt_text(result):
    """Keep textual evidence without serializing image, audio or binary payloads."""
    if isinstance(result, dict) and result.get("_multimodal"):
        summary = result.get("text_summary")
        if isinstance(summary, str) and summary.strip():
            return summary
        content = result.get("content")
        return text_of(content) if isinstance(content, (str, list)) else ""
    if isinstance(result, str):
        return result
    if result is None:
        return ""
    try:
        return encode(clean(result))
    except (TypeError, ValueError, RecursionError):
        return "[non-JSON tool result]"


def config(ctx, key, default=None):
    return getattr(ctx, "get_config", lambda k, d: d)(key, default)


def guard_enabled(ctx):
    return config(ctx, "guard", False) is True


def synchronized(method):
    """Keep turn transitions atomic with respect to receipts, session close and reset."""
    @wraps(method)
    def call(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)
    return call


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
        self.lock = self.router.lock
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
        if not body["message"].strip():
            return

        def validate(answer):
            # Judgments also logs the answer in memory/aux, even on a failed attempt.
            raw = answer.copy()
            answer.clear()
            answer["facts"] = grounded_facts(body["message"], strings(raw, "facts"))

        try:
            result = self.judge.ask("facts", body,
                "Extract only durable facts or commitments explicitly stated in message. "
                "Use the speaker's own words in a JSON array of strings under facts. "
                "Exclude secrets and identifiers. Never invent, infer or guess accounts, emails, "
                "playlists, apps, hardware, or model or developer identities. Include only details "
                'literally stated in message. Return {"facts": []} for ordinary commands or requests '
                "or when there is no explicit durable fact or commitment.",
                validate, event["session"], [event["id"]], procs={})
        except ValueError:
            return
        if self.log.latest(id=event["id"]):
            self.log.facts(event, result["facts"])

    def turn(self, sid, tid=""):
        turn = self.turns.get(sid or "")
        if turn and not turn.ended and (not tid or not turn.turn_id or turn.turn_id == tid):
            return turn

    def _abandon(self, t):
        if not t.decision_id and (t.prep.guarded or t.prep.started):
            self.log.append("rd/abandoned", dict(phase=t.prep.phase), t.prep.session, [t.prep.trigger["id"]])

    @synchronized
    def begin(self, session_id="", turn_id="", user_message="", parent_session_id="", platform="", **kw):
        self.birth()
        sid = session_id or ""
        cue = text_of(user_message)
        previous = self.turn(sid)
        if previous and turn_id and previous.turn_id == turn_id:
            return
        if guard_enabled(self.ctx) and cue.startswith("[Temir continuation "):
            ticket = self.continuations.pop(sid, None)
            if not ticket or ticket[0] != cue or self.turns.get(sid) is not ticket[1]:
                return {"action": "block", "message": "Expired Temir continuation."}
            t = ticket[1]
            t.turn_id, t.ended = turn_id, False
            self.router.busy.add(sid)
            return
        key = kw.get("session_key") or session_key()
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
            cause = self.router.admissions.pop(key, None)
            self.continuations.pop(sid, None)
        if previous:
            self._abandon(previous)
        self.rhythm.observe(human=source == "user")
        with self.log.transaction():
            prior_speech = self.log.latest("user/message", session=sid) if source == "user" else None
            if source == "user" and key:
                self.router.record_route(sid, key)
                self.router.routes[sid] = key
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
        self._prepare(trigger, turn_id, source, key, platform, cause)

    def _prepare(self, trigger, turn_id, source, key, platform="", cause=None):
        sid, cue = trigger["session"], trigger["data"]["text"]
        surface = self.ctx.session_surface() or platform or "cli"
        recalled = self.log.recall(cue, sid, before=trigger["seq"]) if cue else []
        recalled = [e for e in recalled if e["id"] != trigger["id"]]
        stim = {"user": "speech", "thought": "thought"}.get(source, "event")
        prep = Deliberation(self.log, trigger, self.ctx.emit, stim, recalled, guard=guard_enabled(self.ctx))
        self.turns[sid] = Turn(prep, turn_id or "", source, surface, [inline(e) for e in recalled],
                               thread=cause["data"].get("thread", "") if cause else "", key=key,
                               goal_id=cause["data"]["goal_id"] if source == "goal" else "")
        return self.turns[sid]

    def _ensure_turn(self, sid, tid, **kw):
        """Called under the lifecycle lock. Missing pre_llm_call is not new human feedback."""
        current = self.turns.get(sid)
        if current and not current.ended:
            if tid and current.turn_id and current.turn_id != tid:
                return None  # A late callback must never replace the current turn.
            if tid:
                current.turn_id = tid
            return current
        if current and tid and current.turn_id == tid:
            return None
        self.birth()
        key = kw.get("session_key") or session_key()
        worker = self.log.current("worker/start", "child").get(sid)
        if worker and self.log.latest("worker/stop", cause=worker["id"]):
            worker = None
        source = "task" if worker or kw.get("parent_session_id") else "user"
        cue = text_of(kw.get("user_message") or kw.get("user_task"))
        trigger = self.log.append("message/recovered", dict(text=cue, source=source, turn_id=tid),
                                  sid, [worker and worker["id"]])
        return self._prepare(trigger, tid, source, key, kw.get("platform"), worker)

    @synchronized
    def request(self, request, session_id="", turn_id="", **kw):
        t = self.turn(session_id, turn_id)
        if t:
            return t.refresh(request)

    def guard(self, tool_name, args=None, session_id="", turn_id="", **kw):
        if not guard_enabled(self.ctx) or looking(tool_name, args):
            return
        return self._guard(tool_name, args, session_id or "", turn_id, **kw)

    @synchronized
    def _guard(self, tool_name, args, session_id, turn_id, **kw):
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

    @synchronized
    def receipt(self, tool_name, args=None, result=None, session_id="", turn_id="", status="ok", **kw):
        session_id = session_id or ""
        t = self._ensure_turn(session_id, turn_id, **kw)
        if not t:
            return
        if tool_name in ("recall", "browse", "deliberate"):
            return
        raw = receipt_text(result)
        status = status or "unknown"
        if status in ("blocked", "denied", "refused", "cancelled") or (status == "error" and
                any(k in raw.lower() for k in ("denied", "refused", "not permitted", "blocked"))):
            status = "refused"
            t.denied.add(tool_name)
        if status in ("success", "ok", "completed"):
            t.denied.discard(tool_name)
        acting = not looking(tool_name, args) and tool_name not in LOCAL_TOOLS
        data = dict(tool=tool_name, status=status, acting=acting, output=visible(raw[:6000]), call_id=kw.get("tool_call_id"))
        event = self.log.append("tool", data, session_id, [t.prep.trigger["id"], t.decision_id])
        t.receipts.append(dict(tool=tool_name, status=status, id=event["id"], acting=acting))

    def tool(self, name, args, session_id="", **kw):
        self.birth()
        sid = session_id or ""
        if name == "deliberate":
            with self.lock:
                t = self._ensure_turn(sid, kw.get("turn_id"), **kw)
                require(t, "This callback belongs to a different or completed turn")
                return t.prep.answer(args)
        args = {} if args is None else args
        require(isinstance(args, dict), "Tool arguments must be an object")
        t = self.turn(sid, kw.get("turn_id"))
        if name == "recall":
            return [inline(e) for e in self.log.recall(field(args, "query"), sid,
                    limit=max(1, min(25, args.get("limit", 8))), hops=max(0, min(4, args.get("hops", 2))))]
        if name == "browse":
            if args.get("kind") == "matter":
                return active_matters(self.log)
            filters = {k: args[k] for k in ("id", "kind", "session", "cause", "before") if k in args}
            return self.log.browse(**filters, limit=max(1, min(30, args.get("limit", 10))))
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
        if not guard_enabled(self.ctx):
            return None
        with self.lock:
            if t := self.turn(session_id, turn_id):
                return t.verify(final_response)

    def transform(self, response_text="", session_id="", turn_id="", **kw):
        if not guard_enabled(self.ctx):
            return strip_think(response_text)
        return self._transform(response_text, session_id or "", turn_id)

    @synchronized
    def _transform(self, response_text, session_id, turn_id):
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

    @synchronized
    def end(self, session_id="", turn_id="", assistant_response="", **kw):
        session_id = session_id or ""
        t = self.turn(session_id, turn_id)
        if not t:
            return
        t.ended = True
        self.router.busy.discard(session_id)
        if t.goal_id:
            self.router.round_ended(t.goal_id, session_id, t.decision_id)
        if session_id not in self.continuations:
            self._abandon(t)
        event = self.log.append("assistant/message", dict(text=visible(assistant_response), cue=t.cue[:600],
                                source=t.source, turn_id=turn_id), session_id, [t.prep.trigger["id"], t.decision_id])
        if t.source == "user" and session_id not in self.continuations:
            for message in (t.prep.trigger, event):
                if message["data"]["text"].strip():
                    self.submit(lambda message=message: self.extract(message))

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
            if (reply and reply["data"].get("text") and time.time()-reply["ts"] >= 600 and
                    not log.latest("rd/outcome-failed", cause=d["id"])):
                try:
                    self.outcomes.evaluate(d)
                except ValueError as exc:
                    logger.warning("Temir idle outcome evaluation failed (%s)", exc)
        last = log.latest("self/integration")
        reconsider = any(log.data(k, after=last["seq"] if last else 0).get("reconsider")
                         for k in ("rd/outcome", "appraisal"))
        try:
            if reconsider:
                self.evolution.integrate("", deep=True)
            else:
                self.evolution.resume()
        except ValueError as exc:
            logger.warning("Temir idle %s failed (%s)", "integration" if reconsider else "resume", exc)
        return self.rhythm.idle()

    def watchdog(self, run=None):
        if not self.log.latest("self/model"):
            return "Awaiting first contact"
        self.birth()
        return f"{len(self.router.watchdog())} watchdog alerts"

    def admission(self, source, text="", session_key="", **kw):
        self.birth()
        return self.router.admit(source, text, session_key)

    @synchronized
    def close(self, session_id="", session_key="", **kw):
        sessions = {session_id or ""} if session_id or not session_key else set()
        if session_key:
            self.router.admissions.pop(session_key, None)
            sessions.update(sid for sid, t in self.turns.items() if t.key == session_key)
        for sid in sessions:
            self.turns.pop(sid, None)
            self.continuations.pop(sid, None)
            self.router.close(sid)

    @synchronized
    def forget_session(self, session_id="", old_session_id="", deleted_ids=None, session_key="", **kw):
        # Gateway resets report the new session as session_id. Retire the old one.
        with self.log.transaction():
            sessions = set(deleted_ids or ())
            if old_session_id or session_id:
                sessions.add(old_session_id or session_id)
            elif session_key:
                sessions.update(e["session"] for e in self.log.latest_per_session("router/route")
                                if e["data"]["session_key"] == session_key)
            for sid in sessions:
                self.close(sid)
                self.router.record_route(sid, None)
