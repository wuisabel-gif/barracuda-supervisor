# Known failures and what fixed them

One entry per real incident. Symptoms first so a small model can match on
them. Sources are Notion session logs and repo history. Add to this after every
wet test.

## Estimator drifts during slalom weave crossings (up to 62 m)
- Symptoms: position error grows while the sub thrashes across a bar; bar-2
  line-up dies at the 20 s stall watchdog; gate mapped fine earlier.
- Cause: XY unobservability during aggressive crossing, not a wrong factor.
- Fix: open. Levers untried: cap MPPI wrench near waypoints, widen slalom
  pre-point tolerance 0.4 to 0.6, map bars only under 4 m, shorter hops.
- Source: Big-PC Sim Run Directive; issue #133.

## Sub runs shallower than commanded on gate to slalom stretch
- Symptoms: ground-truth z about -0.13 while commanded about -0.5.
- Cause: unexamined. Candidates: buoyancy feedforward, Z limit mismatch.
- Fix: open. See PR #117 (buoyancy feedforward) and issue #131.

## MPPI commands 44 N in Z against a 30 N allocator cap; heave correlation -0.86
- Symptoms (07/14 bag): vertical command saturates; measured heave anti-
  correlated with command.
- Cause: likely an inverted or overwhelmed vertical thruster; limits also
  disagree across controller, allocator, and tuning doc.
