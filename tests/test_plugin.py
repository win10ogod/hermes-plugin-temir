from argparse import ArgumentParser
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from unittest.mock import patch

from support import Life, plan, outcome, temir, ROOT


class PluginTests(Life):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(temir.Individual, "submit", lambda person, fn: fn()))
        temir.register(self.ctx)

    def test_registration_cli_and_dynamic_profile(self):
        ctx = self.ctx
        self.assertIn("deliberate", ctx.tools)
        self.assertIn("watchdog", ctx.idle)
        self.assertIn("llm_request", ctx.middleware)
        self.assertIn("pre_verify", ctx.hooks)
        self.assertNotIn("on_session_end", ctx.hooks)
        for hook in ("on_session_finalize", "on_session_reset", "on_session_delete", "agent_loop_stopped"):
            self.assertIn(hook, ctx.hooks)
        self.assertNotIn("persona", ctx.system)
        self.assertNotIn("Memory"+"Provider", (ROOT/"__init__.py").read_text())
        self.assertIn("on", ctx.slash("proactive on"))
        with patch.dict(os.environ, TEMIR_HOME=str(self.home/"second")):
            self.assertFalse(json.loads(ctx.slash())["proactivity"])
        self.assertTrue(json.loads(ctx.slash())["proactivity"])
        parser = ArgumentParser()
        setup, handler = ctx.cli
        setup(parser)
        for sub in ("status", "replay", "doctor", "inspect"):
            with redirect_stdout(StringIO()) as out:
                handler(parser.parse_args([sub]))
            self.assertIsNotNone(json.loads(out.getvalue()))

    def test_skillcompiler_contract(self):
        ctx = self.ctx
        payload = dict(skill_name="check", version=1)
        for suffix in ("proposed", "adopted", "revised"):
            ctx.subscriptions["skillcompiler:skill_"+suffix](**payload, description="check this")
            self.assertTrue(self.log.latest("skill/"+suffix))
        ctx.hooks["pre_llm_call"](session_id="a", turn_id="1", user_message="check it", future_field=True)
        req = dict(messages=[dict(role="user", content="check it")])
        ctx.middleware["llm_request"](request=req, session_id="a")
        self.assertIn("check this", req["messages"][-2]["content"])
        a = plan()
        a["candidates"][0].update(skill="check", skill_input={"file":"demo"})
        raw = ctx.tools["deliberate"](a, session_id="a", task_id="task")
        self.assertEqual(json.loads(raw)["phase"], "done")
        name, body = ctx.events[-1]
        self.assertEqual(name, "deliberation_completed")
        self.assertEqual(set(body), {"decision_id","session_id","stimulus","chosen_action",
                                    "chosen_skill","chosen_skill_input","excluded_count"})
        self.assertEqual(body["chosen_skill"], "check")
        ctx.subscriptions["skillcompiler:skill_executed"](**payload, run_id="r1", status="needs_agent",
            program_steps=1, agent_steps=0, trace_id="a", summary="pending")
        self.assertIsNone(self.log.latest("rd/outcome"))
        ctx.answers.append(outcome())
        ctx.subscriptions["skillcompiler:skill_executed"](**payload, run_id="r1", status="complete",
            program_steps=1, agent_steps=0, trace_id="a", summary="checked")
        self.assertTrue(self.log.latest("skill/executed", cause=body["decision_id"]))
        self.assertEqual(ctx.events[-1][0], "outcome_evaluated")

    def test_manifest_and_public_imports(self):
        import ast
        import sys
        import tomllib
        manifest = (ROOT/"plugin.yaml").read_text()
        for item in ("name: temir", "kind: standalone", "provides_middleware: [llm_request]"):
            self.assertIn(item, manifest)
        project = tomllib.loads((ROOT/"pyproject.toml").read_text())["project"]
        self.assertEqual(project["requires-python"], ">=3.11,<3.15")
        self.assertFalse(project["dependencies"])
        spec = ROOT.parent.parent/"hermes-agent/hermes_cli/data/plugin_api.json"
        if spec.exists():
            allowed = {item for group in json.loads(spec.read_text())["groups"] for item in group["entries"]}
        else:
            allowed = {"agent.memory_provider", "agent.file_safety:get_read_block_error",
                       "plugins.plugin_storage", "hermes_yaml:safe_load", "gateway.session_context:get_session_env"}
        for file in ROOT.glob("*.py"):
            for node in ast.walk(ast.parse(file.read_text())):
                if isinstance(node, ast.Import):
                    self.assertTrue(all(n.name.partition(".")[0] in sys.stdlib_module_names for n in node.names))
                if isinstance(node, ast.ImportFrom) and not node.level:
                    if node.module.partition(".")[0] not in sys.stdlib_module_names:
                        for n in node.names:
                            self.assertTrue(node.module+":"+n.name in allowed or
                                            node.module in allowed and not n.name.startswith("_"))
