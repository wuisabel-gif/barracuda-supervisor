# Run: 2026-10-29_frozen_family_13

The whole frozen-sensor family again (DVL, IMU, depth, then DVL and IMU
together), with the two changes from run 12 live: playbook retrieval needs two
shared keywords, and the model's `playbook_match` is validated against the
entries it was shown. Same bench as run 12 (shell-loop replays of the 07/12
bag, `barracuda_description` and the estimator up, `ROS_DOMAIN_ID=7`), same
model (`qwen3-vl:8b-instruct`, CPU, 43 to 58 s per answer), three model
attempts per fault with the full triage logged beside each. Script
`~/sup_runs/run13.sh`, log `~/sup_runs/frozen_family_13.txt` on the big PC.

## Results

| fault | rules | model named it | sensor-side action | `playbook_match` |
| --- | --- | --- | --- | --- |
| DVL frozen 60 Hz | `SENSOR_FROZEN dvl`, 10 s | 3 of 3 | 2 of 3 ("restart the DVL driver") | 2 right, 1 rejected |
| IMU frozen 50 Hz | `SENSOR_FROZEN imu`, 10 s | 3 of 3 | 3 of 3 ("treat the IMU as dead and restart its driver") | 3 right |
| depth frozen 30 Hz | `SENSOR_FROZEN depth`, 10 s | 3 of 3 | 3 of 3 | 3 right |
| DVL + IMU frozen | `SENSORS_FROZEN imu, dvl`, 10 s | 2 of 3 (see below) | 2 of 3 named power or bus | 1 rejected, 2 wrong but shown |

"Right" means the entry "Sensor topic alive at full rate but every value
frozen". Timings are inject to printed finding, including the 10 s the script
waits before the first snapshot; the detector itself is the 4 s window plus
probe time, as in runs 06 to 12.

## What changed against run 12

- **Sensor-side action went from 1 of 3 to 8 of 9 on single frozen sensors.**
  Not from a prompt change. With the one-word accidents gone, the first
  candidate the model sees is the frozen-sensor entry and its Fix line ("treat
  the sensor as dead, restart the driver, confirm the payload changes"), and
  the model copies it. Retrieval quality is action quality for this model.
- **Validation works, and shows its ceiling.** It nulled an invented or
  unshown title twice. It also *rejected* a correct choice once because the
  model dropped the "(injected 09/24)" suffix (DVL+IMU attempt 2), and
  *accepted* a wrong choice twice because that entry was legitimately among
  the candidates (DVL+IMU attempts 1 and 3 picked "DVL topic silent", which
  shares "power" and "bring-up" with the two-sensor finding). Title matching
  now ignores a trailing parenthetical and canonicalises the spelling; the
  wrong-but-shown case is the model's judgement and stays visible as such.

## Depth false positive, finally explained

DVL phase, attempt 3: `SENSORS_FROZEN: dvl, depth` with only the DVL injected,
the same shape as the "unexplained" single shot in run 10. The depth replay had
restarted at offset 322 a few seconds earlier, so I read the bag itself:

```text
first 8 s after offset 322: 292 msgs, every one 1.676
longest identical run in bag: 1237 msgs (~41 s)
5-message windows fully identical: 1659 of 12079 (14 %)
```

The real ping1d holds one reading for tens of seconds whenever the sub sits
over a flat floor. A frozen `Range` is indistinguishable from a stationary
vehicle, so a payload-frozen rule on depth will fire on healthy data about one
window in seven. Run 10's "never repeats more than two readings" was measured
on a moving stretch and was wrong.

Fix: frozen is judged only on sensors whose live payload is noisy
(`FROZEN_CHECK` = IMU, DVL). The depth sample is still collected and shown to
the model; its `frozen` flag is `None`. Live check after deploying (13b,
21:12 UTC): frozen depth injected, rules report only the bench warning, snapshot
shows `hz 30.0, frozen None` with the sample intact; clean after cleanup. The
consequence is stated plainly: a frozen depth sounder is not detectable by
payload on this vehicle. It would need the estimator's own cross-check (depth
against the DVL's vertical velocity) or the driver's status field.

## Bench artefacts seen, none in the results table

- Two cleanup triages read `SENSOR_SILENT` (IMU at 21:03, DVL at 21:10). Both
  coincided with that topic's `ros2 bag play` reaching the end of the bag and
  the shell loop restarting it; a few seconds of silence while the new player
  opens the database. One-shot `triage` has no debounce; `watch --confirm 2`
  would not have reported either.
- DVL+IMU attempt 1 saw IMU, DVL and the estimator all silent while the
  injectors were measured live at 60 and 50 Hz. A single probe miss, as in run
  02; the next two snapshots were right. The model followed its snapshot
  faithfully, which is the correct behaviour for an explainer.

## Assessment

- Rules: every injected fault, every phase, in one snapshot. Zero false
  reports after the depth gate; before it, one real false positive with a real
  cause that is now understood.
- Model: on single frozen sensors it is now a reliable explainer (9 of 9 named,
  8 of 9 with the sensor-side action) when retrieval hands it the right entry.
  On the two-sensor case it reasons to the shared cause (2 of 3) but still
  prefers the DVL-silent playbook entry over the frozen one. It is still 45 to
  60 s behind the rule that already printed the answer.
- The frozen family is done on the bench. Nothing further here changes the
  picture; a real fault on the vehicle would.

## Next

- Real vehicle.
- Optional: a depth cross-check rule (range vs DVL vertical velocity) if a
  stuck altimeter ever happens for real; not before.
