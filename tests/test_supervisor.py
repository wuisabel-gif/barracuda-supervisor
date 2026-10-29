"""Offline tests: synthetic snapshots through the rules, playbook and recovery."""
import json
import pathlib
import tempfile
import unittest

from supervisor import playbook, recovery
from supervisor.cli import main
from supervisor.llm import build_prompt, parse_json_object
from supervisor.rules import triage
from supervisor.snapshot import ALL_TOPICS, HEALTH_TOPICS, SENSOR_TOPICS, Snapshot, TopicState

ROOT = pathlib.Path(__file__).resolve().parents[1]


def snap(live=ALL_TOPICS, no_msgs=(), absent=(), health=None, graph=True, disk=30.0):
    topics = {}
    for t in ALL_TOPICS:
        if t in absent:
            topics[t] = TopicState(False, None)
        elif t in no_msgs:
            topics[t] = TopicState(True, None)
        elif t in live:
            topics[t] = TopicState(True, 10.0)
        else:
            topics[t] = TopicState(False, None)
    h = {t: True for t in HEALTH_TOPICS}
    h.update(health or {})
    return Snapshot("2026-10-28T00:00:00+00:00", "test", graph, topics, h, [], disk)


def kinds(findings):
    return [f.kind for f in findings]


class Rules(unittest.TestCase):
    def test_healthy(self):
        self.assertEqual(kinds(triage(snap())), ["HEALTHY"])

    def test_link_down_short_circuits(self):
        f = triage(snap(graph=False))
        self.assertEqual(kinds(f), ["LINK_DOWN"])
        self.assertIn("link", f[0].recommendation)

    def test_one_sensor_silent_names_the_live_ones(self):
        f = triage(snap(no_msgs=["/barracuda/dvl/odometry"]))
        self.assertEqual(kinds(f), ["SENSOR_SILENT"])
        self.assertIn("dvl is silent", f[0].summary)
        self.assertIn("imu", f[0].summary)
        self.assertTrue(any("present, no messages" in e for e in f[0].evidence))

    def test_all_sensors_off_is_not_three_driver_faults(self):
        f = triage(snap(absent=list(SENSOR_TOPICS)))
        self.assertEqual(kinds(f), ["SENSORS_OFF"])
        self.assertEqual(f[0].kind, "SENSORS_OFF")
        self.assertNotIn("SENSOR_SILENT", kinds(f))

    def test_estimator_dead_with_live_sensors(self):
        f = triage(snap(no_msgs=["/barracuda/local_odometry", "/barracuda/estimated_odometry",
                                 "/barracuda/estimated_pose"]))
        self.assertIn("ESTIMATOR_SILENT", kinds(f))

    def test_health_false_is_a_warning_not_a_link_problem(self):
        f = triage(snap(health={"/barracuda/estimator_health": False}))
        self.assertEqual(kinds(f), ["ESTIMATOR_UNHEALTHY"])
        self.assertEqual(f[0].severity, "warning")

    def test_probe_failure_is_not_a_link_diagnosis(self):
        s = snap(graph=False)
        s.note = "probe failed: Error response from daemon: container x is not running"
        f = triage(s)
        self.assertEqual(kinds(f), ["PROBE_FAILED"])
        self.assertIn("not running", f[0].evidence[0])

    def test_disk_full(self):
        self.assertIn("DISK_FULL", kinds(triage(snap(disk=97.0))))


class Playbook(unittest.TestCase):
    def setUp(self):
        self.entries = playbook.load(ROOT / "playbook" / "failures.md")

    def test_parses_every_section_with_symptoms(self):
        self.assertGreater(len(self.entries), 5)
        for e in self.entries:
            self.assertIn("Symptoms", e.fields, e.title)

    def test_dvl_silent_matches_the_dvl_entry_first(self):
        f = triage(snap(no_msgs=["/barracuda/dvl/odometry"]))[0]
        top = playbook.match(f, self.entries)[0]
        self.assertIn("DVL", top.title)

    def test_link_down_matches_the_router_entry(self):
        f = triage(snap(graph=False))[0]
        titles = " ".join(e.title for e in playbook.match(f, self.entries))
        self.assertIn("Router", titles)


class Recovery(unittest.TestCase):
    def test_dry_run_never_executes(self):
        out = recovery.run("restart_stack_container", container="barracuda-x")
        self.assertTrue(out.startswith("dry-run (high risk): docker restart barracuda-x"))

    def test_unknown_action_refused(self):
        with self.assertRaises(KeyError):
            recovery.render("publish_wrench")

    def test_missing_argument_is_an_error_not_a_blank(self):
        with self.assertRaises(ValueError):
            recovery.render("resume_paused_process")

    def test_execute_requires_typed_yes(self):
        self.assertEqual(recovery.run("resume_paused_process", execute=True,
                                      confirm=lambda _: "no", pid="1"), "aborted")

    def test_whitelist_has_no_actuator_paths(self):
        for a in recovery.ACTIONS.values():
            for part in a.command:
                for bad in ("wrench", "cmd_thrust", "pwm", "thruster_enable", "killswitch"):
                    self.assertNotIn(bad, part.lower(), a.name)


class SnapshotIO(unittest.TestCase):
    def test_json_roundtrip_and_cli_triage(self):
        s = snap(no_msgs=["/barracuda/vectornav/imu"])
        back = Snapshot.from_json(s.to_json())
        self.assertEqual(back, s)
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "s.json"
            path.write_text(s.to_json())
            self.assertEqual(main(["triage", str(path)]), 1)      # a finding -> exit 1
            path.write_text(snap().to_json())
            self.assertEqual(main(["triage", str(path)]), 0)


class Llm(unittest.TestCase):
    def test_prompt_mentions_findings_and_playbook(self):
        s = snap(no_msgs=["/barracuda/dvl/odometry"])
        f = triage(s)
        e = playbook.match(f[0], playbook.load(ROOT / "playbook" / "failures.md"))
        text = build_prompt(s, f, e)
        self.assertIn("SENSOR_SILENT", text)
        self.assertIn("Playbook entries", text)

    def test_json_extraction_from_chatty_output(self):
        self.assertEqual(parse_json_object('Sure! {"diagnosis": "dvl"} hope that helps'),
                         {"diagnosis": "dvl"})
        self.assertIsNone(parse_json_object("no json here"))
        self.assertIsNone(parse_json_object(json.dumps([1, 2])))


if __name__ == "__main__":
    unittest.main()
