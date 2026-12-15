"""Read-only host observations and the rest budget from my-agent-life-rhythm.el."""
from __future__ import annotations

import math
from pathlib import Path
import re
import subprocess
import sys
import time

from .judgments import active_matters, field, require, strings
from .ledger import inline

THOUGHT = """Give thought:text, intention:text (empty if none), now:boolean,
action:text (empty if none), rest_minutes:nonnegative integer, released:[open IDs].
For an intention, give replaces:[open IDs] and forOther:boolean. No incoming human request."""
EXPERIENCES = ("user/message", "assistant/message", "rd/outcome", "self/integration", "procedure/version")


def validate_thought(a, inputs):
    field(a, "thought")
    intention = field(a, "intention", blank=True)
    field(a, "action", blank=not field(a, "now", bool))
    require(field(a, "rest_minutes", int) >= 0, "Invalid rest interval")
    ids = strings(a, "released")
    if intention:
        field(a, "forOther", bool)
        ids = ids + strings(a, "replaces")
    require(set(ids) <= inputs["matters"].keys(), "Unknown open matter")


def _probe(*args):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=3, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def mac_sample(run=_probe):
    readings = {}
    power = run("/usr/bin/pmset", "-g", "batt")
    if m := re.search(r"Now drawing from '(AC|Battery|UPS) Power'", power):
        readings["power"] = m[1].lower()
    if m := re.search(r"InternalBattery-[^\n%]+?\s(\d+)%\s*;\s*([^;\n]+)", power):
        if int(m[1]) <= 100 and "present: false" not in power:
            readings.update(battery=int(m[1]), charging=m[2].strip())
    info = run("/usr/sbin/sysctl", "kern.memorystatus_vm_pressure_level", "kern.sleeptime", "kern.waketime")
    if m := re.search(r"vm_pressure_level:\s*([124])\b", info):
        readings["memory_pressure"] = {"1": "normal", "2": "warning", "4": "critical"}[m[1]]
    else:
        if m := re.search(r"free percentage:\s*(\d+)%", run("/usr/bin/memory_pressure", "-Q")):
            readings["memory_free_percent"] = int(m[1])
    for key, value in re.findall(r"kern\.(sleep|wake)time:\s*\{\s*sec\s*=\s*(\d+)", info):
        if int(value):
            readings[key] = int(value)
    return readings


def linux_sample(root=Path("/sys/class/power_supply")):
    readings = {}
    for dev in root.glob("*"):
        try:
            kind = (dev/"type").read_text().strip()
            if kind == "Battery":
                capacity = int((dev/"capacity").read_text())
                if 0 <= capacity <= 100:
                    readings.update(battery=capacity, charging=(dev/"status").read_text().strip().lower())
            elif kind == "Mains":
                readings["power"] = {"1": "ac", "0": "battery"}[(dev/"online").read_text().strip()]
        except (OSError, ValueError, KeyError):
            continue
    return readings


def energy(event, now):
    data = event["data"]
    elapsed = max(0., now-event["ts"])
    credit = min(28800, max(0, data["credit"] + (elapsed/2 if data["state"] == "awake" else -elapsed)))
    local = time.localtime(now)
    phase = math.pi/12 * (local.tm_hour + local.tm_min/60 - 3)
    pressure = round(min(100, credit/288 * (1 + .15*math.cos(phase))))
    return dict(state=data["state"], credit=credit, sleep_pressure=pressure, until=data.get("until"))


class Rhythm:
    def __init__(self, judge, router):
        self.log, self.judge, self.router = judge.log, judge, router
        self.sampled = 0

    def observe(self, human=False, now=None):
        now = now if now is not None else time.time()
        log = self.log
        if now-self.sampled >= 60:
            self.sampled = now
            readings = mac_sample() if sys.platform == "darwin" else linux_sample()
            old = log.data("body/sensation")
            if readings and readings != old:
                log.append("body/sensation", readings)
        with log.transaction():
            state = log.latest("body/rhythm")
            if not state:
                state = log.append("body/rhythm", dict(state="awake", credit=0))
            current = energy(state, now)
            if current["state"] == "sleep" and (human or now >= current["until"]):
                state = log.append("body/rhythm", dict(state="awake", credit=current["credit"]), causes=[state["id"]])
            return energy(state, now)

    def idle(self, now=None):
        now = now if now is not None else time.time()
        info = self.observe(now=now)
        if info["state"] == "sleep" or self.router.busy:
            return "Resting or in conversation"
        log = self.log
        last = log.latest("self/thought")
        recent = [e for k in EXPERIENCES if (e := log.latest(k, after=last["seq"] if last else 0))]
        if not recent or not log.latest("user/message"):
            return "No new experience"
        initiatives = log.browse("router/initiative", limit=-1)
        inputs = dict(energy=info, sensations=log.data("body/sensation"), matters=active_matters(log),
                      recent=[inline(e) for e in recent], self_model=log.data("self/model"),
                      goals=[inline(e) for e in log.current("goal/change", "goal_id").values()],
                      proactivity=self.router.proactive,
                      last_initiative=initiatives[0]["ts"] if initiatives else None,
                      human_since=not initiatives or log.latest("user/message")["seq"] > initiatives[0]["seq"],
                      contacts_today=sum(e["ts"] >= now-86400 for e in initiatives))
        a = self.judge.ask("thought", inputs, THOUGHT, lambda a: validate_thought(a, inputs),
                           causes=[e["id"] for e in recent])
        with log.transaction():
            if self.router.busy or log.latest("user/message")["seq"] > max(e["seq"] for e in recent):
                return "Yielded to new speech"
            t = log.append("self/thought", a, causes=[e["id"] for e in recent])
            if a["intention"]:
                log.append("matter/open", dict(text=a["intention"], forOther=a["forOther"]), causes=[t["id"]])
            released = a["released"] + (a["replaces"] if a["intention"] else [])
            if released:
                log.append("matter/release", dict(reason=a["thought"]), causes=released)
            if not a["now"] and not a["action"] and a["rest_minutes"] > 0 and info["credit"] >= 60:
                if now-log.latest("body/rhythm")["ts"] >= 1800:
                    until = now + min(info["credit"], a["rest_minutes"]*60)
                    log.append("body/rhythm", dict(state="sleep", credit=info["credit"], until=until), causes=[t["id"]])
        if a["now"] and self.router.initiate("thought", t, a["action"]):
            return "Queued thought"
        return "Private reflection"
