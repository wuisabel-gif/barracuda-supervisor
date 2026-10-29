"""barracuda-supervisor: snapshot, triage, watch, recover."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from . import playbook as pb
from . import recovery
from .llm import OpenAICompatible
from .rules import triage
from .snapshot import Runner, Snapshot, collect

DEFAULT_PLAYBOOK = Path(__file__).resolve().parents[1] / "playbook" / "failures.md"


def _report(snap: Snapshot, args) -> list:
    findings = triage(snap)
    entries = pb.load(args.playbook) if Path(args.playbook).exists() else []
    print(f"== {snap.time} {snap.host} ==")
    for f in findings:
        print(f)
        for e in pb.match(f, entries):
            print(f"    playbook: {e.title}")
            if "Fix" in e.fields:
                print(f"      fix last time: {e.fields['Fix']}")
    if args.llm_url:
        model = OpenAICompatible(args.llm_url, args.llm_model, os.environ.get(args.api_key_env))
        matched = [e for f in findings for e in pb.match(f, entries)]
        print("-- model --")
        print(json.dumps(model.diagnose(snap, findings, matched), indent=2))
    return findings


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="barracuda-supervisor", description=__doc__)
    p.add_argument("--container", help="docker container running the ROS stack (default: local shell)")
    p.add_argument("--playbook", default=str(DEFAULT_PLAYBOOK))
    p.add_argument("--llm-url", help="OpenAI-compatible base URL, e.g. http://localhost:11434/v1")
    p.add_argument("--llm-model", default="qwen3:8b-instruct")
    p.add_argument("--api-key-env", default="SUPERVISOR_API_KEY")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("snapshot", help="take one snapshot and print it as JSON")
    s.add_argument("--out", help="write JSON here instead of stdout")

    t = sub.add_parser("triage", help="run the rules (and playbook, and model) on a snapshot")
    t.add_argument("snapshot", nargs="?", help="snapshot JSON file; omit to take a live one")

    w = sub.add_parser("watch", help="re-snapshot every N seconds, print when findings change")
    w.add_argument("--interval", type=float, default=10.0)
    w.add_argument("--log", help="append each report here")

    r = sub.add_parser("recover", help="show (or with --execute, run) a whitelisted action")
    r.add_argument("action", nargs="?", help=f"one of {sorted(recovery.ACTIONS)}")
    r.add_argument("--pid")
    r.add_argument("--execute", action="store_true")

    args = p.parse_args(argv)
    runner = Runner(args.container)

    if args.cmd == "snapshot":
        text = collect(runner).to_json()
        if args.out:
            Path(args.out).write_text(text)
            print(f"wrote {args.out}")
        else:
            print(text)
        return 0

    if args.cmd == "triage":
        snap = Snapshot.from_json(Path(args.snapshot).read_text()) if args.snapshot else collect(runner)
        findings = _report(snap, args)
        return 0 if all(f.kind == "HEALTHY" for f in findings) else 1

    if args.cmd == "watch":
        last = None
        while True:
            snap = collect(runner)
            kinds = tuple(sorted(f.kind + ":" + f.summary for f in triage(snap)))
            if kinds != last:
                _report(snap, args)
                if args.log:
                    with open(args.log, "a") as fh:
                        fh.write(snap.to_json() + "\n")
                last = kinds
            else:
                print(f"{snap.time} unchanged", file=sys.stderr)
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
