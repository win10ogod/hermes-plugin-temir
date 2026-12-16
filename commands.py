"""Operator controls and offline inspection."""
from __future__ import annotations

import json
from .judgments import procedures
from .ledger import encode, persona_file
from .outcome_jitrl import params, replay
from .self_evolution import SEEDS

HINT = "status | self | opinions | goals | proactive on|off | persona <path> | reset"


def status(person):
    from .individual import guard_enabled
    log = person.log
    return dict(born=bool(log.latest("self/model")), proactivity=person.router.proactive,
                guard=guard_enabled(person.ctx),
                latest_seq=(log.latest() or {}).get("seq", 0),
                skillcompiler=person.ctx.has_plugin("skillcompiler"), replay=params(log))


def slash(person, raw_args=""):
    command, _, tail = ((raw_args or "").strip() or "status").partition(" ")
    tail = tail.strip()
    log = person.log
    if command == "status":
        return encode(status(person))
    if command == "persona" and tail:
        try:
            p = persona_file(tail.strip("\"'"))
        except (OSError, ValueError):
            return "Cannot load persona. Check the path and YAML or JSON mapping."
        if log.latest("self/model"):
            log.append("settings/next-persona", dict(persona=p))
            return "Persona saved for the next birth. /temir reset starts a new life."
        person.birth(p)
        return "Born with the supplied persona."
    if command == "reset":
        with person.lock, log.transaction():
            next_persona = log.data("settings/next-persona").get("persona")
            person.epoch += 1
            person.turns.clear()
            person.continuations.clear()
            person.router.tickets.clear()
            person.router.busy.clear()
            person.router.admissions.clear()
            person.router.routes.clear()
            person.router.handles.clear()
            person.born = False
            log.append("life/reset", {})
            person.birth(next_persona)
        return "New life started. Earlier records retained. Proactivity off."
    if command == "proactive" and tail in ("on", "off"):
        with person.router.lock:
            log.append("settings/proactivity", {"enabled": tail == "on"})
            if tail == "off":
                person.router.tickets.clear()
        return "Proactivity " + tail
    if command == "self":
        return encode({k: log.data("self/"+k) for k in ("model", "narrative")})
    if command == "opinions":
        return encode({k: e["data"]["text"] for k, e in log.current("opinion", "topic").items()})
    if command == "goals":
        return encode([e["data"] for k in ("goal/change", "goal/work")
                       for e in log.current(k, "goal_id").values()])
    return HINT


def setup(parser):
    sub = parser.add_subparsers(dest="temir_command")
    for name in ("status", "replay", "doctor"):
        sub.add_parser(name)
    view = sub.add_parser("inspect")
    view.add_argument("--kind")
    view.add_argument("--id")
    view.add_argument("--session")
    view.add_argument("--limit", type=int, default=10)


def cli(person, args):
    log = person.log
    match args.temir_command:
        case "replay":
            result = replay(log)
        case "inspect":
            result = log.browse(kind=args.kind, id=args.id, session=args.session, limit=max(1, min(args.limit, 100)))
        case "doctor":
            with log.transaction() as db:
                count = db.execute("SELECT count(*) FROM events").fetchone()[0]
                integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
                with log.log.open("rb") as f:
                    lines = sum(1 for i, line in enumerate(f, 1) if json.loads(line)["seq"] == i)
                result = dict(index=integrity, events=count, sequence_ok=count == lines,
                              missing_procedures=sorted(set(SEEDS)-procedures(log).keys()),
                              status=status(person))
        case _:
            result = status(person)
    print(json.dumps(result, indent=2, ensure_ascii=False))
