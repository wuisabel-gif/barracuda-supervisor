# Run: 2026-10-29_stale_depth_12_shellloop

Run 11 repeated on a bench without the loop defect, to measure the prompt fixes
alone. The three bag replays now run under `while true; do ros2 bag play
--start-offset 322 --topics <t>; sleep 1; done` instead of `--loop`, so
playback always covers the data window and the replays stay in phase. Every
model attempt is logged with the full triage output it saw. Fault, model and
bench otherwise as in runs 09 and 11 (frozen `sensor_msgs/Range` at 30 Hz,
`qwen3-vl:8b-instruct` on CPU).

## Timeline (UTC)

| time | event |
| --- | --- |
| 18:22:12 | inject |
| 18:22:29 | rules: `SENSOR_FROZEN depth` (~7 s of detection after the 10 s wait) + the bench warning. IMU 56 Hz, DVL 56 Hz, depth "30.0 Hz, payload frozen". |
| 18:22:36 | model attempt 1 (84 s): frozen ping1d named as the cause; **action: "check the ping1d sensor's physical connection and driver configuration ... hardware or driver failure"**. First attempt in twelve runs to aim at the sensor driver on this fault. |
| 18:24:07 | attempt 2 (56 s): frozen ping1d named; action aimed at the estimator (check state and logs, whether it still uses the frozen data). |
| 18:25:10 | attempt 3 (72 s): frozen ping1d named; action aimed at `local_odometry` (dead or misreporting), then the estimator's reliance on the frozen sensor. |
| 18:26:22 | cleanup by PID; triage shows only the bench warning. No artefacts. |

## Ground truth

- Injected: depth frozen. Nothing else; the shell-loop replays kept IMU and
  DVL live throughout (48 to 58 Hz in every snapshot).
- Rules: correct, ~7 s, no false reports, clean after cleanup.
- Model: 3 of 3 name the fault (run 09: 0 of 3); 1 of 3 recommend the
  sensor-side action; 3 of 3 `playbook_match` wrong.

## What the full log showed

The keyword matcher attached three irrelevant playbook entries to the
`SENSOR_FROZEN` finding: "Phantom landmarks", "ZED depth reads ~25% short" and
"Sub stops dead after the gate", all on the single shared word "depth" (and
"dead"). The model's wrong `playbook_match` in attempt 1 was one of exactly
those. Retrieval noise becomes model noise.

## Changes made because of this run

- `playbook.match` now requires at least two shared keywords. The DVL-silent
  and router entries still match their findings (three hits each); the
  one-word accidents do not.
- `playbook_match` is validated in code: a value that is not the title of an
  entry the model was shown is moved to `playbook_match_rejected` and the
  field set to null. The model's prose is unchanged; the field stops lying.

## Assessment

- Prompt fixes, measured cleanly: the model now reliably *sees* a frozen
  sensor when the rule names it (3 of 3, from 0 of 3), and once in three it
  gives the right action. The remaining failure is a reasoning bias, not a
  reading one: given a sensor fault and an estimator warning, it prefers to fix
  the estimator. The rule's own one-line recommendation does not have that
  problem.
- Bench is sound now. Twelve runs in, the fastest useful loop remains: rule
  finds it in 7 to 9 s, operator reads one line, model paragraph optional.

## Next

- Rerun the frozen-sensor family once with the retrieval threshold and
  `playbook_match` validation live, to confirm the field goes null instead of
  wrong.
- Real vehicle.
