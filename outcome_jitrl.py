"""Comparison and experience correction. See Temir rd/jitrl.ts and life-replay.el."""
from __future__ import annotations

import itertools
import math
import random
from statistics import fmean, stdev

from .judgments import active_matters, field, require, strings
from .ledger import inline, similarity, terms

OUTCOME = """Compare the recorded prediction with observed evidence. Silence means unknown.
A worker summary is a report. Separate the observed result from your interpretation.
Required keys: didAction (nonempty), declined (bool), actual (your interpretation),
matched (yes/partly/no/unknown), error (text), reward (number -1..1), reason (text),
lesson and feeling (text or empty), reconsider (bool), keepFeeling (bool if feeling),
gapOnMind (bool if no), released (array of open matter IDs), left (array of objects
with text and forOther boolean)."""
DEFAULT = dict(k=10, state_threshold=.2, action_threshold=.35)


def validate_outcome(answer, inputs):
    for key in ("didAction", "actual", "reason"):
        field(answer, key)
    for key in ("error", "lesson", "feeling"):
        field(answer, key, blank=True)
    for key in ("declined", "reconsider"):
        field(answer, key, bool)
    require(field(answer, "matched") in ("yes", "partly", "no", "unknown"), "Invalid matched")
    if inputs["provisional"]:
        require(answer["matched"] == "unknown", "Silence is unknown")
    if answer["matched"] == "no":
        field(answer, "gapOnMind", bool)
    if answer["feeling"]:
        field(answer, "keepFeeling", bool)
    r = answer.get("reward")
    require(type(r) in (float, int) and -1 <= r <= 1, "reward must be in [-1,1]")
    require(set(strings(answer, "released")) <= inputs["matters"].keys(), "Unknown matter")
    for item in field(answer, "left", list):
        field(item, "text")
        field(item, "forOther", bool)


class Outcomes:
    def __init__(self, judge, emit):
        self.judge, self.log, self.emit = judge, judge.log, emit

    def evaluate(self, decision, observation=None):
        log = self.log
        sid, did, plan = decision["session"], decision["id"], decision["data"]
        provisional = observation is None

        def closed():
            if provisional and log.latest("user/message", session=sid, after=decision["seq"]):
                return True
            last = log.latest("rd/outcome", cause=did)
            return last and (provisional or not last["data"]["provisional"])

        if closed():
            return
        if observation and observation["kind"] == "user/message":
            if (observation["session"] != sid or plan["stimulus"] != "speech"
                    or observation["seq"] <= decision["seq"]
                    or log.latest("worker/start", cause=did) or log.latest("goal/create", cause=did)):
                return
        if provisional and (log.latest("worker/start", cause=did) or log.latest("goal/create", cause=did)):
            return
        evidence = [did] + ([observation["id"]] if observation else [])
        actual = observation["data"] if observation else {"silence": True}
        inputs = dict(situation=plan["situation"], chosen=plan["candidates"][plan["chosen"]],
                      self_model=log.data("self/model"), matters=active_matters(log),
                      reply=log.data("assistant/message", cause=did).get("text", "")[:3000],
                      receipts=[inline(e) for e in log.browse("tool", cause=did, limit=10)],
                      observation=inline(observation, 2000) if observation else actual,
                      provisional=provisional)
        try:
            a = self.judge.ask("outcome", inputs, OUTCOME, lambda a: validate_outcome(a, inputs),
                               sid, evidence)
        except ValueError as exc:
            log.append("rd/outcome-failed", dict(problem=str(exc), provisional=provisional), sid, evidence)
            return
        with log.transaction():
            if closed() or not log.latest(id=did):
                return
            lessons = []
            known = not provisional and a["matched"] != "unknown"
            if known and a["lesson"].strip():
                lessons.append(log.append("rd/lesson", {"text": a["lesson"]}, sid, evidence)["id"])
            payload = dict(decision_id=did, reward=a["reward"] if known else None, actual=actual,
                           interpretation=a["actual"], lesson_ids=lessons)
            result = log.append("rd/outcome", {**a, **payload, "provisional": provisional}, sid, evidence)
            if not provisional:
                if a["feeling"] and a["keepFeeling"]:
                    log.append("appraisal", dict(feeling=a["feeling"], reconsider=a["reconsider"]), sid, [result["id"]])
                for item in a["left"]:
                    log.append("matter/open", item, sid, [result["id"]])
                if a["matched"] == "no" and a["gapOnMind"]:
                    log.append("matter/open", dict(text=a["error"] or a["actual"], forOther=False), sid, [result["id"]])
                if a["released"]:
                    log.append("matter/release", dict(reason=a["actual"]), sid, a["released"])
        self.emit("outcome_evaluated", payload)
        return result


def params(log):
    for e in log.browse("rd/replay", limit=-1):
        if e["data"]["adopted"]:
            return {k: e["data"]["best"][k] for k in DEFAULT}
    return DEFAULT.copy()


def state_terms(situation):
    parts = [s.partition("：")[2] for s in situation.split("｜")
             if s.partition("：")[0].strip() in ("對方的意圖", "對方的情緒", "話題")]
    return terms(" ".join(parts) if parts else situation)


