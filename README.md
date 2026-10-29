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
| Snapshot of topic rates, health flags, logs, disk | `supervisor/snapshot.py` | works, read-only |
| Deterministic triage: link down, sensors off, one sensor silent, estimator silent, health false, disk full | `supervisor/rules.py` | works, tested |
| Playbook of real failures, matched by symptoms | `playbook/failures.md`, `supervisor/playbook.py` | 14 entries from the 2026 season |
| Optional model backend (OpenAI-compatible: Ollama or hosted) | `supervisor/llm.py` | works, off by default |
| Recovery whitelist, dry-run by default, typed yes to execute | `supervisor/recovery.py` | 3 actions, no actuator paths |
| Rules for a coding agent operating this | `AGENTS.md` | ported from the first live run |

Not yet: retrieval over bags, a benchmark of the local model against the
cloud agent, onboard deployment.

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
barracuda-supervisor --container barracuda-barracuda-sim watch --interval 10 --log runs/watch.jsonl
```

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
