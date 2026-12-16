"""Unit-test doubles only. Every life lives in a fresh directory inside the checkout."""
import importlib.util
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("temir", ROOT / "__init__.py")
temir = importlib.util.module_from_spec(spec)
sys.modules["temir"] = temir
spec.loader.exec_module(temir)


def plan(action="open Safari", exclude=False):
    return dict(situation="browser request", drive="verify the result", activated=[], people=[],
                candidates=[dict(action=action, prediction="window visible", confidence=80, excluded=False, reason=""),
                            dict(action="ask for details", prediction="more facts", confidence=20,
                                 excluded=exclude, reason="I have enough facts" if exclude else "")],
                experiences=[])


def outcome(**changes):
    return dict(dict(didAction="open Safari", declined=False, actual="visible", matched="yes", error="",
                     reward=1, reason="verified", lesson="check the window", feeling="", reconsider=False,
                     released=[], left=[]), **changes)


def change(eid, **extra):
    criterion = dict(holds=True, why="observed", evidence=[eid])
    return dict(text="I look for confirmation", reason="experience", evidence=[eid],
                stability=criterion.copy(), adaptability=criterion.copy(), **extra)


class Context:
    def __init__(self):
        self.tools, self.hooks, self.subscriptions, self.idle, self.middleware = {}, {}, {}, {}, {}
        self.answers, self.calls, self.events, self.messages = [], [], [], []
        self.settings = {}
        self.llm = self

    def get_config(self, key, default=None):
        return self.settings.get(key, default)

    def complete(self, messages, **options):
        self.calls.append((messages, options))
        if options["purpose"] == "temir.facts":
            return SimpleNamespace(text='{"facts":[]}')
        if not self.answers:
            raise RuntimeError("No more scripted replies")
        reply = self.answers.pop(0)
        return SimpleNamespace(text='<think>{"not":"visible"}</think>' + json.dumps(reply), model="test-double")

    def session_surface(self):
        return "telegram"

    def inject_message(self, msg, **kwargs):
        self.messages.append((msg, kwargs))
        return True

    def register_tool(self, name, handler, toolset, schema, **kwargs):
        assert toolset == "temir" and schema["name"] == name
        self.tools[name] = handler

    def register_hook(self, name, fn, **kwargs):
        self.hooks[name] = fn

    def register_idle_task(self, name, fn, **kwargs):
        self.idle[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.slash = fn

    def register_cli_command(self, name, desc, setup, handler):
        self.cli = setup, handler

    def register_middleware(self, name, fn):
        self.middleware[name] = fn

    def register_skill(self, name, path, **kwargs):
        assert path.is_file()

    def register_system_prompt_section(self, name, text):
        self.system = text

    def emit(self, event, payload):
        self.events.append((event, payload))

    def subscribe(self, name, fn):
        self.subscriptions[name] = fn

    def has_plugin(self, name):
        return name == "skillcompiler"


class Life(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix=".test-life", dir=ROOT)))
        self.enterContext(patch.dict(os.environ, TEMIR_HOME=str(self.home), TEMIR_PERSONA_FILE=""))
        self.ctx = Context()
        self.p = temir.Individual(self.ctx, self.home, executor=lambda fn: fn())
        self.log = self.p.log

    def begin(self, cue="請打開 Safari", sid="s", tid="a", **kw):
        self.p.begin(sid, tid, cue, **kw)
        return self.p.turn(sid)

    def choose(self, a=None, sid="s"):
        return self.p.tool("deliberate", a or plan(), sid)
