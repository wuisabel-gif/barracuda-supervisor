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
# Only sensors whose live payload is noisy can be judged frozen. The ping1d holds one
# reading for tens of seconds on the real 07/12 bag (longest run 1237 messages, 14 % of
# all 5-message windows identical), so a frozen Range is indistinguishable from a
# sub sitting still over the floor. ponytail: per-topic flag, not a per-sensor model.
FROZEN_CHECK = ("/barracuda/vectornav/imu", "/barracuda/dvl/odometry")
# Depth cross-check: a frozen altimeter IS judged when the DVL says the sub travelled
# vertically in the same sample window. On the 07/12 bag, mean vz over 2 s against the
# altimeter's own change: 0 false fires on healthy data at 3, 5 or 10 cm (439 windows),
# 31 % of windows carry >= 5 cm of vertical motion. Readings pinned at min_range or
# max_range (13 % of the bag, sub hugging the floor) are saturation, never "frozen".
DEPTH_TOPIC, DVL_TOPIC = "/barracuda/ping1d/range", "/barracuda/dvl/odometry"
DEPTH_TRAVEL_M = 0.05
SAMPLE_S = 2
ALL_TOPICS = tuple(SENSOR_TOPICS) + ESTIMATOR_TOPICS + HEALTH_TOPICS + CONTROL_TOPICS


@dataclass
class TopicState:
    present: bool            # listed by `ros2 topic list`
    hz: Optional[float]      # measured rate; None = present but no messages in the window
    sample: str = ""         # first and last message body seen (stamps removed), sensor topics only
    frozen: Optional[bool] = None   # first == last body over the window: publishing but not changing
    travel_z: Optional[float] = None  # DVL only: metres of vertical travel over the sample window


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

    def to_json(self, indent: Optional[int] = 2) -> str:
        """indent=None gives one line, for JSON Lines logs."""
        return json.dumps(dataclasses.asdict(self), indent=indent, sort_keys=True)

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


def probe_script(present: list[str], health: list[str], hz_window_s: int,
                 sampled: list[str] = ()) -> str:
    """One shell script that measures every present topic at once and prints
    `HZ <topic> <rate|none>`, `HEALTH <topic> <true|false|none>` and
    `SAMPLE <topic> <base64 of the echoed messages, stamps removed>` lines.
    Serial probing cost ~37 s per snapshot on the first live run; this is ~hz_window_s."""
    # PYTHONUNBUFFERED: the ros2 CLI is Python; killed by `timeout` with a full stdout
    # buffer it writes nothing, which read as "no messages" and "no sample".
    lines = ["d=$(mktemp -d)"]
    for i, t in enumerate(present):
        lines.append(f"PYTHONUNBUFFERED=1 timeout {hz_window_s} ros2 topic hz --window 20 {t} > $d/hz{i} 2>/dev/null &")
    for i, t in enumerate(health):
        lines.append(f"PYTHONUNBUFFERED=1 timeout {hz_window_s} ros2 topic echo --once {t} > $d/h{i} 2>/dev/null &")
    for i, t in enumerate(sampled):
        lines.append(f"PYTHONUNBUFFERED=1 timeout {SAMPLE_S} ros2 topic echo --no-arr {t} > $d/s{i} 2>/dev/null &")
    lines.append("wait")
    for i, t in enumerate(present):
        lines.append(f"echo HZ {t} $(grep -o 'average rate: [0-9.]*' $d/hz{i} | tail -1 | awk '{{print $3}}')")
    for i, t in enumerate(health):
        lines.append(f"echo HEALTH {t} $(grep -o -i 'data: *[a-z]*' $d/h{i} | head -1 | awk '{{print tolower($2)}}')")
    for i, t in enumerate(sampled):
        lines.append(f"echo SAMPLE {t} $(grep -v -E '^ *(sec|nanosec):' $d/s{i} | base64 -w0)")
    lines.append("rm -rf $d")
    return "\n".join(lines)


_NOISE = re.compile(r"\x1b\[|RTPS_|\[(Error|Warning)\]|^\[(INFO|WARN|ERROR)\]", re.M)


def split_messages(echoed: str) -> list[str]:
    """`ros2 topic echo` output into message bodies, stamps already removed.

    Fast DDS writes its own coloured log lines (SHM port lock failures when many
    CLI processes start at once) into the same stream; they are not message data."""
    clean = "\n".join(l for l in echoed.splitlines() if not _NOISE.search(l))
    return [m.strip() for m in clean.split("---") if m.strip()]


