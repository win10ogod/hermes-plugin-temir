"""Optional preparation and re-deliberation with evidence-backed subtraction."""
from __future__ import annotations

from copy import deepcopy
import json
from threading import RLock

from .judgments import active_matters, field, procedures, require, strings, versions
from .ledger import clean, encode, inline, similarity, terms
from .outcome_jitrl import History, adjust, nearby, neighbors, params

CONTRACT = """For a new deliberation, give situation and drive as nonempty text.
activated is an array of current matter or goal IDs. people is an array of {who, relevant:[facts]}.
candidates contains 2–4 distinct {action, prediction, confidence, excluded, reason}.
Use integer confidence percentages totaling 100. excluded is boolean. Give a first-person
reason for each subtraction and an empty string otherwise. Retain at least one option.
A compiled option includes skill and skill_input (object). Use experiences: [] if none were shown.
For each shown E ID give exactly one {id, sameSituation:boolean, sameAction:[1-based candidate
numbers], sameExcluded:[1-based numbers matching past exclusions]}. Arrays may be empty.
sameExcluded is mandatory for any experience with past exclusions.
When asked for partial answers, supply just the requested field."""
REVIEW = """Supply judgments. For every listed candidate give one {candidate:1-based number,
decision:'keep' or 'lift', why:nonempty explanation, refs:['X1',...]}. Cite at least one
X ID listed for that candidate. keep maintains subtraction. lift restores the option."""
DONE = ("Preparation is complete. You decide how to proceed. If acting or checking, call the "
        "tools now, verify the result, then reply. A verbal promise alone does not execute it. "
        "若決定動手操作或查證，現在直接呼叫工具完成並確認結果，再回應對方。")

READ_ONLY = {
    "deliberate", "recall", "browse", "get_goal", "read_file", "file_read", "list_files",
    "list_directory", "search_files", "grep", "glob", "read", "ls", "emacs_observe",
    "emacs_symbol", "web_search", "web_extract", "browser_snapshot", "browser_vision",
    "browser_screenshot", "vision_analyze", "screenshot", "screen_capture", "look",
    "screen_inspect", "inspect_screen", "desktop_inspect", "inspect_desktop",
    "computer_use_status", "get_cursor_position", "get_screen_size", "get_displays",
    "skills_list", "skill_view", "tool_search", "tool_describe", "session_search", "skill_bank",
    "read_terminal", "read_window_below", "screen_observe", "desktop_observe", "desktop_screenshot",
}
INSPECTIONS = {"screenshot", "observe", "look", "inspect", "snapshot", "cursor_position",
               "get_cursor_position", "get_screen_size", "get_displays", "read_screen",
               "list_windows", "list_apps", "status", "capture", "zoom",
               "desktop", "windows", "apps", "state"}


def looking(name, args=None):
    args = args if isinstance(args, dict) else {}
    if name in READ_ONLY:
        return True
    action = args.get("action", args.get("op", args.get("operation")))
    if name in {"computer", "computer_use", "desktop", "screen", "kiseki_desktop"}:
        return (isinstance(action, str) and action.lower() in INSPECTIONS
                and not any(k in args for k in ("actions", "steps", "commands", "script")))
    if name in {"file", "filesystem", "emacs_org"}:
        return action in ("read", "list", "stat", "search", "get_entry", "agenda_summary")
    return name == "temir_worker" and action == "status"


def _container(value):
    """Decode structured fields only. Never reinterpret free-form predictions or actions."""
    if isinstance(value, str) and value.lstrip().startswith(("[", "{")):
        try:
            return json.loads(value)
        except (ValueError, RecursionError):
            pass  # The field validator will report the bad shape.
    return value


def _array(value, *, records=False, scalar=False):
    value = _container(value)
    if isinstance(value, list) and len(value) == 1:
        # Hermes may have wrapped an encoded array as a single string item.
        decoded = _container(value[0])
        if isinstance(decoded, list):
            value = decoded
    if records and isinstance(value, dict):
        value = [value]
    if scalar and isinstance(value, str) and not value.lstrip().startswith(("[", "{")):
        value = [value]
    if records and isinstance(value, list):
        return [_container(item) for item in value]
    return value


def _person(item):
    if isinstance(item, str) and not item.lstrip().startswith(("[", "{")):
        return dict(who=item, relevant=[])
    if isinstance(item, dict):
        return dict(who=item.get("who", item.get("name")),
                    relevant=_array(item.get("relevant", item.get("facts", [])), scalar=True))
    return item


