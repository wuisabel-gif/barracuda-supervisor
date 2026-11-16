# barracuda-supervisor

An AI debugging agent in the wet-test loop for the Barracuda AUV.

## Why

During wet tests our debugging feedback loop is too slow. When the estimator
diverges or we lose the DVL, the IMU, the Wi-Fi or the Jetson, we find out
minutes later, from a rosbag or from watching the vehicle misbehave. This
project puts a diagnostician directly into the test: it watches ROS topic
rates, health flags, diagnostics and logs continuously, says within seconds
whether the problem is a dropped link, a dead sensor, an unstable estimate or
another known fault, and recommends the next step from a short whitelist.

When internet is available, the agent is a cloud coding agent (Claude Code or
Codex) over SSH, on subscriptions we already have, using the tools and rules in
this repo. At the pool and at competition the Jetson is often reachable over
the local router while the network has no internet. For that case the same
tools and playbook run under a local model through Ollama on the ground-station
laptop. [ROSA](https://github.com/nasa-jpl/rosa) is a candidate for a later
local or onboard version. Those come second: first the agent has to prove it can
diagnose real faults, and the Jetson has to be benchmarked under the full stack
before we decide whether an extra model belongs onboard.

## Architecture

```text
                 BARRACUDA
                     |
           ROS 2 + health monitor
                     |
                live context
                     |
        +------------+------------+
        |                         |
   RAG / memory              agent tools
   (playbook/)            (snapshot, logs)
        |                         |
        +------------+------------+
                     |
               AI SUPERVISOR
                     |
        +------------+------------+
        |                         |
   cloud agent              local fallback
   Codex / Claude Code      Ollama / Llama
   (internet + SSH)         (no internet)
        |                         |
        +------------+------------+
                     |
         diagnosis + recommendation
                     |
            recovery manager
          (whitelisted actions)
                     |
                 BARRACUDA
```

## What exists today

Pure Python, standard library only, no ROS install needed on the laptop
(probes shell out to `ros2` locally or inside the stack container).

| Piece | Module | Status |
| --- | --- | --- |
| Snapshot of topic rates, payload samples (frozen detection), health flags, logs, disk | `supervisor/snapshot.py` | works, read-only, one parallel probe call |
| Deterministic triage: probe failed, link down, sensors off, one sensor silent, sensor frozen at full rate, estimator silent, health false, disk full | `supervisor/rules.py` | works, tested |
| Playbook of real failures, matched by symptoms | `playbook/failures.md`, `supervisor/playbook.py` | 16 entries from the 2026 season |
| Optional model backend (OpenAI-compatible: Ollama or hosted) | `supervisor/llm.py` | works, off by default |
| Recovery whitelist, dry-run by default, typed yes to execute | `supervisor/recovery.py` | 3 actions, no actuator paths |
| Rules for a coding agent operating this | `AGENTS.md` | ported from the first live run |

Not yet: retrieval over bags, a benchmark of the local model against the
cloud agent, onboard deployment.

## Measured so far

Three runs on the big PC against replayed 2026-07-12 wet-test data, with the
DVL publisher paused while the IMU kept running (`runs/`):

| run | change | time to correct diagnosis | false reports |
| --- | --- | --- | --- |
| 01 | serial probes, ~37 s per snapshot | 63 s | 0 |
| 02 | all probes in one parallel call | ~1 s | 4 (probe missed a live publisher in a 3 s window) |
| 03 | 4 s window, report only after 2 agreeing snapshots | **9 s** | **0** |

Each time the rules named the right sensor, the live sensor it was distinguished
from, and the matching playbook entry first. No model was involved.

Runs 04 and 05 added a local model (`qwen3-vl:8b-instruct` via Ollama, running on
CPU because the GPU was full) on top of each confirmed change:

| run | model result |
| --- | --- |
| 04 | At baseline it repeated the keyword-retrieved playbook entry ("DVL silent") while the DVL was measured at 59 Hz. Retrieval, not evidence, drove the answer. |
| 05 | With the prompt told to reject candidates the snapshot contradicts: correct diagnosis of the injected fault on every field ("DVL driver hung or dead (SIGSTOP)", `kill -CONT`, confirm by the topic resuming), 53 s after the rules had already named the sensor. |

Conclusion so far: on a fault the rules name, the model adds the explanation
and the fix text, not detection.

Runs 06 and 07 tried the fault the rules could not name: a DVL republishing one
frozen message at its full 60 Hz. The snapshot gained a payload sample per
sensor (2 s of `echo`, stamps stripped, `frozen` when the first and last
complete message match). With the rules deliberately blind, the model was
shown the frozen sample six times and never mentioned it; it anchored on the
louder estimator finding each time. A deterministic `SENSOR_FROZEN` rule then
caught it in about 8 s, and the model, once pointed at it, explained it
correctly. For quiet faults the rule layer is the detector; the model is the
explainer. Runs 08 and 09 repeated the frozen fault on the IMU and the depth
sounder with a clean baseline: `SENSOR_FROZEN` in about 7 s each, no false
reports, three message types through the same detector. The model was less
steady: with the finding in its prompt it explained the DVL and IMU faults
correctly but, on depth, ignored or denied the finding in three of three
attempts. As an explainer it is 2 for 5 on single frozen sensors. Run 10 froze
the DVL and IMU together: the rules now collapse that into one `SENSORS_FROZEN`
finding pointing at a shared cause (power, bus, host), in about 7 s, and the
model reasoned its way to the same shared cause on its own. One unexplained
single-shot false positive on depth in that run led to a stricter detector
(every message in the window identical, at least five of them). Run 11 repeated
the frozen depth after four prompt changes (severity ordering, "frozen means
failed", frozen marked in every evidence line and in the topic list): the model
went from naming the frozen sensor 0 of 3 times to 3 of 3, though it still
aims its action at the estimator rather than the sensor driver. Run 12 repeated
that on a bench without the replay-loop defect and confirmed it (3 of 3 named,
1 of 3 with the sensor-side action). Its log also showed keyword retrieval
feeding the model irrelevant playbook entries on one shared word, so retrieval
now needs two shared keywords and the model's `playbook_match` is validated
against the entries it was shown. Run 13 reran the whole family with both
live: rules caught every fault in one snapshot; the model named the frozen
sensor 9 of 9 times on single sensors and gave the sensor-side action 8 of 9
(from 1 of 3), because the right playbook entry now reaches it first and it
copies the entry's fix. The same run explained the depth false positive: the
real altimeter holds one reading for up to 41 s over a flat floor (14 % of all
5-message windows in the 07/12 bag are identical), so a frozen depth payload is
indistinguishable from a stationary sub. Frozen is judged outright only on the
IMU and DVL. Run 14 added the cross-check that makes a stuck altimeter
detectable anyway: the DVL's vertical travel over the same 2 s window (its
`twist.linear.z`, already in the snapshot). A frozen depth payload counts only
when the DVL says the sub moved at least 5 cm vertically in that window, and
readings pinned at the altimeter's min or max range never count. Offline that
is 0 false fires on 439 windows of real data with 31 % of windows carrying
enough motion to judge; on the bench it reported 30 s and 69 s after injection
(the first window with a descent), held through the fault via a `watch` latch
that keeps the judgement until the reading changes, and cleared 20 s after the
real altimeter resumed. The honest limit stays: a sub holding depth gives the
rule nothing to check against, and it says nothing rather than guess. Details
and the next runs in `runs/`.

A bench note for anyone reproducing these: `ros2 bag play --loop
--start-offset N` restarts each loop at offset 0, not N, so a bag with a quiet
lead-in goes silent for that long every loop. Use a shell loop that re-runs
`ros2 bag play --start-offset N` instead.

## Quick start

```bash
git clone git@github.com:wuisabel-gif/barracuda-supervisor.git && cd barracuda-supervisor
python3 -m pip install -e .
python3 -m unittest -q
```

Against a running stack (the ROS container on the Jetson or the big PC):

```bash
barracuda-supervisor --container barracuda-barracuda-sim triage
```

```bash
barracuda-supervisor --container barracuda-barracuda-sim watch --interval 2 --confirm 2 --log runs/watch.jsonl
```

`watch` re-snapshots every `--interval` seconds and prints only when the
findings change, after `--confirm` consecutive snapshots agree (a single
snapshot of "no messages" is usually the probe, not the robot). Expect a
confirmed report about 9 s after a fault.

Save a snapshot to replay later or hand to a model:

```bash
barracuda-supervisor --container barracuda-barracuda-sim snapshot --out snap.json
```

```bash
barracuda-supervisor triage snap.json
```

With a local model (Ollama on the laptop):

```bash
barracuda-supervisor --container barracuda-barracuda-sim \
    --llm-url http://localhost:11434/v1 --llm-model qwen3:8b-instruct triage
```

Use a non-thinking model tag. Thinking variants return their answer in a
`reasoning` field and leave `content` empty, which shows up here as "model
returned no JSON object".

In `watch` the model answers on a background thread. The rules report prints
first and the next snapshot is taken on schedule; the explanation follows when
the model is done, tagged with the snapshot it explains. If a new report
arrives while the model is still answering, that report gets no explanation.

The rules also read the estimator's own log. Three or more `Skipping <input>
sample: <reason>` lines in the log tail raise `ESTIMATOR_SKIPPING` with the
reason and a hint (missing TF, missing frame_id, non-finite data, stalled IMU).
This is the case where every topic rate looks healthy and the estimate is
still dead-reckoning. A saturated altimeter is skipped on purpose and is not
reported. Not yet validated on the bench.

Recovery actions are listed with `barracuda-supervisor recover` and only ever
print the command unless `--execute` is given and the operator types `yes`.

## The playbook

`playbook/failures.md` is one `## title` per real incident with `Symptoms`,
`Cause`, `Fix` and `Source` bullets, symptoms first so a small model (or the
keyword matcher) can find an entry from what the operator sees. Add an entry
after every wet test. The triage rules carry keywords that pull the matching
entries into the report and into the model prompt.

## Running an agent against it

Give the cloud or local agent `AGENTS.md`, this README and SSH to the machine
that can see the ROS graph. Its first command is `barracuda-supervisor triage`.
Record every run in `runs/` with `runs/TEMPLATE.md`: what was asked, what it
ran, what it said, what was actually wrong, how long it took, and any rule it
broke. Those records are how we decide whether the agent is trustworthy and
whether a local model is good enough.

## Safety

The supervisor never publishes to `/barracuda/wrench`, `cmd_thrust`, any
thruster or PWM topic, the thruster enable service or the kill-switch path, and
the recovery whitelist is tested to contain none of them. A hardware kill
switch remains the safety interlock; this tool is for finding out what went
wrong faster, not for stopping the vehicle.

## License

MIT.
