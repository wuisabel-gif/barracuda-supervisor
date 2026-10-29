# Run: 2026-10-29_stale_depth_11_promptfix

Run 09 again (depth sounder frozen at 30 Hz), after the four prompt changes
that run suggested:

1. Findings ordered most severe first in the prompt.
2. System prompt: a `SENSOR_FROZEN` finding or a "payload frozen" evidence
   line means that sensor has failed regardless of rate; a critical finding
   outranks a warning.
3. Evidence lines in other findings describe a frozen sensor as
   "30.0 Hz, payload frozen" instead of a bare rate.
4. The prompt's topic list marks it "payload frozen (sensor failed)" too (a
   fourth leak the new test caught).

Bench as before, but note: it had been up for ten hours with three looping bag
replays. That matters below. Model `qwen3-vl:8b-instruct`, CPU inference, GPU
at 99 % with other members' jobs; one earlier attempt stalled past its window
and the run was restarted under `nohup`.

## Timeline (UTC)

| time | event |
| --- | --- |
| 18:06:17 | inject (frozen Range at 30 Hz, real replay SIGSTOPped) |
| 18:06:27 | rules: `SENSOR_FROZEN depth` + the bench warning, as in run 09 |
| 18:06:34 | model attempt 1 (65 s): "estimator is unhealthy due to a **frozen ping1d sensor** and a false health flag ... receiving stale depth data"; action: check the health flag and whether the estimator uses stale depth data. Names the fault; diagnosis still estimator-centred; no "check the depth driver". |
| 18:07:47 | attempt 2 (53 s): "local_odometry estimator is unhealthy due to a **frozen sensor (ping1d/range)**"; action: check estimator state and logs, do not restart DVL or IMU. Same shape. |
| 18:08:39 | **bench artefact**: the DVL and IMU replays reached the end of the bag and `--loop` restarted them at offset 0, where both topics are silent for 322 s. |
| 18:08:46 | attempt 3 (67 s): "DVL and IMU sensors are silent, and the depth sensor is frozen despite publishing at 30 Hz ... sensor failure or driver hang"; action: check the DVL driver (STAT T) and the IMU driver; if both hung, suspect power. **Correct for its snapshot.** |
| 18:10:01 | depth replay also looped to its silent stretch |
| 18:10:11 | cleanup triage: `SENSOR_SILENT depth` (that artefact), bench warning |

## Ground truth

- Injected fault: depth frozen. Uninjected but real at the time of attempt 3:
  DVL and IMU genuinely silent (replay loop lead-in).
- Rules: correct, ~7 s, as in run 09.
- Model, scored against what the snapshot actually contained:
  - Attempt 1: partial. Frozen depth named; action aimed at the estimator.
  - Attempt 2: partial. Same.
  - Attempt 3: correct, including the shared-cause step for two silent
    sensors. (Run 09's three attempts: ignored, passing mention, denied.)
- `playbook_match`: wrong in all three (slalom-drift entry twice, DVL-silent
  entry once). Unchanged by the prompt fixes; it needs code, not prose.

## Assessment

- **The prompt fixes helped.** 0 of 3 mentions of the frozen sensor in run 09
  became 3 of 3 here, two of them as the stated cause of the estimator's
  state. What the model still does not do is recommend the sensor-side action
  (check or restart the depth driver) when an estimator warning is also
  present; it treats the estimator as the thing to fix.
- **I nearly mis-scored attempt 3.** My per-attempt log kept only the model's
  fields, not the rule findings for the same snapshot, so "DVL and IMU are
  silent" looked like a hallucination until the replay logs showed the loop
  restart 11 s earlier. From now on every model attempt is logged with the
  full triage output it saw. Verdicts about a model need the evidence it had.
- **Bench defect, now understood.** `ros2 bag play --loop --start-offset 322`
  restarts at offset 0, not 322, so every loop has a 322 s stretch where the
  sensor topics are silent, and the three replays drift out of phase. Runs 01
  to 10 all fell inside the first loop; this run did not. The unexplained
  depth false positive in run 10 (08:01:47) is *not* explained by this (that
  replay's first restart was ~08:06). Fix for future benches: a shell loop
  that re-runs `ros2 bag play --start-offset 322` on exit, instead of
  `--loop`, so playback always covers the data window.

## Next

- Rebuild the bench with the shell-loop replay and rerun the frozen-depth
  model step once more to separate the prompt-fix effect from the artefact.
- Validate `playbook_match` in code: reject an entry whose named topic is
  live and unfrozen in the snapshot.
