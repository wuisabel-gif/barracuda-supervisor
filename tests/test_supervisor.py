"""Offline tests: synthetic snapshots through the rules, playbook and recovery."""
import base64
import json
import pathlib
import tempfile
import threading
import unittest

from supervisor import playbook, recovery
from supervisor.cli import ChangeConfirmer, ModelWorker, main
from supervisor.llm import build_prompt, parse_json_object
from supervisor.rules import skipped_inputs, triage
from supervisor.snapshot import (ALL_TOPICS, HEALTH_TOPICS, SENSOR_TOPICS, Snapshot, TopicState,
                                 parse_probe, probe_script)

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

    def test_frozen_sensor_is_a_fault_even_at_full_rate(self):
        s = snap()
        s.topics["/barracuda/dvl/odometry"].frozen = True
        s.topics["/barracuda/dvl/odometry"].hz = 60.0
        f = triage(s)
        self.assertEqual(kinds(f), ["SENSOR_FROZEN"])
        self.assertIn("60.0 Hz", f[0].summary)
        self.assertIn("stale", f[0].keywords)

    def test_two_frozen_sensors_are_one_finding_about_a_shared_cause(self):
        s = snap()
        for t in ("/barracuda/dvl/odometry", "/barracuda/vectornav/imu"):
            s.topics[t].frozen = True
            s.topics[t].hz = 60.0
        f = triage(s)
        self.assertEqual(kinds(f), ["SENSORS_FROZEN"])
        self.assertIn("dvl", f[0].summary)
        self.assertIn("imu", f[0].summary)
        self.assertIn("power", f[0].recommendation)

    def test_frozen_flag_ignored_when_topic_not_live(self):
        s = snap(no_msgs=["/barracuda/dvl/odometry"])
        s.topics["/barracuda/dvl/odometry"].frozen = True   # cannot happen, but must not double-report
        self.assertEqual(kinds(triage(s)), ["SENSOR_SILENT"])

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

    def test_one_shared_word_is_not_a_match(self):
        from supervisor.rules import Finding
        f = Finding("SENSOR_FROZEN", "critical", "depth frozen", keywords=("depth", "stale", "frozen", "stuck", "unchanged"))
        titles = [e.title for e in playbook.match(f, self.entries)]
        self.assertNotIn("ZED depth reads ~25% short underwater", titles)
        self.assertTrue(all("frozen" in t.lower() or "stale" in t.lower() for t in titles), titles)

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


class Probe(unittest.TestCase):
    def test_script_probes_everything_concurrently_then_waits(self):
        script = probe_script(["/a", "/b"], ["/h"], 3, sampled=["/a"])
        self.assertEqual(script.count("&\n"), 4)          # four background probes
        self.assertIn("ros2 topic echo --no-arr /a", script)
        self.assertIn("\nwait\n", script)
        self.assertIn("ros2 topic hz --window 20 /b", script)
        self.assertIn("ros2 topic echo --once /h", script)

    def test_parse_handles_missing_values(self):
        rates, flags, samples = parse_probe("HZ /a 12.5\nHZ /b\nHEALTH /h false\nHEALTH /g\njunk line")
        self.assertEqual(rates, {"/a": 12.5, "/b": None})
        self.assertEqual(flags, {"/h": False, "/g": None})
        self.assertEqual(samples, {})

    def test_sample_detects_a_frozen_payload(self):
        import base64
        # the final chunk is a message cut off by `timeout` and must be ignored
        live = base64.b64encode(b"twist:\n  x: 0.1\n---\ntwist:\n  x: 0.2\n---\ntwist:\n  x: 0.3\n---\ntwi").decode()
        frozen = base64.b64encode(b"---".join([b"twist:\n  x: 0.1\n"] * 5) + b"---\ntwist:\n  x: 0").decode()
        two = base64.b64encode(b"a: 1\n---\na: 1\n---\na:").decode()   # one truncated + two complete: too few
        _, _, samples = parse_probe(f"SAMPLE /live {live}\nSAMPLE /frozen {frozen}\nSAMPLE /two {two}\nSAMPLE /bad !!!")
        self.assertFalse(samples["/live"].frozen)
        self.assertIn("first:", samples["/live"].sample)
        self.assertTrue(samples["/frozen"].frozen)
        self.assertEqual(samples["/frozen"].sample, "twist:\n  x: 0.1")
        self.assertFalse(samples["/two"].frozen)   # needs 5 complete identical messages
        self.assertNotIn("/bad", samples)

    def test_identical_ends_with_a_different_middle_is_not_frozen(self):
        import base64
        ends = base64.b64encode(b"a: 1\n---\na: 2\n---\na: 1\n---\na:").decode()
        _, _, samples = parse_probe(f"SAMPLE /t {ends}")
        self.assertFalse(samples["/t"].frozen)

    def test_dds_log_noise_is_not_message_data(self):
        import base64
        from supervisor.snapshot import split_messages
        noisy = ("\x1b[37;1m2026-10-29 06:45:59 \x1b[31;1m[RTPS_TRANSPORT_SHM Error] Failed init_port\n"
                 + "---\n".join(["header:\n  frame_id: odom\n"] * 5) + "---\nhea")
        self.assertEqual(split_messages(noisy)[0], "header:\n  frame_id: odom")
        _, _, samples = parse_probe("SAMPLE /t " + base64.b64encode(noisy.encode()).decode())
        self.assertTrue(samples["/t"].frozen)

    @unittest.skipUnless(__import__('sys').platform.startswith('linux'), 'exercises GNU timeout + bash job control; Linux only')
    def test_script_runs_in_bash_with_a_fake_ros2(self):
        import os, subprocess, tempfile
        with tempfile.TemporaryDirectory() as d:
            fake = pathlib.Path(d) / "ros2"
            fake.write_text("#!/bin/bash\ncase \"$*\" in *hz*) echo 'average rate: 4.900';; *echo*) echo 'data: true';; esac\n")
            fake.chmod(0o755)
            env = dict(os.environ, PATH=f"{d}:{os.environ['PATH']}")
            out = subprocess.run(["bash", "-c", probe_script(["/x"], ["/y"], 1)], env=env,
                                 capture_output=True, text=True, timeout=20).stdout
        rates, flags, _ = parse_probe(out)
        self.assertEqual((rates, flags), ({"/x": 4.9}, {"/y": True}))


