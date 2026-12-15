"""Hermes tool schemas. Conditional requirements are enforced again by each state machine."""
from .deliberate import CONTRACT, REVIEW
from .self_evolution import CHANGE, SEEDS

S = {"type": "string"}
B = {"type": "boolean"}
I = {"type": "integer"}
O = {"type": "object"}


def array(item):
    return {"type": "array", "items": item}


def obj(properties, required=None):
    return {"type": "object", "properties": properties,
            "required": list(properties) if required is None else required}


def enum(*values):
    return {"type": "string", "enum": list(values)}


STRINGS = array(S)
criterion = obj(dict(holds=B, why=S, evidence=STRINGS))
revision = dict(text=S, reason=S, evidence=STRINGS, stability=criterion, adaptability=criterion)
candidate = obj(dict(action=S, prediction=S, confidence=I, excluded=B, reason=S, skill=S, skill_input=O),
                ["action", "prediction", "confidence", "excluded", "reason"])
experience = obj(dict(id=S, sameSituation=B, sameAction=array(I), sameExcluded=array(I)),
                 ["id", "sameSituation", "sameAction"])
judgment = obj(dict(candidate=I, decision=enum("keep", "lift"), why=S, refs=STRINGS))
TOOLS = {
    "deliberate": (CONTRACT + "\nFor review only. " + REVIEW,
                   obj(dict(situation=S, drive=S, activated=STRINGS, people=array(obj(dict(who=S, relevant=STRINGS))),
                            candidates=array(candidate), experiences=array(experience), judgments=array(judgment)), [])),
    "recall": ("Retrieve linked historical evidence. Expand a spilled ID with browse.",
               obj(dict(query=S, limit=I, hops=I), ["query"])),
    "browse": ("Read ledger entries by ID, kind, session, cause or before sequence. kind=matter lists open matters.",
               obj(dict(id=S, kind=S, session=S, cause=S, limit=I, before=I), [])),
    "self_revise": ("Write the next self-model with " + CHANGE, obj(revision)),
    "narrate": ("Write the next life narrative with " + CHANGE, obj(revision)),
    "opinion": ("Form or revise an opinion with " + CHANGE, obj(dict(revision, topic=S))),
    "goal": ("Change a personal goal with " + CHANGE, obj(dict(revision, goal_id=S,
             status=enum("active", "paused", "achieved", "abandoned")), [*revision, "status"])),
    "appraise": ("Record a feeling and judge whether to reconsider now.",
                 obj(dict(text=S, reason=S, evidence=STRINGS, reconsider=B))),
    "release": ("Release open matters by ID.", obj(dict(ids=STRINGS, reason=S))),
    "integrate": ("Review recent experience, continuity and adaptation. May propose one procedure.",
                  obj(dict(deep=B), [])),
    "procedure_propose": ("Propose a complete replacement. Replay and contrast are mandatory.",
                          obj(dict(revision, name=enum(*SEEDS)))),
    "create_goal": ("Open a persistent work goal.", obj(dict(text=S))),
    "get_goal": ("Read a work goal.", obj(dict(goal_id=S))),
    "update_goal": ("Report progress or complete a work goal.",
                    obj(dict(goal_id=S, progress=S, status=enum("active", "paused", "completed", "failed", "cancelled")))),
    "temir_worker": ("Start a background Hermes worker with goal. Use worker_id for status, stop (reason), "
                     "steer (text), subscribe or unsubscribe (thread). Reports return to the resident.",
                     obj(dict(action=enum("start", "status", "stop", "steer", "subscribe", "unsubscribe"),
                              worker_id=S, goal=S, text=S, reason=S, thread=S), ["action"])),
}
