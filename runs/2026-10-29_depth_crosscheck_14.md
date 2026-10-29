# Run: 2026-10-29_depth_crosscheck_14

Run 13 ended with "a stuck depth sounder is not detectable by payload on this
vehicle; it would need a cross-check against the DVL's vertical velocity". This
run builds that cross-check, validates it offline against the real bag, then
on the bench in three passes (14, 14b, 14c). Same bench as runs 12 and 13.
Scripts `~/sup_runs/run14*.sh`, logs `~/sup_runs/depth_crosscheck_14*.txt`.

## The rule

The DVL sample already in every snapshot carries `twist.linear.z`. Mean vz over
the 2 s sample window times 2 s is the vertical travel in that window
(`TopicState.travel_z`). A frozen altimeter payload is judged `SENSOR_FROZEN`
only when the DVL says the sub travelled at least 5 cm vertically in the same
window; otherwise it stays unjudged (`frozen: None`), as run 13 left it.
Readings pinned at `min_range` or `max_range` are saturation, never frozen.

## Offline, against the 07/12 bag (439 two-second windows from 322 s)

| threshold | windows with that much vertical travel | healthy-data false fires |
| --- | --- | --- |
| 3 cm | 189 (43 %) | 0 |
| **5 cm** | **138 (31 %)** | **0** |
| 10 cm | 81 (18 %) | 0 |

Vertical travel and altimeter change agree in magnitude with opposite sign
(descending shortens the range), e.g. (+0.37 m, -0.46 m), (-0.30 m, +0.23 m).
Before excluding saturation there were 27 false fires: every one of them with
the range sitting at `min_range` = 0.5 m, the sub hugging the floor (13 % of
all readings in this bag). So 5 cm, with saturation excluded.

## Bench

| pass | what | result |
| --- | --- | --- |
| 14 | 90 s healthy control under `watch --confirm 2`, then frozen depth for 150 s | Control: zero reports beyond the bench baseline. Fault: **reported 30 s after injection** with evidence "0.08 m of vertical travel in the same window, so the altimeter reading should have moved". Then **wrongly "cleared" 82 s later**: two still-sub snapshots in a row had no motion to judge against, so the finding dropped while the fault was still in. |
| 14b | same fault with a `watch` latch: once judged stuck, the altimeter stays frozen until its reading changes | **No report in 150 s.** Two single "change seen" lines, cause unrecoverable because the line did not say what changed. Direct check afterwards: the sample text is identical across snapshots and the rate formats to "30.0" each time, so neither the latch nor rate jitter was at fault. Most likely 150 s of replay with no 5 cm window. |
| 14c | 200 s fault, `watch` now keys findings with numbers stripped and prints the pending kinds | **Reported 69 s after injection** (first 5 cm window), via the latch on the confirming snapshot (0.01 m travel there). **Held through the remaining 136 s of fault**, no "cleared". **Cleared 20 s after the real altimeter resumed.** |

Also fixed from 14b's blindness: `watch` now compares findings by kind and
summary with measured numbers stripped (a "30.0 Hz" that jittered to "29.9 Hz"
would have stopped two snapshots from ever agreeing), and every "change seen"
line names the pending kinds.

## Bench readings in 14c that were not the fault, all absorbed by `--confirm 2`

- `ESTIMATOR_SILENT` confirmed at the very start and present throughout: the
  estimator was withholding output ("estimate age 9480559 s exceeds 0.500 s",
  self-heal recreating readers in a loop). A replay restart jumps the message
  stamps back eight minutes and the bench runs on wall clock, not `--clock`.
  Correct reading of that graph; not the supervisor's doing.
- One snapshot of `SENSORS_FROZEN` (depth plus another sensor) at 21:38:14,
  then `SENSOR_SILENT` twice at 21:38:23. The bag itself: at 323 s, right at
  the start of the data window, the real DVL and IMU each emit about 204
  identical messages (3.4 s), then the replay restart gap. The drivers do that
  at startup on the vehicle too, so a frozen reading in the first snapshot
  after bring-up is expected and the debounce is what handles it.

## Assessment

- A stuck altimeter is now detectable on this vehicle, with one honest limit:
  only once the sub has moved at least 5 cm vertically since it stuck. On the
  bench that was 30 s and 69 s; in a mission with a descent it is seconds; on a
  sub holding depth it is never, and the rule says nothing rather than
  guessing. Zero false fires on 439 windows of real data and 90 s of live
  control.
- The latch turns a flickering cross-check into a report that stays up until
  the sensor demonstrably recovers, and the evidence line says which case it is
  in.
- Run 14b is the lesson: a debounced watch that logs only "something changed"
  cannot be debugged after the fact. The pending kinds are in every line now.

## Next

- Real vehicle. A descent at the start of every run is the natural test of
  this rule.
- Bench: replay with `--clock` and `use_sim_time` so the estimator survives a
  loop restart; until then `ESTIMATOR_SILENT` after the first eight minutes is
  the bench, not a fault.