def normalize(args, *, review=False):
    """Return a fresh, canonical answer for both live decisions and procedure probes."""
    args = _container(deepcopy(args))
    if not isinstance(args, dict):
        return {}
    if review:
        rows = _array(args.get("judgments"), records=True)
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                number = row.get("candidate")
                if isinstance(number, str) and number.strip() in ("1", "2", "3", "4"):
                    row["candidate"] = int(number)
                row["refs"] = _array(row.get("refs"), scalar=True)
        return {"judgments": rows}
    a = args
    if "activated" in a:
        a["activated"] = _array(a["activated"])
    if "people" in a:
        people = _array(a["people"], records=True, scalar=True)
        a["people"] = [_person(p) for p in people] if isinstance(people, list) else people
    for key, fields in (("candidates", ("skill_input",)), ("experiences", ("sameAction", "sameExcluded"))):
        if key not in a:
            continue
        rows = a[key] = _array(a[key], records=True)
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict):
                    for k in fields:
                        if k in row:
                            row[k] = _container(row[k]) if k == "skill_input" else _array(row[k])
    return a


def validate_base(a, inputs):
    field(a, "situation")
    field(a, "drive")
    for person in field(a, "people", list):
        field(person, "who")
        strings(person, "relevant")
    require(set(strings(a, "activated")) <= set(inputs["active"]), "Unknown activated ID")
    choices = field(a, "candidates", list)
    require(2 <= len(choices) <= 4, "Give 2 to 4 candidates")
    actions = set()
    for c in choices:
        actions.add(field(c, "action").casefold().strip())
        field(c, "prediction")
        require(0 <= field(c, "confidence", int) <= 100, "Invalid confidence")
        excluded = field(c, "excluded", bool)
        reason = field(c, "reason", blank=True)
        require(bool(reason.strip()) == excluded, "Give a reason exactly when excluded")
        if c.get("skill") is not None or c.get("skill_input") is not None:
            require(field(c, "skill") in inputs["skills"], "Choose an adopted skill")
            field(c, "skill_input", dict)
    require(len(actions) == len(choices), "Candidate actions must differ")
    require(sum(c["confidence"] for c in choices) == 100, "Confidence must total 100")


def validate_experiences(a, inputs):
    if not inputs["shown"]:
        require(a.get("experiences") in (None, "", []),
                "No past experiences were shown; pass experiences: []")
        a["experiences"] = []
        return
    by_event_id = {
        e["id"]: k for k, e in inputs["shown"].items()
        if isinstance(e, dict) and isinstance(e.get("id"), str) and e["id"]
    }
    expected = ", ".join(inputs["shown"].keys()) or "none"
    seen = set()
    for exp in field(a, "experiences", list):
        raw_label = field(exp, "id")
        label = by_event_id.get(raw_label, raw_label)
        require(label in inputs["shown"] and label not in seen,
                f"Unknown or repeated E ID (use: {expected})")
        exp["id"] = label
        seen.add(label)
        field(exp, "sameSituation", bool)
        for key in ("sameAction", "sameExcluded"):
            if key == "sameExcluded" and not inputs["shown"][label]["excluded"] and key not in exp:
                continue
            indices = field(exp, key, list)
            require(all(type(i) is int and 1 <= i <= len(a["candidates"]) for i in indices)
                    and len(set(indices)) == len(indices), f"Invalid {key} candidate numbers")
            if key == "sameExcluded" and not inputs["shown"][label]["excluded"]:
                require(not indices, "No such previous exclusion")
    require(seen == inputs["shown"].keys(), f"Judge every E ID exactly once ({expected})")


def validate_full(a, inputs):
    validate_base(a, inputs)
    validate_experiences(a, inputs)
    require(not all(c["excluded"] for c in a["candidates"]), "All excluded. Reconsider the full set")


def validate_review(a, inputs):
    seen = set()
    for j in field(a, "judgments", list):
        number = str(field(j, "candidate", int))
        require(number in inputs["required"] and number not in seen, "Unknown or duplicate candidate")
        seen.add(number)
        require(field(j, "decision") in ("keep", "lift"), "Choose keep or lift")
        field(j, "why")
        refs = strings(j, "refs")
        require(refs and set(refs) <= set(inputs["required"][number]), "Cite this candidate's X evidence")
    require(seen == inputs["required"].keys(), "One judgment per listed candidate is required")