class Collect(unittest.TestCase):
    def test_frozen_is_only_judged_on_noisy_sensors(self):
        from supervisor.snapshot import collect
        body = base64.b64encode(b"---".join([b"range: 1.676\n"] * 6)).decode()
        outputs = iter(["/barracuda/ping1d/range\n/barracuda/dvl/odometry",
                        f"SAMPLE /barracuda/ping1d/range {body}\nSAMPLE /barracuda/dvl/odometry {body}"])
        class Stub:
            container = None; last_error = ""
            def run(self, cmd): return next(outputs)
        snap = collect(Stub())
        self.assertIsNone(snap.topics["/barracuda/ping1d/range"].frozen)   # altimeter legitimately repeats
        self.assertEqual(snap.topics["/barracuda/ping1d/range"].sample, "range: 1.676")  # but the sample stays
        self.assertTrue(snap.topics["/barracuda/dvl/odometry"].frozen)


class DepthCrossCheck(unittest.TestCase):
    ODOM = "pose:\n  pose:\n    position:\n      z: 0.0\ntwist:\n  twist:\n    linear:\n      x: {x}\n      y: 0.0\n      z: {vz}\n    angular:\n      z: 0.0\n"
    RANGE = "range: {r}\nmin_range: 0.5\nmax_range: 30.0\n"

    def probe(self, vz, r):
        import base64
        odom = base64.b64encode(b"---".join(self.ODOM.format(x=0.1 + i / 100, vz=vz).encode() for i in range(6))).decode()  # a live DVL varies
        rng = base64.b64encode(b"---".join([self.RANGE.format(r=r).encode()] * 6)).decode()
        outputs = iter(["\n".join(SENSOR_TOPICS),
                        "HZ /barracuda/vectornav/imu 56.0\nHZ /barracuda/dvl/odometry 60.0\nHZ /barracuda/ping1d/range 30.0\n"
                        f"SAMPLE /barracuda/dvl/odometry {odom}\nSAMPLE /barracuda/ping1d/range {rng}"])
        class Stub:
            container = None; last_error = ""
            def run(self, cmd): return next(outputs)
        from supervisor.snapshot import collect
        return collect(Stub())

    def test_frozen_depth_counts_when_the_dvl_says_we_moved(self):
        snap = self.probe(vz=0.06, r=1.676)          # 0.06 m/s over the 2 s window = 0.12 m
        self.assertAlmostEqual(snap.topics["/barracuda/dvl/odometry"].travel_z, 0.12)
        self.assertTrue(snap.topics["/barracuda/ping1d/range"].frozen)
        text = "\n".join(str(f) for f in triage(snap))
        self.assertIn("SENSOR_FROZEN: depth", text)
        self.assertIn("0.12 m of vertical travel", text)

    def test_frozen_depth_is_unknown_when_the_sub_is_still(self):
        snap = self.probe(vz=0.01, r=1.676)          # 2 cm: within DVL noise, altimeter may hold
        self.assertIsNone(snap.topics["/barracuda/ping1d/range"].frozen)
        self.assertNotIn("SENSOR_FROZEN", "\n".join(str(f) for f in triage(snap)))

    def test_altimeter_pinned_at_min_range_is_saturation_not_frozen(self):
        snap = self.probe(vz=0.2, r=0.5)             # hugging the floor while descending
        self.assertIsNone(snap.topics["/barracuda/ping1d/range"].frozen)


    def test_watch_latch_holds_frozen_depth_until_the_reading_changes(self):
        from supervisor.snapshot import latch_frozen_depth
        moving = self.probe(vz=0.06, r=1.676)
        held = latch_frozen_depth(moving, None)          # cross-check fired: hold this reading
        self.assertEqual(held, moving.topics["/barracuda/ping1d/range"].sample)
        still = self.probe(vz=0.0, r=1.676)              # sub stopped; same reading
        held = latch_frozen_depth(still, held)
        self.assertTrue(still.topics["/barracuda/ping1d/range"].frozen)   # still judged stuck
        self.assertIn("SENSOR_FROZEN: depth", "\n".join(str(f) for f in triage(still)))
        self.assertIn("has not changed since the window that showed motion", "\n".join(str(f) for f in triage(still)))
        moved = self.probe(vz=0.0, r=1.702)              # reading changed: altimeter is alive
        self.assertIsNone(latch_frozen_depth(moved, held))
        self.assertIsNone(moved.topics["/barracuda/ping1d/range"].frozen)
        self.assertIsNone(latch_frozen_depth(self.probe(vz=0.0, r=1.676), None))  # never fired: no latch


