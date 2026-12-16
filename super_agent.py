"""Resident coordination. Hermes owns execution, the ledger owns the durable graph."""
from __future__ import annotations

import hashlib
import time
import uuid
from threading import RLock

from .judgments import field, require
from .ledger import clean, encode, inline

AUTHORITY = {"host": 0, "thought": 1, "goal": 2, "task": 2, "user": 3}
TERMINAL = {"completed", "failed", "cancelled"}


def attr(obj, name, default=""):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def is_local_route(key):
    parts = key.split(":") if isinstance(key, str) else []
    return len(parts) >= 3 and parts[2] == "local"


def channel_hint(surface):
    if surface.lower() in ("telegram", "discord", "slack", "signal", "whatsapp", "im", "wechat"):
        return "IM. Brief, low-noise conclusions and decisions."
    return "Detailed surface. Structured findings, evidence and verification."


def thread_id(source):
    platform = attr(source, "platform")
    path = [attr(platform, "value", platform), attr(source, "scope_id"),
            attr(source, "chat_id"), attr(source, "thread_id")]
    return hashlib.sha256(encode(path).encode()).hexdigest()[:24]


def fast_path(event, channels):
    source = attr(event, "source")
    platform = attr(source, "platform")
    platform = attr(platform, "value", platform)
    text = str(attr(event, "text") or "").strip()
    if text.startswith("/"):
        return None
    if channels and platform not in channels and str(attr(source, "chat_id")) not in channels:
        return dict(action="skip", reason="channel outside Temir allowlist")
    if attr(source, "is_bot", False) or (not text and not attr(event, "media_urls", [])):
        return dict(action="skip", reason="noise")
    return None