def _active_map(log):
    with log.transaction():
        active = active_matters(log)
        for kind in ("goal/change", "goal/work"):
            for gid, e in log.current(kind, "goal_id").items():
                if e["data"]["status"] in ("active", "paused"):
                    active[gid] = e["data"]
        return active


class Deliberation:
    def __init__(self, log, trigger, emit, stimulus="speech", recalled=None, *, guard=False):
        self.log, self.trigger, self.emit = log, trigger, emit
        self.session, self.stimulus = trigger["session"], stimulus
        self.lock = RLock()
        self.guarded = guard
        self.started = False
        self.phase, self.decision, self.partial = "deliberate", None, None
        self.review = {}
        cue = trigger["data"]["text"]
        if recalled is None:
            recalled = log.recall(cue, self.session, before=trigger["seq"]) if cue else []
            recalled = [e for e in recalled if e["id"] != trigger["id"]]
        with log.transaction():
            self.through = log.latest()["seq"]
            self.memory = History(log).at(self.through)
            self.params = params(log)
            procs = procedures(log)
            self.procs = {k: procs[k] for k in ("deliberate", "subtract")}
            hits = {e["id"] for e in recalled}
            ranked = neighbors(cue, self.memory, hits)
            shown = {f"E{i}": e for i, (_, _, e) in enumerate(ranked[:5], 1)}
            self.inputs = dict(cue=cue, stimulus=stimulus, shown=shown, active=_active_map(log),
                               recalled=[inline(e) for e in recalled], skills=skill_menu(log),
                               self_model=log.data("self/model"), narrative=log.data("self/narrative"))

    def notice(self):
        if self.phase == "done":
            return "Temir preparation complete. Carry out and verify the chosen action."
        if self.phase == "review":
            return ("Temir preparation (internal). Call deliberate again to review the exclusions.\n"
                    + REVIEW + "\n" + self.procs["subtract"]["text"] + "\n" + encode(self.review))
        if self.guarded:
            guidance = "Looking is allowed before deliberate. Complete deliberate before acting or answering."
        else:
            guidance = ("For PC-theory preparation, call deliberate before acting. "
                        "Take a quick look or read first if useful.")
        return ("Temir preparation (internal). " + guidance + "\n" + CONTRACT + "\n" +
                "\n".join(p["text"] for p in self.procs.values()) + "\n" +
                encode({k: self.inputs[k] for k in ("shown", "active", "skills")}))

    def guard(self, name, args):
        if self.guarded and self.phase != "done" and not looking(name, args):
            return {"action": "block", "message": f"No execution. Complete deliberate ({self.phase}) first."}

    def _repeats_plan(self, answer):
        """Concurrent deliveries of the same effective plan share one decision."""
        choices = []
        for candidate in self.plan["candidates"]:
            choice = {k: v for k, v in candidate.items() if k not in ("same_as", "judgment")}
            if not choice["excluded"]:
                choice["reason"] = ""  # A lifted exclusion no longer needs a reason.
            choices.append(choice)
        effective = dict(self.plan, candidates=choices)
        # Only serialize a possible retry. JSON distinguishes booleans from integers.
        return answer == effective and json.dumps(answer, sort_keys=True) == json.dumps(effective, sort_keys=True)

    def answer(self, args):
        with self.lock:
            if self.phase == "done" and not isinstance(args, dict):
                return self.done()
            a = clean(normalize(args, review=self.phase == "review"))
            if self.phase == "done":
                if "candidates" not in a or self._repeats_plan(a):
                    return self.done()
                self.phase, self.decision = "deliberate", None
                self.partial = self.review = None
            self.started = True
            if self.phase == "review":
                try:
                    validate_review(a, self.review)
                except ValueError as exc:
                    return dict(phase="review", retry=str(exc), contract=REVIEW, **self.review)
                self.record("subtract", self.review, REVIEW, a)
                for j in a["judgments"]:
                    c = self.plan["candidates"][j["candidate"]-1]
                    c["judgment"] = j
                    c["excluded"] = j["decision"] == "keep"
                return self.finish()
            if self.phase == "experiences" and "candidates" not in a:
                a = dict(self.partial, experiences=a.get("experiences"))
            # Matters and goals can change mid-turn. Keep the shown E labels and replay cutoff fixed.
            self.inputs["active"] = _active_map(self.log)
            try:
                validate_base(a, self.inputs)
            except ValueError as exc:
                return dict(phase=self.phase, retry=str(exc), contract=CONTRACT)
            try:
                validate_experiences(a, self.inputs)
            except ValueError as exc:
                self.phase, self.partial = "experiences", a
                return dict(phase=self.phase, retry=str(exc), shown=self.inputs["shown"],
                            message="Call deliberate again with experiences only.")
            if all(c["excluded"] for c in a["candidates"]):
                self.phase = "excluded"
                return dict(phase=self.phase, retry="All excluded. Reconsider all six fields. Retain at least one.")
            self.plan = {k: a[k] for k in ("situation", "drive", "activated", "people", "candidates", "experiences")}
            self.record("deliberate", self.inputs, CONTRACT, self.plan)
            self.prepare()
            if self.review["required"]:
                self.phase = "review"
                return dict(phase=self.phase, contract=REVIEW, **self.review)
            return self.finish()

    def record(self, purpose, inputs, contract, answer):
        self.log.append("memory/aux", dict(purpose=purpose, input=inputs, contract=contract,
                        output=answer, procedures=versions(self.procs), probe=False, problem=""),
                        self.session, [self.trigger["id"]])

    def prepare(self):
        plan, shown = self.plan, self.inputs["shown"]
        judgment = {shown[j["id"]]["id"]: j for j in plan["experiences"]}
        self.judged = [k for k, j in judgment.items() if j["sameSituation"]]
        self.shown = list(judgment)
        self.near = nearby(neighbors(plan["situation"], self.memory, self.judged), self.params)
        related = {e["id"]: e for e in [*shown.values(), *self.near]}
        required, refs, labels = {}, {}, {}
        for i, c in enumerate(plan["candidates"], 1):
            c["same_as"] = [k for k, j in judgment.items() if i in j["sameAction"]]
            if not c["excluded"]:
                continue
            evidence = []
            for eid, e in related.items():
                if eid in judgment:
                    match = eid in c["same_as"] or i in judgment[eid].get("sameExcluded", [])
                else:
                    match = any(similarity(terms(c["action"]), terms(action)) >= self.params["action_threshold"]
                                for action in [e["action"], *e["excluded"]])
                if match:
                    evidence.append(e)
            # Even at birth, review against the current stimulus without inventing experience.
            for e in evidence[:4] or [inline(self.trigger)]:
                x = labels.setdefault(e["id"], "X" + str(len(labels)+1))
                refs[x] = e
                required.setdefault(str(i), []).append(x)
        self.review = dict(required=required, evidence=refs, situation=plan["situation"],
                           candidates=deepcopy(plan["candidates"]))

    def finish(self):
        scored, chosen = adjust(self.plan["candidates"], self.near, self.shown, self.params)
        selected = scored[chosen]
        data = dict(self.plan, candidates=scored, chosen=chosen, through=self.through, shown=self.shown,
                    judged=self.judged, params=self.params, procedures=versions(self.procs),
                    evidence=self.review["evidence"], trigger=self.trigger["id"], stimulus=self.stimulus,
                    chosen_action=selected["action"], chosen_skill=selected.get("skill"),
                    skill_version=self.inputs["skills"].get(selected.get("skill"), {}).get("version"),
                    chosen_skill_input=selected.get("skill_input", {}))
        causes = [self.trigger["id"], *self.shown, *(e["id"] for e in self.near)]
        self.decision = self.log.append("rd/decision", data, self.session, causes)
        self.phase = "done"
        data = self.decision["data"]
        self.emit("deliberation_completed", dict(decision_id=self.decision["id"], session_id=self.session,
                  stimulus=self.trigger["data"]["text"], chosen_action=data["chosen_action"], chosen_skill=data["chosen_skill"],
                  chosen_skill_input=data["chosen_skill_input"], excluded_count=sum(c["excluded"] for c in scored)))
        return self.done()

    def done(self):
        d = self.decision["data"]
        return dict(phase="done", decision_id=self.decision["id"], chosen=d["candidates"][d["chosen"]],
                    adjustments=[c["adjustment"] for c in d["candidates"]], message=DONE)


def skill_menu(log):
    return {k: {field: e["data"].get(field) for field in ("version", "description", "when_to_use", "input_schema")}
            for k, e in log.current("skill/adopted", "skill_name").items()}
