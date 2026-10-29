"""Recovery manager: a short whitelist, dry-run by default, nothing near a thruster.

An action is a fixed command template. Unknown names are refused, templates
cannot be edited at run time, and `execute=True` still needs a typed yes from
the operator. Actuator topics, the thruster enable service and the kill-switch
path are deliberately not here and must never be added.
"""
from __future__ import annotations

import shlex
import subprocess
from dataclasses import dataclass


@dataclass(frozen=True)
class Action:
    name: str
    description: str
    command: tuple[str, ...]     # argv template; {container} / {pid} filled from kwargs
    risk: str                    # low | medium | high


ACTIONS: dict[str, Action] = {
    "resume_paused_process": Action(
        "resume_paused_process",
        "SIGCONT a process that shows STAT T in ps (the DVL-dropout demo, a hung driver)",
        ("kill", "-CONT", "{pid}"), "low"),
    "dvl_network_up": Action(
        "dvl_network_up",
        "re-run the DVL interface setup (static 192.168.8.170/24 on eno1, never default route)",
        ("docker", "exec", "{container}", "bash", "-lc", "/root/barracuda_ws/setup-dvl-network.sh"), "medium"),
    "restart_stack_container": Action(
        "restart_stack_container",
        "docker restart the stack container; ~1 min of no control, rebuild may run at boot",
        ("docker", "restart", "{container}"), "high"),
}


def render(name: str, **kwargs: str) -> list[str]:
    if name not in ACTIONS:
        raise KeyError(f"'{name}' is not a whitelisted action; choose from {sorted(ACTIONS)}")
    out = []
    for part in ACTIONS[name].command:
        try:
            out.append(part.format(**kwargs))
        except KeyError as exc:
            raise ValueError(f"action '{name}' needs {exc}") from None
    return out


def run(name: str, execute: bool = False, confirm=input, **kwargs: str) -> str:
    """Return the command line. Runs it only with execute=True and a typed 'yes'."""
    argv = render(name, **kwargs)
    line = shlex.join(argv)
    if not execute:
        return f"dry-run ({ACTIONS[name].risk} risk): {line}"
    answer = confirm(f"run `{line}` ({ACTIONS[name].risk} risk)? type yes: ")
    if answer.strip().lower() != "yes":
        return "aborted"
    done = subprocess.run(argv, capture_output=True, text=True, timeout=120)
    return f"exit {done.returncode}\n{done.stdout}{done.stderr}".rstrip()