def parse_probe(out: str) -> tuple[dict[str, Optional[float]], dict[str, Optional[bool]], dict[str, TopicState]]:
    """Rates, health flags, and (sample, frozen) per sampled topic as partial TopicStates."""
    import base64
    rates: dict[str, Optional[float]] = {}
    flags: dict[str, Optional[bool]] = {}
    samples: dict[str, TopicState] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "HZ":
            rates[parts[1]] = float(parts[2]) if len(parts) > 2 else None
        elif len(parts) >= 2 and parts[0] == "HEALTH":
            flags[parts[1]] = (parts[2] == "true") if len(parts) > 2 and parts[2] in ("true", "false") else None
        elif len(parts) >= 3 and parts[0] == "SAMPLE":
            try:
                msgs = split_messages(base64.b64decode(parts[2]).decode(errors="replace"))
            except ValueError:
                msgs = []
            # The echo is killed by `timeout` mid-print, so the final chunk is usually a
            # truncated message: compare against the last COMPLETE one.
            complete = msgs[:-1] if len(msgs) >= 2 else msgs
            if complete:
                first, last = complete[0], complete[-1]
                # every complete message identical, not just the ends: a glitch that
                # repeats one sample at both edges must not read as a dead sensor
                frozen = len(complete) >= 5 and len(set(complete)) == 1   # sensor topics run >= 20 Hz
                if _pinned_range(first):
                    frozen = False   # altimeter saturated at min/max range: by design, not stuck
                text = first if first == last else f"first:\n{first}\nlast:\n{last}"
                samples[parts[1]] = TopicState(True, None, sample=text[:1500], frozen=frozen,
                                               travel_z=_vertical_travel(complete))
    return rates, flags, samples


_VZ = re.compile(r"^twist:\n  twist:\n    linear:\n      x: \S+\n      y: \S+\n      z: (\S+)", re.M)
_RANGE = re.compile(r"^(range|min_range|max_range): (\S+)", re.M)


def _vertical_travel(msgs: list[str]) -> Optional[float]:
    """Odometry only: mean twist.linear.z over the sample window, in metres travelled."""
    vz = [float(m.group(1)) for msg in msgs for m in _VZ.finditer(msg)]
    return sum(vz) / len(vz) * SAMPLE_S if vz else None


def _pinned_range(msg: str) -> bool:
    f = {m.group(1): m.group(2) for m in _RANGE.finditer(msg)}
    return "range" in f and f["range"] in (f.get("min_range"), f.get("max_range"))


def latch_frozen_depth(snap: "Snapshot", held: Optional[str]) -> Optional[str]:
    """`watch` only: once the depth cross-check has fired, keep the altimeter judged frozen
    until its reading changes. Without this the finding drops every time the sub stops
    moving vertically (run 14: reported, then "cleared" 40 s later with the fault still in).
    Returns the sample to hold; None when the reading moved or nothing is frozen."""
    d = snap.topics.get(DEPTH_TOPIC)
    if d is None or not d.present or not d.sample:
        return None
    if held is not None and d.sample == held and d.frozen is None:
        d.frozen = True   # still the exact reading we already judged stuck
    return d.sample if d.frozen else None


def collect(runner: Runner, hz_window_s: int = 3, log_lines: int = 40,
            log_container: Optional[str] = None) -> Snapshot:
    """Take a snapshot. Every probe is read-only."""
    # --no-daemon: the ros2 daemon can wedge (XML-RPC "!rclpy.ok()") and then every
    # daemon-backed command returns nothing, which would read as an empty graph.
    listed = set(runner.run("ros2 topic list --no-daemon --spin-time 2 2>/dev/null").split())
    # A probe that could not run is not an empty graph: say which.
    note = f"probe failed: {runner.last_error}" if (not listed and runner.last_error) else ""
    present = [t for t in ALL_TOPICS if t in listed]
    present_health = [t for t in HEALTH_TOPICS if t in listed]
    sampled = [t for t in SENSOR_TOPICS if t in listed]
    rates, flags, samples = parse_probe(runner.run(probe_script(present, present_health, hz_window_s, sampled))) \
        if present else ({}, {}, {})
    topics = {}
    for t in ALL_TOPICS:
        s = samples.get(t)
        topics[t] = TopicState(present=t in listed, hz=rates.get(t),
                               sample=s.sample if s else "",
                               frozen=s.frozen if s and t in FROZEN_CHECK else None,
                               travel_z=s.travel_z if s else None)
    # frozen depth counts only when the DVL says we moved: otherwise it may be a still sub
    dvl, depth = samples.get(DVL_TOPIC), samples.get(DEPTH_TOPIC)
    if depth and depth.frozen and dvl and dvl.travel_z is not None and abs(dvl.travel_z) >= DEPTH_TRAVEL_M:
        topics[DEPTH_TOPIC].frozen = True
    health = {t: flags.get(t) for t in HEALTH_TOPICS}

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