class Debounce(unittest.TestCase):
    def test_watch_key_ignores_measured_numbers(self):
        from supervisor.cli import finding_key
        from supervisor.rules import Finding
        a = Finding("SENSOR_FROZEN", "critical", "depth publishes at 30.0 Hz but its payload has not changed")
        b = Finding("SENSOR_FROZEN", "critical", "depth publishes at 29.9 Hz but its payload has not changed")
        c = Finding("SENSOR_FROZEN", "critical", "imu publishes at 30.0 Hz but its payload has not changed")
        self.assertEqual(finding_key(a), finding_key(b))   # run 14b: jitter kept two snapshots from agreeing
        self.assertNotEqual(finding_key(a), finding_key(c))

    def test_single_snapshot_blip_is_not_reported(self):
        c = ChangeConfirmer(2)
        self.assertEqual(c.offer(("HEALTHY",)), "change seen 1/2, waiting to confirm")
        self.assertEqual(c.offer(("HEALTHY",)), "report")
        self.assertEqual(c.offer(("SENSORS_OFF",)), "change seen 1/2, waiting to confirm")   # the blip
        self.assertEqual(c.offer(("HEALTHY",)), "unchanged")                                 # back: nothing reported
        self.assertEqual(c.offer(("SENSOR_SILENT:dvl",)), "change seen 1/2, waiting to confirm")
        self.assertEqual(c.offer(("SENSOR_SILENT:dvl",)), "report")                         # real fault
        self.assertEqual(c.offer(("SENSOR_SILENT:dvl",)), "unchanged")

    def test_confirm_one_reports_immediately(self):
        self.assertEqual(ChangeConfirmer(1).offer(("X",)), "report")

    def test_jsonl_line_is_one_line(self):
        self.assertNotIn("\n", snap().to_json(indent=None))


