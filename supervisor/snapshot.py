"""One point-in-time picture of the running stack, and how to take it.

A Snapshot is plain data so it can be collected live, saved to JSON, replayed
in tests, and handed to a model. Collection shells out to the ros2 CLI (inside
a container when asked) because the ground-station laptop usually has no ROS
install of its own.
"""
from __future__ import annotations

import dataclasses
import datetime as _dt
import json
import re
import shutil
import socket
import subprocess
from dataclasses import dataclass, field
from typing import Optional

# Topic names verified against the 2026-07-12 wet-test bag. Roles drive the
# triage rules; add a topic here and the rules pick it up.
SENSOR_TOPICS = {
    "/barracuda/vectornav/imu": "imu",
    "/barracuda/dvl/odometry": "dvl",
    "/barracuda/ping1d/range": "depth",
}
ESTIMATOR_TOPICS = (
    "/barracuda/local_odometry",
    "/barracuda/estimated_odometry",
    "/barracuda/estimated_pose",
)
HEALTH_TOPICS = (
    "/barracuda/estimator_health",
    "/barracuda/local_odometry_health",
)
CONTROL_TOPICS = ("/barracuda/target_pose", "/barracuda/wrench")
ALL_TOPICS = tuple(SENSOR_TOPICS) + ESTIMATOR_TOPICS + HEALTH_TOPICS + CONTROL_TOPICS


@dataclass
class TopicState:
    present: bool            # listed by `ros2 topic list`
    hz: Optional[float]      # measured rate; None = present but no messages in the window


@dataclass
class Snapshot:
    time: str
    host: str
    graph_visible: bool                         # False = `ros2 topic list` failed or returned nothing
    topics: dict[str, TopicState] = field(default_factory=dict)
    health: dict[str, Optional[bool]] = field(default_factory=dict)  # None = not received
    logs: list[str] = field(default_factory=list)
    disk_pct: Optional[float] = None
    note: str = ""

    def to_json(self) -> str:
        return json.dumps(dataclasses.asdict(self), indent=2, sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> "Snapshot":
        raw = json.loads(text)
        raw["topics"] = {k: TopicState(**v) for k, v in raw.get("topics", {}).items()}
        return cls(**raw)

    def live(self, topic: str) -> bool:
        state = self.topics.get(topic)
        return bool(state and state.present and state.hz)


class Runner:
    """Run shell commands locally or inside a docker container, sourcing ROS first."""

    def __init__(self, container: Optional[str] = None, timeout_s: float = 15.0) -> None:
        self.container = container
        self.timeout_s = timeout_s
        self.last_error = ""   # why the last probe produced nothing, if it failed

    def run(self, cmd: str) -> str:
        wrapped = (
            "source /opt/ros/humble/setup.bash 2>/dev/null; "
            "[ -f /root/barracuda_ws/install/setup.bash ] && source /root/barracuda_ws/install/setup.bash; "
            + cmd
        )
        argv = (["docker", "exec", self.container, "bash", "-lc", wrapped]
                if self.container else ["bash", "-lc", wrapped])
        self.last_error = ""
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=self.timeout_s)
        except subprocess.TimeoutExpired:
            self.last_error = f"timed out after {self.timeout_s:.0f}s: {cmd}"
            return ""
        except FileNotFoundError as exc:
            self.last_error = f"{exc.filename} not found"
            return ""
        if done.returncode != 0 and not done.stdout:
            tail = done.stderr.strip().splitlines()
            self.last_error = tail[-1] if tail else f"exit {done.returncode}: {cmd}"
        return done.stdout


_RATE = re.compile(r"average rate:\s*([0-9.]+)")


def collect(runner: Runner, hz_window_s: int = 3, log_lines: int = 40,
            log_container: Optional[str] = None) -> Snapshot:
    """Take a snapshot. Every probe is read-only."""
    listed = set(runner.run("ros2 topic list 2>/dev/null").split())
    # A probe that could not run is not an empty graph: say which.
    note = f"probe failed: {runner.last_error}" if (not listed and runner.last_error) else ""
    topics: dict[str, TopicState] = {}
    for name in ALL_TOPICS:
        if name not in listed:
            topics[name] = TopicState(present=False, hz=None)
            continue
        out = runner.run(f"timeout {hz_window_s} ros2 topic hz --window 20 {name} 2>/dev/null")
        rates = _RATE.findall(out)
        topics[name] = TopicState(present=True, hz=float(rates[-1]) if rates else None)

    health: dict[str, Optional[bool]] = {}
    for name in HEALTH_TOPICS:
        if name not in listed:
            health[name] = None
            continue
        out = runner.run(f"timeout 3 ros2 topic echo --once {name} 2>/dev/null")
        m = re.search(r"data:\s*(true|false)", out, re.I)
        health[name] = (m.group(1).lower() == "true") if m else None

    logs: list[str] = []
    if log_container or runner.container:
        name = log_container or runner.container
        try:
            done = subprocess.run(["docker", "logs", "--tail", str(log_lines), name],
                                  capture_output=True, text=True, timeout=10)
            logs = (done.stdout + done.stderr).splitlines()[-log_lines:]
        except (subprocess.TimeoutExpired, FileNotFoundError):
            logs = []

    usage = shutil.disk_usage("/")
    return Snapshot(
        time=_dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        host=socket.gethostname(),
        graph_visible=bool(listed),
        topics=topics,
        health=health,
        logs=logs,
        disk_pct=round(100.0 * usage.used / usage.total, 1),
        note=note,
    )
