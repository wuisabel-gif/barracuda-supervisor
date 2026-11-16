"""barracuda-supervisor: snapshot, triage, watch, recover."""
from __future__ import annotations

import argparse
import json
import re
import os
import sys
import threading
import time
from pathlib import Path

from . import playbook as pb
from . import recovery
from .llm import OpenAICompatible
from .rules import triage
from .snapshot import Runner, Snapshot, collect, latch_frozen_depth

DEFAULT_PLAYBOOK = Path(__file__).resolve().parents[1] / "playbook" / "failures.md"


def finding_key(f) -> str:
    """What `watch` compares between snapshots. Measured numbers in a summary ("30.0 Hz")
    jitter from snapshot to snapshot and would stop two snapshots from ever agreeing."""
    return f.kind + ":" + re.sub(r"\d+(\.\d+)?", "#", f.summary)


class ChangeConfirmer:
    """Report a new finding set only after `confirm` consecutive snapshots agree.

    One snapshot of "no messages" is usually the probe missing a publisher
    during discovery (run 02 flapped SENSORS_OFF three times on a live IMU);
    two in a row is a fault.
    """

    def __init__(self, confirm: int = 2) -> None:
        self.confirm = max(1, confirm)
        self.reported = None
        self.pending, self.seen = None, 0

    def offer(self, kinds) -> str:
        if kinds == self.reported:
            self.pending, self.seen = None, 0
            return "unchanged"
        self.seen = self.seen + 1 if kinds == self.pending else 1
        self.pending = kinds
        if self.seen >= self.confirm:
            self.reported, self.pending, self.seen = kinds, None, 0
            return "report"
        return f"change seen {self.seen}/{self.confirm}, waiting to confirm"


class ModelWorker:
    """Runs one model question at a time on a background thread.

    The local model took 46-59 s per answer in runs 04-05. Asked inline, `watch`
    would sit blind for that long right after a fault, which is when the next
    snapshot matters most. One slot, no queue: an explanation of a finding set
    that has already changed is not worth waiting for.
    """

    def __init__(self) -> None:
        self._thread = None

    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def submit(self, job) -> bool:
        if self.busy():
            return False
        self._thread = threading.Thread(target=job, daemon=True)
        self._thread.start()
        return True

    def join(self, timeout=None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)


def _ask_model(snap: Snapshot, findings: list, matched: list, args) -> None:
    model = OpenAICompatible(args.llm_url, args.llm_model, os.environ.get(args.api_key_env))
    t0 = time.monotonic()
    try:
        answer = model.diagnose(snap, findings, matched)
    except Exception as exc:  # a model failure must never take the watcher down with it
        answer = {"error": f"{type(exc).__name__}: {exc}"}
    # one print call so a background answer cannot interleave with a rules report;
    # the snapshot time says which report it explains
    print(f"-- model {args.llm_model}, {time.monotonic() - t0:.1f} s, for snapshot {snap.time} --\n"
          + json.dumps(answer, indent=2), flush=True)


def _report(snap: Snapshot, args, worker: ModelWorker = None) -> list:
    """Print the rules report now. With `worker` the model answers later, off this thread."""
    findings = triage(snap)
    entries = pb.load(args.playbook) if Path(args.playbook).exists() else []
    print(f"== {snap.time} {snap.host} ==")
    for f in findings:
        print(f)
        for e in pb.match(f, entries):
            print(f"    playbook: {e.title}")
            if "Fix" in e.fields:
                print(f"      fix last time: {e.fields['Fix']}")
    sys.stdout.flush()   # watch runs for hours under nohup; a lost buffer is a lost run record
    if args.llm_url:
        matched = [e for f in findings for e in pb.match(f, entries)]
        if worker is None:
            _ask_model(snap, findings, matched, args)
        elif not worker.submit(lambda: _ask_model(snap, findings, matched, args)):
            print("-- model still answering the previous report; no explanation for this one --", flush=True)
    return findings


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="barracuda-supervisor", description=__doc__)
    p.add_argument("--container", help="docker container running the ROS stack (default: local shell)")
    p.add_argument("--playbook", default=str(DEFAULT_PLAYBOOK))
    p.add_argument("--llm-url", help="OpenAI-compatible base URL, e.g. http://localhost:11434/v1")
    p.add_argument("--llm-model", default="qwen3:8b-instruct")
    p.add_argument("--api-key-env", default="SUPERVISOR_API_KEY")
    p.add_argument("--hz-window", type=int, default=4,
                   help="seconds each rate probe listens; 3 occasionally missed a live 60 Hz publisher")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("snapshot", help="take one snapshot and print it as JSON")
    s.add_argument("--out", help="write JSON here instead of stdout")

    t = sub.add_parser("triage", help="run the rules (and playbook, and model) on a snapshot")
    t.add_argument("snapshot", nargs="?", help="snapshot JSON file; omit to take a live one")

    w = sub.add_parser("watch", help="re-snapshot every N seconds, print when findings change")
    w.add_argument("--interval", type=float, default=5.0)
    w.add_argument("--confirm", type=int, default=2,
                   help="report a change only after it is seen in this many consecutive snapshots "
                        "(a single-snapshot blip is usually a probe miss, not a fault)")
    w.add_argument("--log", help="append each report here")

    r = sub.add_parser("recover", help="show (or with --execute, run) a whitelisted action")
    r.add_argument("action", nargs="?", help=f"one of {sorted(recovery.ACTIONS)}")
    r.add_argument("--pid")
    r.add_argument("--execute", action="store_true")

    args = p.parse_args(argv)
    runner = Runner(args.container)

    if args.cmd == "snapshot":
        text = collect(runner, hz_window_s=args.hz_window).to_json()
        if args.out:
            Path(args.out).write_text(text)
            print(f"wrote {args.out}")
        else:
            print(text)
        return 0

    if args.cmd == "triage":
        snap = (Snapshot.from_json(Path(args.snapshot).read_text()) if args.snapshot
                else collect(runner, hz_window_s=args.hz_window))
        findings = _report(snap, args)
        return 0 if all(f.kind == "HEALTHY" for f in findings) else 1

    if args.cmd == "watch":
        confirmer = ChangeConfirmer(args.confirm)
        worker = ModelWorker()
        held = None
        while True:
            snap = collect(runner, hz_window_s=args.hz_window)
            held = latch_frozen_depth(snap, held)
            kinds = tuple(sorted(finding_key(f) for f in triage(snap)))
            verdict = confirmer.offer(kinds)
            if verdict == "report":
                _report(snap, args, worker)
                if args.log:
                    with open(args.log, "a") as fh:
                        fh.write(snap.to_json(indent=None) + "\n")
            else:
                print(f"{snap.time} {verdict}: {' '.join(k.split(':')[0] for k in kinds) or 'HEALTHY'}", file=sys.stderr)
            time.sleep(args.interval)

    if args.cmd == "recover":
        if not args.action:
            for a in recovery.ACTIONS.values():
                print(f"{a.name:26s} [{a.risk:6s}] {a.description}")
            return 0
        kwargs = {k: v for k, v in (("container", args.container), ("pid", args.pid)) if v}
        try:
            print(recovery.run(args.action, execute=args.execute, **kwargs))
        except (KeyError, ValueError) as exc:
            print(exc, file=sys.stderr)
            return 2
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