class Llm(unittest.TestCase):
    def test_prompt_mentions_findings_and_playbook(self):
        s = snap(no_msgs=["/barracuda/dvl/odometry"])
        f = triage(s)
        e = playbook.match(f[0], playbook.load(ROOT / "playbook" / "failures.md"))
        text = build_prompt(s, f, e)
        self.assertIn("SENSOR_SILENT", text)
        self.assertIn("Playbook entries", text)

    def test_prompt_orders_critical_first_and_marks_frozen_sensors(self):
        s = snap(health={"/barracuda/estimator_health": False})
        s.topics["/barracuda/ping1d/range"].frozen = True
        s.topics["/barracuda/ping1d/range"].hz = 30.0
        f = triage(s)   # warning is produced before the frozen critical? ordering must not matter
        text = build_prompt(s, f, [])
        self.assertLess(text.index("SENSOR_FROZEN"), text.index("ESTIMATOR_UNHEALTHY"))
        self.assertIn("30.0 Hz, payload frozen", text)
        self.assertNotIn("/barracuda/ping1d/range: 30.0 Hz\n", text)

    def test_playbook_match_must_name_a_shown_entry(self):
        from supervisor.llm import validate_playbook_match
        shown = [playbook.Entry("DVL topic silent while the estimator still subscribes (injected 09/24)")]
        ok = validate_playbook_match({"playbook_match": shown[0].title}, shown)
        self.assertEqual(ok["playbook_match"], shown[0].title)
        bad = validate_playbook_match({"playbook_match": "ESTIMATOR_SILENT"}, shown)
        self.assertIsNone(bad["playbook_match"])
        self.assertEqual(bad["playbook_match_rejected"], "ESTIMATOR_SILENT")
        self.assertIsNone(validate_playbook_match({"playbook_match": None}, shown)["playbook_match"])
        dropped = validate_playbook_match({"playbook_match": "DVL topic silent while the estimator still subscribes"}, shown)
        self.assertEqual(dropped["playbook_match"], shown[0].title)   # suffix dropped by the model: still that entry

    def test_json_extraction_from_chatty_output(self):
        self.assertEqual(parse_json_object('Sure! {"diagnosis": "dvl"} hope that helps'),
                         {"diagnosis": "dvl"})
        self.assertIsNone(parse_json_object("no json here"))
        self.assertIsNone(parse_json_object(json.dumps([1, 2])))


TF_LINE = ("[estimator_node-3] [WARN] [1790311300.575548566] [barracuda.estimator]: Skipping DVL sample: "
           "could not resolve static sensor TF barracuda/base_link <- barracuda/dvl_link")


class SkippingRule(unittest.TestCase):
    def with_logs(self, logs):
        s = snap()
        s.logs = logs
        return triage(s)

    def test_repeated_skip_is_reported_with_the_reason_and_a_tf_hint(self):
        f = [x for x in self.with_logs([TF_LINE] * 5) if x.kind == "ESTIMATOR_SKIPPING"]
        self.assertEqual(len(f), 1)
        self.assertIn("DVL", f[0].summary)
        self.assertIn("static sensor TF", f[0].summary)
        self.assertIn("barracuda_description", f[0].recommendation)
        self.assertIn("5 lines", f[0].evidence[0])

    def test_one_or_two_lines_are_a_startup_race_not_a_finding(self):
        self.assertEqual(kinds(self.with_logs([TF_LINE] * 2)), ["HEALTHY"])

    def test_saturated_altimeter_is_not_a_fault(self):
        line = "[WARN] [1.0] [barracuda.estimator]: Skipping altimeter sample: range 0.50 m outside [0.55, 30.00]"
        self.assertEqual(kinds(self.with_logs([line] * 20)), ["HEALTHY"])

    def test_numbers_and_colour_codes_do_not_split_one_reason_into_many(self):
        logs = [f"\x1b[33m[WARN] [{i}.5] [barracuda.estimator]: Skipping DVL sample: latest IMU angular "
                f"velocity is too old for lever-arm compensation ({i * 0.1:.2f} s)\x1b[0m" for i in range(4)]
        got = skipped_inputs(logs)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0], "DVL")
        self.assertEqual(got[0][2], 4)
        self.assertIn("IMU first", self.with_logs(logs)[0].recommendation)

    def test_two_inputs_rejected_give_two_findings(self):
        imu = "[WARN] [1.0] [barracuda.estimator]: Skipping IMU sample: non-finite accel/gyro."
        self.assertEqual(kinds(self.with_logs([TF_LINE] * 3 + [imu] * 3)).count("ESTIMATOR_SKIPPING"), 2)


class ModelOffTheDetectionThread(unittest.TestCase):
    def test_submit_returns_while_the_model_is_still_thinking_and_refuses_a_second_job(self):
        release, started, done = threading.Event(), threading.Event(), []
        worker = ModelWorker()

        def slow():
            started.set()
            release.wait(5)
            done.append("first")

        self.assertTrue(worker.submit(slow))          # returns at once; the model has not answered
        self.assertTrue(started.wait(2))
        self.assertEqual(done, [])
        self.assertTrue(worker.busy())
        self.assertFalse(worker.submit(lambda: done.append("second")))   # one slot, no queue
        release.set()
        worker.join(2)
        self.assertEqual(done, ["first"])
        self.assertTrue(worker.submit(lambda: done.append("third")))     # free again
        worker.join(2)
        self.assertEqual(done, ["first", "third"])



if __name__ == "__main__":
    unittest.main()
