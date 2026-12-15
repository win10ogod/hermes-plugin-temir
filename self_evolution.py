"""Mutable projections and ADR-0008 propose, probe and compose."""
from __future__ import annotations

from .judgments import active_matters, field, procedures, require, strings
from .ledger import inline
from .outcome_jitrl import replay

SEEDS = {
    "deliberate": "I consider the situation, each person, relevant memories and what moves me. "
                  "I imagine distinct actions and consequences and compare past experiences by substance.",
    "subtract": "I subtract what I judge I should not do. I revisit my reasons in light of what "
                "happened when I tried or excluded similar actions.",
    "outcome": "I compare expectations with events and assess the consequences by what I value. "
               "I distinguish evidence, my interpretation and what still weighs on me.",
    "integrate": "I examine discrepancies and changes since my last reflection. I look for continuity "
                 "and adaptation in experience. I can change my account of myself or leave it intact.",
    "thought": "I notice what is still on my mind and consider whether to let it go, rest or act. "
               "I consider the timing and frequency of contact. I can stay quiet.",
}
KINDS = {"self_revise": "self/model", "narrate": "self/narrative", "opinion": "opinion",
         "goal": "goal/change", "appraise": "appraisal"}
CRITERIA = ("stability", "adaptability")
CHANGE = """text, reason, evidence:[existing event IDs], stability and adaptability
(each {holds:boolean, why:text, evidence:[existing event IDs]})"""
INTEGRATE = f"""Give reflection, contradictions:[text], changes:[] and procedures:[].
Each change has tool (self_revise/narrate/opinion/goal) and {CHANGE}. Include topic for opinion
or status (active/paused/achieved/abandoned) and optional existing goal_id for goal.
A procedure has name and {CHANGE}. Supply at most one complete procedure replacement."""
COMPOSE = """Compare the two current outputs and the proposed output for each situation.
Return verdict (adopt/revise/reject) and reasons (nonempty array of {situation:'S1',
difference:concrete observed difference, beyondNoise:boolean}). Adoption requires evidence
beyond variation between current outputs. For revise include a complete replacement text."""


def evidence(log, a):
    ids = strings(a, "evidence")
    require(ids and all(log.latest(id=i) for i in ids), "Cite existing evidence IDs")
    return ids


def validate_change(log, a, name):
    field(a, "text")
    field(a, "reason")
    evidence(log, a)
    if name == "appraise":
        field(a, "reconsider", bool)
        return
    for key in CRITERIA:
        item = field(a, key, dict)
        field(item, "holds", bool)
        field(item, "why")
        evidence(log, item)
    if name == "opinion":
        field(a, "topic")
    if name == "goal":
        require(field(a, "status") in ("active", "paused", "achieved", "abandoned"), "Invalid goal status")
        if a.get("goal_id"):
            require(field(a, "goal_id") in log.current("goal/change", "goal_id"), "Unknown personal goal")
    if name == "procedure_propose":
        require(field(a, "name") in SEEDS and len(a["text"]) <= 4000, "Invalid procedure name or length")


def validate_integration(log, a):
    field(a, "reflection")
    strings(a, "contradictions")
    for c in field(a, "changes", list):
        tool = field(c, "tool")
        require(tool in KINDS and tool != "appraise", "Unknown revision tool")
        validate_change(log, c, tool)
    proposals = field(a, "procedures", list)
    require(len(proposals) <= 1, "One procedure per integration")
    for p in proposals:
        validate_change(log, p, "procedure_propose")


def validate_verdict(a, cases):
    verdict = field(a, "verdict")
    require(verdict in ("adopt", "revise", "reject"), "Invalid verdict")
    reasons = field(a, "reasons", list)
    require(reasons, "Cite a concrete difference")
    for r in reasons:
        require(field(r, "situation") in cases, "Cite a listed S ID")
        field(r, "difference")
        field(r, "beyondNoise", bool)
    if verdict == "adopt":
        require(any(r["beyondNoise"] for r in reasons), "No evidence beyond noise")
    if verdict == "revise":
        require(len(field(a, "text")) <= 4000, "Invalid revision length")


def probe_validator(log, purpose, inputs):
    from .deliberate import validate_full, validate_review
    from .outcome_jitrl import validate_outcome
    from .senses_rhythm import validate_thought
    if purpose == "integrate":
        return lambda a: validate_integration(log, a)
    check = {"deliberate": validate_full, "subtract": validate_review,
             "outcome": validate_outcome, "thought": validate_thought}[purpose]
    return lambda a: check(a, inputs)