class History:
    """Freeze evidence at preparation time, including the horizon of each discounted return."""
    def __init__(self, log):
        with log.transaction():
            self.decisions = log.browse("rd/decision", limit=-1)
            self.finals = {o["data"]["decision_id"]: o for o in reversed(log.browse("rd/outcome", limit=-1))
                           if not o["data"]["provisional"] and o["data"]["reward"] is not None}

    def at(self, through=math.inf):
        following, memory = {}, []
        for d in self.decisions:
            if d["seq"] > through:
                continue
            sid, data, did = d["session"], d["data"], d["id"]
            o = self.finals.get(did)
            if not o or o["seq"] > through:
                following.pop(sid, None)
                continue
            result = o["data"]
            following[sid] = result["reward"] + .5 * following.get(sid, 0.)
            memory.append(dict(id=did, seq=d["seq"], situation=data["situation"],
                               action=result["didAction"], outcome=result["interpretation"],
                               return_value=following[sid], outcome_id=o["id"],
                               excluded=[c["action"] for c in data["candidates"] if c["excluded"]]))
        return memory


def neighbors(situation, memory, judged):
    state = state_terms(situation)
    rows = [(e["id"] in judged, similarity(state, state_terms(e["situation"])), e) for e in memory]
    return sorted(rows, key=lambda row: (row[0], row[1], row[2]["seq"]), reverse=True)


def nearby(rows, p):
    return [e for judged, sim, e in rows if judged or sim >= p["state_threshold"]][:p["k"]]


def matches(c, e, shown, threshold):
    if e["id"] in shown:
        return e["id"] in c["same_as"]
    return similarity(terms(c["action"]), terms(e["action"])) >= threshold


def adjust(candidates, near, shown, p, draw=random.random):
    """JitRL §3.2–3.3 with Temir's verbalized logits and explicit subtraction mask."""
    base = [max(.5, c["confidence"]) for c in candidates]
    value = fmean(e["return_value"] for e in near) if near else None
    scored = []
    for c, b in zip(candidates, base):
        support = [e["return_value"] for e in near if matches(c, e, shown, p["action_threshold"])]
        optimistic = draw() < .65 if near and not support else None
        q = fmean(support) if support else (value + 1 / len(near) if optimistic else 0.)
        scored.append(dict(c, support=len(support), optimistic=optimistic, q=q if near else None,
                           advantage=q-value if near else 0., z=math.log(b/sum(base))))
    scale = max(abs(c["advantage"]) for c in scored) + 1e-6
    for c in scored:
        c["adjustment"] = c["advantage"] / scale
        c["score"] = c["z"] + c["adjustment"]
    chosen = max((i for i, c in enumerate(scored) if not c["excluded"]), key=lambda i: scored[i]["score"])
    return scored, chosen


def replay(log):
    """Train on the oldest two thirds. Compare paired validation errors against bootstrap noise."""
    history, current = History(log), params(log)
    cases = [d for d in reversed(history.decisions) if d["id"] in history.finals]
    if len(cases) < 21:
        return {"adopted": False, "reason": "Need 20 predictable decisions", "n": len(cases)}
    split = len(cases)*2//3
    cutoff = cases[split]["data"]["through"]
    train, test = [], []
    targets = {e["id"]: e["return_value"] for e in history.at(cutoff)}
    for i, d in enumerate(cases):
        if i == split:
            targets = {e["id"]: e["return_value"] for e in history.at()}
        data = d["data"]
        memory = history.at(data["through"])
        if not memory or d["id"] not in targets:
            continue
        plan = data["candidates"][data["chosen"]]
        rows = neighbors(data["situation"], memory, data["judged"])
        # Cache lexical action similarity. Explicit negative judgments outrank words.
        row = [(yes, sim, e["return_value"],
                float(e["id"] in plan["same_as"]) if e["id"] in data["shown"]
                else similarity(terms(plan["action"]), terms(e["action"]))) for yes, sim, e in rows]
        (train if i < split else test).append((targets[d["id"]], row, fmean(x[2] for x in row)))
    if not train or len(test) < 2 or len(train)+len(test) < 20:
        return {"adopted": False, "reason": "Insufficient observed prefixes"}

    def errors(group, p):
        for target, row, fallback in group:
            same, near = [], []
            for judged, sim, ret, action_sim in row:
                if len(near) >= p["k"] or (not judged and sim < p["state_threshold"]):
                    break
                near.append(ret)
                if action_sim >= p["action_threshold"]:
                    same.append(ret)
            yield (target - (fmean(same or near) if near else fallback))**2

    grid = itertools.product((5, 10, 20), (.1, .15, .2, .3), (.25, .35, .5))
    options = [current] + [dict(zip(DEFAULT, values)) for values in grid]
    best = min(options, key=lambda p: (round(fmean(errors(train, p)), 12),
                                       sum(p[k] != current[k] for k in current)))
    deltas = [a-b for a, b in zip(errors(test, current), errors(test, best))]
    rng = random.Random(20261029)
    noise = 2 * stdev(fmean(rng.choices(deltas, k=len(deltas))) for _ in range(1000))
    gain = fmean(deltas)

    def metrics(p):
        return dict(p, train_mse=fmean(errors(train, p)), test_mse=fmean(errors(test, p)))

    report = dict(train=len(train), test=len(test), n=len(cases), training_through=cutoff,
                  current=metrics(current), best=metrics(best), gain=gain, noise=noise,
                  adopted=best != current and gain > noise)
    return log.append("rd/replay", report)["data"]