class Router:
    def __init__(self, judge, evaluate, submit):
        self.log, self.ctx, self.judge = judge.log, judge.ctx, judge
        self.evaluate, self.submit = evaluate, submit
        self.lock = RLock()
        self.busy = set()
        self.handles = {}
        self.tickets = {}
        self.admissions = {}
        self.routes = {}

    @property
    def proactive(self):
        return self.log.data("settings/proactivity").get("enabled", False) is True

    def record_route(self, sid, key):
        """A null route retires the previous label on explicit reset or deletion."""
        with self.log.transaction():
            if self.log.data("router/route", session=sid).get("session_key") != key:
                self.log.append("router/route", dict(session=sid, session_key=key), sid)

    def close(self, sid):
        self.busy.discard(sid)
        key = self.routes.pop(sid, None)
        if key:
            self.admissions.pop(key, None)
        for msg, (_, _, target) in list(self.tickets.items()):
            if target == sid:
                del self.tickets[msg]

    def admit(self, source, text, session_key):
        """Only admitted messages may enter the model, worker inboxes or persistent log."""
        thread = thread_id(source)
        subscribers = self.subscribers(thread)
        preview = None
        group = attr(source, "chat_type") in ("channel", "group", "thread")
        if group and not subscribers and text:
            try:
                result = self.judge.ask("triage", {"message": clean(text[:1500])},
                    "Does this conversation request or need a response? Give respond:boolean and "
                    "preview:text (a private preliminary analysis, empty if irrelevant).",
                    lambda a: (field(a, "respond", bool), field(a, "preview", blank=True)),
                    procs={}, timeout=2)
            except ValueError:
                result = {"respond": True}
            if not result["respond"]:
                return {"action": "handled"}
            # Speculation is confined to preliminary analysis and read-only retrieval.
            if self.proactive and result.get("preview"):
                hits = self.log.recall(result["preview"], limit=3, record=False)
                preview = dict(hypothesis=result["preview"][:400], leads=[inline(e) for e in hits])
        with self.lock:
            event = self.log.append("router/trigger", dict(thread=thread, text=text, preview=preview))
            self.admissions[session_key] = event
            self.yield_to_user(event)
            for worker in subscribers:
                self.log.append("worker/inbox", dict(thread=thread, reference=inline(event)),
                                worker["data"]["child"], [worker["id"], event["id"]])
        # The resident still answers the human. Workers receive the trigger on their next step.
        return None

    def start(self, parent_session_id, child_session_id, child_goal, decision=None, thread=None,
              child_subagent_id=None, trigger=None):
        data = dict(child=child_session_id, goal=child_goal, worker_id=child_subagent_id, thread=thread)
        start = self.log.append("worker/start", data, parent_session_id, [decision, trigger])
        if thread:
            self.subscribe(start, thread, True)
        return start

    def subscribe(self, start, thread, enabled):
        return self.log.append("worker/subscription", dict(thread=thread, enabled=enabled,
                               child=start["data"]["child"]), start["session"], [start["id"]])

    def subscribers(self, thread):
        workers = []
        for event in self.log.current("worker/start", "child").values():
            if self.log.latest("worker/stop", cause=event["id"]):
                continue
            for sub in self.log.browse("worker/subscription", cause=event["id"], limit=-1):
                if sub["data"]["thread"] == thread:
                    if sub["data"]["enabled"]:
                        workers.append(event)
                    break
        return workers

    def stop(self, parent_session_id, child_session_id, child_status, child_summary):
        log = self.log
        with log.transaction():
            start = log.current("worker/start", "child").get(child_session_id)
            if not start or start["session"] != parent_session_id or log.latest("worker/stop", cause=start["id"]):
                return
            decision = next((e for i in start["causes"] if (e := log.latest("rd/decision", id=i))), None)
            receipt = log.append("worker/stop", dict(child=child_session_id, status=child_status,
                                 summary=child_summary), parent_session_id, [start["id"], *start["causes"]])
        if decision:
            self.evaluate(decision, receipt)
        return receipt

    def worker(self, sid, args):
        """Optional nonblocking lifecycle. Capability-bearing handles stay in the parent process."""
        action = field(args, "action")
        service = self.ctx.subagent_lifecycle
        if action == "start":
            handle = service.launch(dict(goal=field(args, "goal"), parent_session_id=sid))
            wid = handle.subagent_id
            self.handles[sid, wid] = handle

            def collect():
                terminal = service.wait(handle)
                if terminal.completed:
                    result = service.result(handle)
                    start = self.log.current("worker/start", "worker_id").get(wid)
                    if start and result.ready:
                        self.stop(sid, start["data"]["child"], result.terminal_state.value,
                                  result.summary or result.error_message)
                self.handles.pop((sid, wid), None)

            self.submit(collect)
            return dict(status="started", worker_id=wid)
        wid = field(args, "worker_id")
        handle = self.handles.get((sid, wid))
        start = self.log.current("worker/start", "worker_id").get(wid)
        require(start and start["session"] == sid, "Unknown worker for this parent")
        if action == "status":
            return self.log.data("worker/stop", cause=start["id"]) or {
                "status": service.status(handle).state.value if handle else "no live handle"}
        if action in ("subscribe", "unsubscribe"):
            return self.subscribe(start, field(args, "thread"), action == "subscribe")
        require(handle, "No active handle")
        if action == "stop":
            return {"accepted": service.cancel(handle, reason=field(args, "reason")).accepted}
        require(action == "steer", "Unknown worker operation")
        return {"accepted": service.steer(handle, field(args, "text"))}

    def work(self, name, args, sid, source, decision=None):
        log = self.log
        with log.transaction():
            if name == "create_goal":
                gid = "work:" + uuid.uuid4().hex[:16]
                data = dict(goal_id=gid, text=field(args, "text"), status="active", source=source,
                            progress="", zero=0, decision=decision, rounds=0)
                creation = log.append("goal/create", data, sid, [decision])
                return log.append("goal/work", data, sid, [creation["id"]])
            gid = field(args, "goal_id")
            old = log.current("goal/work", "goal_id").get(gid)
            require(old, "Unknown work goal")
            if name == "get_goal":
                return old
            data = old["data"].copy()
            require(data["status"] not in TERMINAL, "Goal already closed")
            require(AUTHORITY[source] >= AUTHORITY[data["source"]] or
                    (source == "goal" and sid == old["session"] and data["status"] == "active"),
                    "Insufficient source authority")
            require(source == "user" or not self.busy, "Yield to the active human request")
            status = field(args, "status")
            require(status in TERMINAL | {"active", "paused"}, "Unknown status")
            progress = field(args, "progress", blank=True).strip()
            if status in TERMINAL:
                require(progress, "Completion requires a result")
            data.update(status=status, scheduled=False, rounds=data["rounds"]+1, progress=progress or data["progress"],
                        zero=0 if progress and progress != data["progress"] else data["zero"]+1)
            event = log.append("goal/work", data, old["session"], [old["id"], decision])
        if status in TERMINAL:
            for did in {data["decision"], decision} - {None}:
                if d := log.latest("rd/decision", id=did):
                    self.evaluate(d, event)
        return event

    def round_ended(self, gid, sid, decision):
        """An autonomous turn that issued no update still consumed a round."""
        with self.log.transaction():
            event = self.log.current("goal/work", "goal_id").get(gid)
            if not event or event["session"] != sid:
                return
            data = event["data"]
            if data.get("scheduled") and data["status"] == "active":
                self.log.append("goal/work", dict(data, scheduled=False, zero=data["zero"]+1,
                                rounds=data["rounds"]+1), sid, [event["id"], decision])

    def yield_to_user(self, trigger):
        with self.lock:
            self.tickets.clear()
            for gid, event in self.log.current("goal/work", "goal_id").items():
                d = event["data"]
                if d["status"] == "active" and (d["source"] != "user" or d.get("scheduled")):
                    self.log.append("goal/work", dict(d, status="paused", scheduled=False, reason="human priority"),
                                    event["session"], [trigger["id"], event["id"]])

    def initiate(self, source, event, text):
        """At most one unsolicited contact until new human speech. Recheck at consumption."""
        with self.lock, self.log.transaction():
            last = self.log.latest("router/initiative")
            user = self.log.latest("user/message")
            if (not self.proactive or self.busy or not user or self.tickets
                    or (last and user["seq"] <= last["seq"]) or user["seq"] > event["seq"]):
                return False
            if event["session"] and event["session"] != user["session"]:
                return False
            if source == "goal":
                active = self.log.current("goal/work", "goal_id").get(event["data"]["goal_id"])
                if active != event or active["data"]["status"] != "active":
                    return False
            target = user["session"]
            key = self.routes.get(target) or self.log.data("router/route", session=target).get("session_key")
            if user["data"].get("keyed") and not key:
                return False
            # A CLI turn counts as speech, but only unscoped initiatives may change destination.
            if not key and not event["session"]:
                for route in self.log.latest_per_session("router/route"):
                    rkey = route["data"]["session_key"]
                    if rkey and not is_local_route(rkey):
                        target, key = route["session"], rkey
                        break
            msg = f"[Temir internal {source} {uuid.uuid4().hex}] {text}"
            if not self.ctx.inject_message(msg, session_key=key):
                if event["session"] or not is_local_route(key):
                    return False
                # An ephemeral local CLI session may have closed since the user spoke;
                # fall back to the most recent durable messaging route for unscoped initiatives.
                fallback = None
                for route in self.log.latest_per_session("router/route"):
                    rkey = route["data"]["session_key"]
                    if rkey and not is_local_route(rkey):
                        if self.ctx.inject_message(msg, session_key=rkey):
                            fallback = route["session"]
                            break
                if fallback is None:
                    return False
                target = fallback
            self.tickets[msg] = (source, event, target)
            self.log.append("router/initiative", dict(source=source), target, [event["id"]])
            if source == "goal":
                self.log.append("goal/work", dict(event["data"], scheduled=True), event["session"], [event["id"]])
            return True

    def watchdog(self, now=None, stall_seconds=3600):
        """Independent of the turn loop. Detect repeated non-progress, lost activity and drift."""
        now = time.time() if now is None else now
        log, incidents, ready = self.log, [], []
        subjects = []
        for start in log.current("worker/start", "child").values():
            if not log.latest("worker/stop", cause=start["id"]):
                recent = log.latest("tool", session=start["data"]["child"], after=start["seq"])
                subjects.append((start, recent or start, start["data"]["goal"], recent and inline(recent)))
        for event in log.current("goal/work", "goal_id").values():
            data = event["data"]
            if data["status"] == "active":
                subjects.append((event, event, data["text"], data["progress"]))
        for subject, last, target, progress in subjects:
            data = subject["data"]
            issue = None
            if data.get("zero", 0) >= 2:
                issue = "zero-progress"
            elif now-last["ts"] >= stall_seconds:
                issue = "stalled"
            elif progress:
                try:
                    check = self.judge.ask("watchdog", dict(target=target, observation=progress),
                        "Judge direction against target. Return drifting:boolean and reason:text.",
                        lambda a: (field(a, "drifting", bool), field(a, "reason")), procs={})
                    if check["drifting"]:
                        issue = "drift"
                except ValueError:
                    pass
            if not issue:
                if subject["kind"] == "goal/work" and not data.get("scheduled"):
                    ready.append(subject)
                continue
            with log.transaction():
                if subject["kind"] == "goal/work":
                    if log.current("goal/work", "goal_id")[data["goal_id"]] != subject:
                        continue
                elif log.latest("worker/stop", cause=subject["id"]):
                    continue
                if log.latest("watchdog/alert", cause=last["id"]):
                    continue
                alert = log.append("watchdog/alert", dict(issue=issue, target=target), subject["session"],
                                   [subject["id"], last["id"]])
                incidents.append(alert)
                if subject["kind"] == "goal/work":
                    log.append("goal/work", dict(data, status="paused", reason=issue), subject["session"],
                               [subject["id"], alert["id"]])
                else:
                    log.append("worker/inbox", dict(reference=inline(alert)), data["child"], [alert["id"]])
        if ready:
            selected = max(ready, key=lambda e: AUTHORITY[e["data"]["source"]])
            self.initiate("goal", selected, encode(inline(selected)))
        return incidents
