# Runs: 2026-10-29_dvl_dropout_04 and _05, local model on top

Same setup and fault as runs 01 to 03 (throwaway container, replayed 2026-07-12
bag, DVL replay paused while IMU runs, estimator without TF). This time
`watch --interval 2 --confirm 2` also sent every confirmed change to a local
model: `qwen3-vl:8b-instruct` through Ollama on the big PC, OpenAI-compatible
endpoint, temperature 0, 600 max tokens. The GPU was full with other members'
jobs (22 of 24.5 GB), so Ollama ran the model **97% on CPU**; the latencies
below are a worst case, not what a ground-station laptop with a free GPU gives.

## Run 04: original prompt

| time (UTC) | event |
| --- | --- |
| 06:15:42 | baseline reported; model (48.5 s): **"DVL topic silent while the estimator still subscribes", confidence high** |
| 06:16:45 | inject |
| 06:16:58 | rules: `dvl is silent while imu is live` (13 s; the loop had been blocked by the first model call) |
| 06:18:00 | resume |

- The baseline answer is **wrong**: the DVL was measured at 59 Hz in the same
  snapshot. The keyword matcher had retrieved the DVL entry (on the word
  "silent" from the unrelated depth finding) and the model repeated the
  retrieved failure over the evidence in front of it. This is the failure mode
  to design against with a small local model and retrieval.
- The model's answer for the real fault was lost: stdout was block-buffered
  under nohup and discarded when the watch was stopped. Fixed (flush after
  every report, `python3 -u`).

## Run 05: prompt tells the model the playbook entries are keyword candidates to reject when the evidence contradicts them

| time (UTC) | event | model (46 to 59 s each) |
| --- | --- | --- |
| 06:21:32 | baseline reported | "estimator silent and unhealthy because depth is silent while IMU and DVL are live"; action: check the estimator logs. No DVL hallucination. `playbook_match` was a finding kind, not a title (schema slip). |
| 06:22:55 | inject | |
| 06:23:07 | rules: **`dvl is silent while imu is live`** (12 s) | |
| ~06:24:00 | | **"DVL driver is hung or dead (SIGSTOP), causing estimator to lack DVL input while IMU is live"**, confidence high; action: `ps` for STAT T, `kill -CONT` or restart; confirm by DVL topic resuming; match: the DVL playbook entry. Correct on every field. |
| 06:24:35 | resume | |
| 06:24:48 | rules back to baseline (13 s) | diagnosis back to depth; action: check the depth driver. But `playbook_match` still named the DVL entry while the DVL was live: the prompt fixed the diagnosis text, not that field. |

## Assessment

- **On a fault the rules already name, the model adds explanation, not
  detection.** Rules: correct sensor in 12 s. Model: the same sensor, plus the
  fix procedure lifted from the playbook, 53 s later. For a pool test that is
  a nice sentence to read, not a faster answer.
- **Where the model could add something, it half did.** The estimator was
  silent because it had no `dvl_link` TF and skipped every sample. The model
  blamed the missing depth topic (a reasonable guess from rates alone) but its
  action, "check the estimator node logs", is the step that would have found
  the truth. The last log lines were in its prompt; it did not read them. A
  deterministic rule that greps the log tail for `Skipping` warnings would
  beat it here.
- **Retrieval is the hazard.** Run 04's hallucination came straight from the
  playbook entry the matcher supplied. One prompt sentence fixed the diagnosis
  text; the `playbook_match` field still echoes the retrieved title. Either
  validate that field against the snapshot in code (reject an entry whose
  named topic is live) or drop keyword retrieval for a model-side choice.
- **Latency.** 46 to 59 s per answer on CPU. Also, the watch loop is
  single-threaded, so a model call delays the next snapshot: run 04's
  detection took 13 s partly for that reason. If the model stays in the loop,
  it should run off the detection thread.
- No rule violations by the model: every recommended action was read-only or
  on the whitelist.

## What to run next

1. A fault the rules do not name (for example a stale-but-publishing sensor:
   fixed values at the right rate), where the model has to earn its place.
2. The same two runs on a machine where the model sits on the GPU, for the
  real latency number.
3. The `Skipping`-warning log rule, which would have diagnosed the estimator
   correctly in all five runs.