class Evolution:
    def __init__(self, judge):
        self.log, self.judge = judge.log, judge

    def change(self, name, args, sid):
        log = self.log
        with log.transaction():
            if name == "release":
                ids = strings(args, "ids")
                require(ids and set(ids) <= active_matters(log).keys(), "Cite open matter IDs")
                return log.append("matter/release", {"reason": field(args, "reason")}, sid, ids)
            validate_change(log, args, name)
            data = dict(args)
            refs = list(args["evidence"])
            if name != "appraise":
                for key in CRITERIA:
                    refs.extend(args[key]["evidence"])
                if not all(args[key]["holds"] for key in CRITERIA):
                    return log.append("self/proposal", dict(data, tool=name, status="deferred"), sid, refs)
            if name == "procedure_propose":
                baseline = procedures(log)[args["name"]]
                proposal = log.append("procedure/proposal", dict(data, base=baseline["version"]), sid, refs)
            else:
                kind = KINDS[name]
                if name == "appraise":
                    data["feeling"] = data["text"]
                if name == "goal":
                    import uuid
                    data["goal_id"] = data.get("goal_id") or "g:" + uuid.uuid4().hex[:12]
                if name in ("self_revise", "narrate"):
                    data.update(version=log.data(kind)["version"]+1, source="self")
                return log.append(kind, data, sid, refs)
        return self.gate(proposal)

    def integrate(self, sid, deep=False):
        log = self.log
        last = log.latest("self/integration")
        events = log.browse(after=last["seq"] if last else 0, limit=120)
        useful = [inline(e) for e in events if e["kind"] not in ("memory/aux", "memory/recall", "procedure/probe")]
        inputs = dict(deep=deep, recent=useful[:30], self_model=log.data("self/model"),
                      narrative=log.data("self/narrative"), procedures=procedures(log),
                      open_matters=active_matters(log), decisions=log.browse("procedure/decision", limit=3))
        answer = self.judge.ask("integrate", inputs, INTEGRATE, lambda a: validate_integration(log, a),
                                sid, [e["id"] for e in useful[:30]])
        event = log.append("self/integration", answer, sid, [e["id"] for e in useful[:30]])
        for item in answer["changes"]:
            self.change(item["tool"], item, sid)
        for text in answer["contradictions"]:
            log.append("matter/open", dict(text=text, forOther=False), sid, [event["id"]])
        if answer["procedures"]:
            self.change("procedure_propose", answer["procedures"][0], sid)
        else:
            self.resume()
        return dict(event=event, replay=replay(log))

    def resume(self):
        for p in reversed(self.log.browse("procedure/proposal", limit=-1)):
            if not self.log.latest("procedure/decision", cause=p["id"]):
                return self.gate(p)

    def situations(self, proposal):
        log, name = self.log, proposal["data"]["name"]
        evidence_ids = set(proposal["causes"])
        for i in proposal["causes"]:
            evidence_ids.update(log.latest(id=i)["causes"])
        cases = []
        for e in log.browse("memory/aux", limit=-1):
            d = e["data"]
            if d["probe"] or d["problem"] or name not in d["procedures"]:
                continue
            related = evidence_ids.intersection([e["id"], *e["causes"]])
            cases.append((bool(related), e))
        return [e for _, e in sorted(cases, key=lambda pair: pair[0], reverse=True)[:3]]

    def gate(self, proposal):
        log, pid, sid = self.log, proposal["id"], proposal["session"]
        spec = proposal["data"]
        name, text = spec["name"], spec["text"]
        procs = procedures(log)
        current = procs[name]
        reused = 0

        def decide(verdict, **extra):
            with log.transaction():
                existing = log.latest("procedure/decision", cause=pid)
                if existing:
                    return existing
                require(log.latest(id=pid), "Life changed during probe")
                if procedures(log)[name]["version"] != spec["base"]:
                    verdict = "stale"
                calls = len(log.browse("memory/aux", cause=pid, limit=-1))
                record = dict(proposal=pid, name=name, verdict=verdict, calls=calls, reused=reused,
                              gate="noise", measured=False, delta_chars=len(text)-len(current["text"]), **extra)
                decision = log.append("procedure/decision", record, sid, [pid])
                if verdict == "adopt":
                    log.append("procedure/version", dict(name=name, text=text, version=spec["base"]+1,
                               reason=spec["reason"], source="self", proposal=pid), sid, [pid, decision["id"]])
                return decision

        cases = self.situations(proposal)
        if not cases:
            return decide("unprobed")
        if current["version"] != spec["base"] or text == current["text"]:
            return decide("unchanged")
        controls = {}
        try:
            for iteration in (1, 2):
                comparisons = {}
                for number, event in enumerate(cases, 1):
                    d = event["data"]
                    methods = {k: procs[k] for k in d["procedures"]}
                    check = probe_validator(log, d["purpose"], d["input"])

                    def run(method):
                        return self.judge.ask(d["purpose"], d["input"], d["contract"], check,
                                              sid, [pid, event["id"]], procs=method, probe=True)

                    key = "S" + str(number)
                    if key not in controls:
                        controls[key] = [run(methods), run(methods)]
                    else:
                        reused += 2
                    proposed = run({**methods, name: dict(current, text=text)})
                    result = dict(input=d["input"], current=controls[key], proposed=proposed)
                    if d["purpose"] in ("deliberate", "subtract") and event["causes"]:
                        decision = log.latest("rd/decision", cause=event["causes"][0])
                        if decision:
                            result["after"] = log.data("rd/outcome", cause=decision["id"])
                    comparisons[key] = result
                    log.append("procedure/probe", dict(result, situation=key, iteration=iteration,
                               name=name, proposed_text=text), sid, [pid, event["id"]])
                verdict = self.judge.ask("compose", comparisons, COMPOSE, lambda a: validate_verdict(a, comparisons),
                                         sid, [pid], procs={}, probe=True)
                if verdict["verdict"] != "revise" or iteration == 2:
                    return decide(verdict["verdict"], reasons=verdict["reasons"], iteration=iteration)
                text = verdict["text"]
                if text == current["text"]:
                    return decide("unchanged")
        except ValueError as exc:
            return decide("invalid", problem=str(exc))
