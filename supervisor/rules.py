"""Deterministic triage: the questions a tired human asks first, in order.

The rules run before any model and their output goes to the model as context.
Each Finding names its evidence so the recommendation can be checked by hand.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .snapshot import DEPTH_TOPIC, DEPTH_TRAVEL_M, DVL_TOPIC, ESTIMATOR_TOPICS, HEALTH_TOPICS, SENSOR_TOPICS, Snapshot


@dataclass
class Finding:
    kind: str            # PROBE_FAILED, LINK_DOWN, SENSORS_OFF, SENSOR_SILENT, SENSOR_FROZEN, SENSORS_FROZEN, ESTIMATOR_SILENT, ESTIMATOR_UNHEALTHY, DISK_FULL, HEALTHY
    severity: str        # critical | warning | info
    summary: str
    evidence: list[str] = field(default_factory=list)
    recommendation: str = ""
    keywords: tuple[str, ...] = ()   # used to look up the playbook

    def __str__(self) -> str:
        lines = [f"[{self.severity.upper()}] {self.kind}: {self.summary}"]
        lines += [f"    evidence: {e}" for e in self.evidence]
        if self.recommendation:
            lines.append(f"    next: {self.recommendation}")
        return "\n".join(lines)


def _depth_travel_line(snap: Snapshot) -> str:
    tz = snap.topics[DVL_TOPIC].travel_z
    if tz is not None and abs(tz) >= DEPTH_TRAVEL_M:
        return f"{DVL_TOPIC}: {abs(tz):.2f} m of vertical travel in the same window, so the altimeter reading should have moved"
    # judged in an earlier window that had motion; held (watch latch) while the reading stays identical
    return f"{DVL_TOPIC}: {abs(tz or 0):.2f} m of vertical travel now; the reading has not changed since the window that showed motion"


def triage(snap: Snapshot) -> list[Finding]:
    findings: list[Finding] = []

    if snap.note.startswith("probe failed"):
        return [Finding(
            "PROBE_FAILED", "critical",
            "the supervisor could not run its probe, so it knows nothing about the robot",
            [snap.note],
            "fix the probe path first: is the container running (`docker ps -a`), is docker/ros2 "
            "on PATH, does the container name match?",
            ("container", "docker", "not running"),
        )]

    if not snap.graph_visible:
        return [Finding(
            "LINK_DOWN", "critical",
            "no ROS graph visible from here",
            ["`ros2 topic list` returned nothing"],
            "check the link before the robot: Wi-Fi/tether to the Jetson, then the "
            "container is up (`docker ps`), then ROS_DOMAIN_ID and RMW match the stack",
            ("router", "wi-fi", "dds", "link", "unreachable"),
        )]

    live_sensors = [t for t in SENSOR_TOPICS if snap.live(t)]
    silent_sensors = [t for t in SENSOR_TOPICS if not snap.live(t)]

    if not live_sensors:
        findings.append(Finding(
            "SENSORS_OFF", "critical",
            "every sensor topic is silent while the graph is visible",
            [f"{t}: {_describe(snap, t)}" for t in SENSOR_TOPICS],
            "suspect power or the sensor bring-up, not one driver; check the launch log first",
            ("no sensor publishers", "bring-up", "power"),
        ))
    else:
        for t in silent_sensors:
            role = SENSOR_TOPICS[t]
            findings.append(Finding(
                "SENSOR_SILENT", "critical",
                f"{role} is silent while {', '.join(SENSOR_TOPICS[s] for s in live_sensors)} is live",
                [f"{t}: {_describe(snap, t)}"] + [f"{s}: {_describe(snap, s)}" for s in live_sensors],
                f"check the {role} driver process (hung shows as STAT T in ps) and its link; "
                f"the estimator will dead-reckon until it is back",
                (role, "silent", "driver"),
            ))

    frozen = [t for t in live_sensors if snap.topics[t].frozen]
    if len(frozen) >= 2:
        roles = ", ".join(SENSOR_TOPICS[t] for t in frozen)
        findings.append(Finding(
            "SENSORS_FROZEN", "critical",
            f"{roles} are all publishing but none of their payloads change",
            [f"{t}: {snap.topics[t].hz:.1f} Hz, first == last message body (stamps aside)" for t in frozen],
            "two or more sensors frozen in the same window is one cause, not several: suspect "
            "shared power, the sensor bus or the host they run on before any single driver",
            ("stale", "frozen", "power", "bring-up", "bus"),
        ))
    else:
        for t in frozen:
            state = snap.topics[t]
            role = SENSOR_TOPICS[t]
            findings.append(Finding(
                "SENSOR_FROZEN", "critical",
                f"{role} publishes at {state.hz:.1f} Hz but its payload has not changed over the sample window",
                [f"{t}: {state.hz:.1f} Hz, first == last message body (stamps aside)"]
                + ([_depth_travel_line(snap)] if t == DEPTH_TOPIC else []),
                f"treat {role} as dead even though the topic looks alive: a stuck sensor or a driver "
                f"republishing its last reading; the estimator will trust stale values",
                (role, "stale", "frozen", "stuck", "unchanged"),
            ))

    estimator_live = [t for t in ESTIMATOR_TOPICS if snap.live(t)]
    if live_sensors and not estimator_live:
        findings.append(Finding(
            "ESTIMATOR_SILENT", "critical",
            "sensors are live but no estimator output",
            [f"{t}: {_describe(snap, t)}" for t in ESTIMATOR_TOPICS],
            "the estimator node is down or wedged; read its log before restarting anything",
            ("estimator", "wedge", "readers", "silent"),
        ))

    for t in HEALTH_TOPICS:
        if snap.health.get(t) is False:
            findings.append(Finding(
                "ESTIMATOR_UNHEALTHY", "warning",
                f"{t.rsplit('/', 1)[-1]} reports false",
                [f"{t}: data: false"] + [f"{s}: {_describe(snap, s)}" for s in SENSOR_TOPICS],
                "sensors live + health false points at the estimate itself: look for position "
                "jumps or growing error, not a dropped link",
                ("drift", "diverge", "estimator", "unobservab"),
            ))

    if snap.disk_pct is not None and snap.disk_pct >= 95:
        findings.append(Finding(
            "DISK_FULL", "warning",
            f"disk {snap.disk_pct:.0f}% full",
            [f"disk_pct={snap.disk_pct}"],
            "stop any bag recording; free space before the stack starts failing to write",
            ("disk", "full"),
        ))

    if not findings:
        findings.append(Finding("HEALTHY", "info", "all monitored topics live, health flags true",
                                [f"{t}: {_describe(snap, t)}" for t in SENSOR_TOPICS]))
    return findings


def _describe(snap: Snapshot, topic: str) -> str:
    state = snap.topics.get(topic)
    if state is None or not state.present:
        return "absent"
    if not state.hz:
        return "present, no messages"
    if state.frozen:
        return f"{state.hz:.1f} Hz, payload frozen"
    return f"{state.hz:.1f} Hz"
