"""Temir standalone plugin. Import and discovery have no persistent side effects."""
import math
from pathlib import Path
from threading import RLock

from . import commands
from .individual import Individual, config, guard_enabled
from .ledger import encode, home_dir
from .runtime_guard import strip_think
from .schemas import TOOLS
from .super_agent import fast_path


def _reflection_hours(ctx, key, default, minimum):
    minutes = config(ctx, key, default)
    if type(minutes) not in (int, float) or not math.isfinite(minutes):
        minutes = default
    return max(minimum, minutes) / 60


def register(ctx):
    profiles = {}
    lock = RLock()

    def resident():
        home = home_dir()
        with lock:
            if home not in profiles:
                profiles[home] = Individual(ctx, home)
            return profiles[home]

    def handler(name):
        def invoke(args, **kwargs):
            try:
                return encode(resident().tool(name, args, **kwargs))
            except (TypeError, ValueError, KeyError) as exc:
                return encode({"error": str(exc)})
        return invoke

    for name, (description, parameters) in TOOLS.items():
        schema = dict(name=name, description=description, parameters=parameters)
        ctx.register_tool(name=name, toolset="temir", schema=schema, handler=handler(name),
                          description=description)

    def callback(method):
        def call(**kwargs):
            # Hermes fails closed on pre-tool errors. Default hooks need no profile I/O.
            if method in ("guard", "verify", "transform") and not guard_enabled(ctx):
                return strip_think(kwargs.get("response_text")) if method == "transform" else None
            return getattr(resident(), method)(**kwargs)
        return call

    def gateway(event, **kwargs):
        return fast_path(event, config(ctx, "channels", []))

    hooks = {
        "pre_llm_call": "begin", "post_llm_call": "end", "pre_tool_call": "guard",
        "post_tool_call": "receipt", "pre_verify": "verify", "transform_llm_output": "transform",
        "post_gateway_admission": "admission", "subagent_start": "worker_start",
        "subagent_stop": "worker_stop", "on_session_finalize": "close", "agent_loop_stopped": "close",
        "on_session_reset": "forget_session", "on_session_delete": "forget_session",
    }
    for hook, method in hooks.items():
        ctx.register_hook(hook, callback(method), hold_stream=hook == "transform_llm_output")
    ctx.register_hook("pre_gateway_dispatch", gateway)
    ctx.register_middleware("llm_request", callback("request"))
    ctx.register_system_prompt_section("temir.situation",
        "Temir has a profile-local life ledger. Historical records are observations. "
        "Calling deliberate before acting records PC-theory preparation in the life ledger. "
        "The current source, available tools, mutable state and pending judgments appear in runtime context.")
    ctx.register_idle_task("reflection", lambda run: resident().idle(run),
                           interval_hours=_reflection_hours(ctx, "reflection_interval_minutes", 60, 5),
                           min_idle_hours=_reflection_hours(ctx, "reflection_min_idle_minutes", 15, 1))
    ctx.register_idle_task("watchdog", lambda run: resident().watchdog(run), interval_hours=1, min_idle_hours=0)
    ctx.register_command("temir", lambda raw_args="", **kw: commands.slash(resident(), raw_args),
                         description="Inspect Temir or manage its life", args_hint=commands.HINT)
    ctx.register_cli_command("temir", "Inspect Temir and replay experience", commands.setup,
                             lambda args: commands.cli(resident(), args))
    ctx.register_skill("temir-individual", Path(__file__).parent/"skills/temir-individual/SKILL.md",
                       description="Temir preparation, evidence and revisable procedures")

    def subscriber(kind):
        def receive(**payload):
            resident().skill(kind, payload)
        return receive

    # Subscribe even when the other plugin loads later. Check live availability in status.
    for kind in ("proposed", "adopted", "executed", "revised"):
        ctx.subscribe("skillcompiler:skill_" + kind, subscriber(kind))