- Fix: bench-test each thruster via `cmd_thrust` first (issue #130), then
  reconcile limits (issue #131). Do not tune feedforward before that.

## Phantom landmarks tens of meters out; gate crash (07/12)
- Symptoms: a 22 m "red_pipe"; ~18 landmarks for ~4 objects; sub steers into
  a gate leg.
- Cause: thin pipes let ZED sample background depth through the box; no
  range gate; class assumed one instance.
- Fix: ingest range gate 6 m (`landmark_max_range_m`), same-class association
  0.75 m, per-class instance caps (gate 2, red 3, white 6). Merged.
- Source: Big-PC Sim Run Directive (landmark ID system); PRs #88, #101.

## ZED depth reads ~25% short underwater
- Symptoms: lifted landmark ranges consistently short; knobs inflated to hide it.
- Cause: ZED is air-calibrated; refraction.
- Fix: run the calibration protocol (PR #92, merged, not yet executed);
  down-weight ZED depth until then. Issue #90.

## Fast DDS readers wedge permanently in the sim container
- Symptoms: matched subscription, zero delivery, forever, under image load.
- Cause: Fast DDS against Isaac's cross-distro publisher.
- Fix: CycloneDDS in the container (`rmw_cyclonedds_cpp`,
  `CYCLONEDDS_URI=file:///root/cyclonedds.xml`). Do not revert.
- Side effect: `ros2 node list` and `ros2 param get|set` fault ("empty node
  name"). Use topic commands; arm via `set_parameters` service.

## Isaac Sim boot poisoned by Warp CUDA errors
- Symptoms: hundreds of "Warp CUDA error" lines, black streaming viewport,
  `nvstPushStreamData timeout`.
- Cause: accumulates with Stop/Play cycles and long idle Play.
- Fix: cannot recover; `pkill -9 -x kit` and fresh boot. Check
  `grep -c "Warp CUDA error" /tmp/isaac_e2e.log` is 0 before every session.

## Jetson disk 100% full
- Symptoms: builds and bag recording fail oddly; container restarts fail.
- Cause: accumulated bags and build artifacts.
- Fix: freed 42 GB on 07/14; still worth watching. Check `df -h` before any
  write.

## Router unreachable from its own Wi-Fi even though DHCP worked (09/23)
- Symptoms: laptop gets a 192.168.8.x lease from the router; ping and SSH to
  192.168.8.2 hang; ARP resolves.
- Cause: WARP in Include mode routes 192.168.8.0/24 into the makerspace
  tunnel; with the tunnel down, traffic is blackholed. WARP is Always On and
  reconnects by itself.
- Fix: `warp-cli disconnect` before touching a router; reconnect after.

## cloudflared runs but Cloudflare rejects it: "Invalid tunnel secret" (09/23)
- Symptoms: router log shows connection then
  `Register tunnel error ... Invalid tunnel secret`; dashboard shows Down.
- Cause: token on the router does not match the tunnel's secret. Two fresh
  tokens rejected in a row with the other tunnel Healthy points at the tunnel
  object itself.
- Fix: re-copy from a reloaded tunnel page; if still rejected, recreate the
  tunnel (new one first, move the CIDR route, then delete the old). The
  deploy script now prints the router's token hash and tunnel ID so this is
  visible before redeploying.

## DVL topic silent while the estimator still subscribes (injected 09/24)
- Symptoms: `/barracuda/dvl/odometry` shows no messages; `ros2 topic info -v`
  reports Publisher count 0 with the estimator subscribed; other sensors may or
  may not be live.
- Cause (demo): the publishing process was paused (SIGSTOP); shows as STAT `T`
  in `ps`. On the vehicle the equivalent is a hung or dead DVL driver node.
- Fix: resume or restart the DVL driver (approved-action list); if IMU is also
  silent, suspect power or the whole sensor bring-up, not the DVL.
- Diagnosed in 1:39 by process state, not by topic rates. Keep a second live
  sensor in the demo so a DVL fault is distinguishable from everything-off.

## Isaac: no sensor publishers, "No rigid body link found under /World" (09/24)
- Symptoms: `/clock` flows but IMU/DVL/altimeter/camera have no publishers; the
  streaming client's Stage panel shows only `World` and `Environment`; viewport black.
- Cause: the scene never opened; kit is running the default empty stage. The
  positional USD path on the launch command line was not honored.
- Fix: File > Open the scene in the streaming client (path in README), wait for the
  robot and course prims to appear, then Play. Do not chase the DVL or the estimator;
  nothing exists to publish.

## Isaac: DVL silent for the first seconds after Play while other sensors flow (09/24)
- Symptoms: IMU/altimeter/camera publishing, DVL publisher present, 0 Hz in a short
  window right after Play.
- Cause: DVL starts late relative to the other sensors after a physics restart.
- Fix: none; wait 10 s and re-measure before declaring a DVL fault.

## Sub stops dead after the gate; health green; planner silent (sim, 09/24)
- Symptoms: ground truth frozen to many decimals, wrench 0.0, both health
  flags true, `/clock` and sensors still ticking, last planner line is a
  slalom placeholder, `target_pose` equals the current estimate at 5 Hz.
- Cause: the gate style spins left the heading about -74 deg from the course;
  the slalom weave is live-relative and waits for a pipe detection it cannot
  get from that heading. Zero wrench in a gravity-off, high-damping sim is a
  perfectly still vehicle.
- Fix: none live. Planner needs a re-orient step between gate and slalom, or
  a slalom yaw-search. Do not read "mission complete" as a slalom attempt.
- Tell it apart from a paused sim: check `/clock` first. Paused sim: 0 Hz.
  Hold: 60 Hz with wrench 0 and target == estimate.

## ros2 CLI returns nothing: daemon wedged (`!rclpy.ok()`), 10/29
- Symptoms: `ros2 topic list` prints nothing and exits 1 (or 141), stderr shows
  `xmlrpc.client.Fault ... RuntimeError: !rclpy.ok()`; `ros2 topic hz` and
  `ros2 topic echo` on known topics still work; publishers are fine.
- Cause: the `ros2 daemon` that `topic list` / `node list` / `topic info`
  consult holds an rclpy context that has been shut down; every daemon-backed
  query fails. Seen after many short-lived `ros2 topic hz` processes were killed
  by `timeout` in quick succession.
- Fix: `ros2 daemon stop; ros2 daemon start`, or bypass it with
  `ros2 topic list --no-daemon --spin-time 2` (the supervisor does this). Do
  not read an empty `topic list` as a dead stack until a `--no-daemon` list
  also comes back empty.
- Source: barracuda-supervisor run 06 setup, big PC, 2026-10-29.

## Sensor topic alive at full rate but every value frozen (injected 10/29)
- Symptoms: `ros2 topic hz` on the sensor looks normal; `ros2 topic echo` shows
  the same body message after message (only the header stamp moves). The
  estimator keeps consuming it and its estimate stops reacting to motion.
  Rate-based checks say healthy. The supervisor reports `SENSOR_FROZEN`.
- Cause (demo): a publisher republishing one captured DVL odometry message at
  60 Hz while the real source was paused. On the vehicle the equivalent is a
  driver that keeps publishing its last reading after the device stopped
  answering, or a sensor stuck on a cached value.
- Fix: treat the sensor as dead even though the topic is alive; restart the
  driver (approved-action list) and confirm the payload changes again. Never
  judge a sensor by rate alone.
- Source: barracuda-supervisor runs 06 and 07, big PC, 2026-10-29. Six attempts
  by a local 8B model with the frozen sample in its prompt did not notice; the
  deterministic rule did, in under 10 s.
  Run 13: the rule applies outright to the IMU and DVL only. The ping1d
  legitimately repeats one reading for tens of seconds over a flat floor, so a
  frozen depth payload alone is not a fault signal. Run 14: depth is judged
  frozen only when the DVL reports at least 5 cm of vertical travel in the same
  window (0 false fires on the 07/12 bag), and `watch` holds that judgement
  until the reading changes. Expect the report on the next descent, not while
  holding depth. Both drivers also emit ~3 s of identical messages at startup;
  the first snapshot after bring-up may read frozen once, the debounce clears it.
