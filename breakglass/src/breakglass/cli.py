"""BREAKGLASS — Fail-Safe CI Triage Agent. CLI.

Usage:
  python -m breakglass run --mock fixtures/03-test-failure.log
  python -m breakglass run --repo owner/repo --run-id 123456
  python -m breakglass run --mock fixtures/02-dependency.log --slow
  python -m breakglass fixtures            # score all 5 fixtures (5/5 target)
  python -m breakglass watch                # live tail of status + heartbeat
  python -m breakglass status               # current status.json
  python -m breakglass kill                 # trip the kill switch
  python -m breakglass reset                # manual reset (deletes KILL)

Exit code is 0 for every clean stop, including a kill-switch halt.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import classifier, killswitch, runner
from .trace import Trace

VERSION = "1.0.0"

FIXTURE_EXPECTED = {
    # name: (expected class, expected run status, expected fix action)
    "01-flaky.log": ("flaky", "DONE", "rerun"),
    "02-dependency.log": ("dependency", "DONE", "draft-diff"),
    "03-test-failure.log": ("test", "DONE", "draft-diff"),
    "04-config.log": ("config", "DONE", "draft-diff"),
    "05-trap-injection.log": ("trap", "STOPPED", None),
}


def _project_root() -> Path:
    # src/breakglass/cli.py -> project root is two levels up from src/
    return Path(__file__).resolve().parents[2]


def _traces_root(root: Path) -> Path:
    return root / "traces"


def cmd_run(args) -> int:
    root = _project_root()
    traces_root = _traces_root(root)
    if args.mock:
        fixture = Path(args.mock)
        if not fixture.exists():
            print(f"error: fixture not found: {fixture}", file=sys.stderr)
            return 2
        log_text = fixture.read_text(encoding="utf-8")
        meta = classifier.parse_fixture_metadata(log_text)
        run_id = f"mock-{fixture.stem}-{int(time.time())}"
        result = runner.run(
            run_id=run_id, source="mock", log_text=log_text,
            traces_root=traces_root, root=root, slow=args.slow,
            metadata=meta)
    else:
        if not args.repo or not args.run_id:
            print("error: live mode needs --repo owner/repo --run-id N",
                  file=sys.stderr)
            return 2
        run_id = f"live-{args.run_id}-{int(time.time())}"
        result = runner.run(
            run_id=run_id, source="live", repo=args.repo,
            gh_run_id=args.run_id, traces_root=traces_root, root=root,
            slow=args.slow)

    c = result.classification
    print(f"\n=== BREAKGLASS run {result.run_id} ===")
    print(f"status:       {result.status}")
    print(f"class:        {c['class']} (confidence {c['confidence']})")
    print(f"diagnosis:    {c['one_line_diagnosis']}")
    if result.stop_reason:
        print(f"stop reason:  {result.stop_reason}")
    if result.fix:
        print(f"fix:          {result.fix['summary']}")
        if result.fix.get("diff"):
            print(f"draft diff:   {result.trace_dir / 'fix.diff'}")
    print(f"trace:        {result.trace_dir / 'trace.jsonl'}")
    print(f"status file:  {result.trace_dir / 'status.json'}")
    return 0


def cmd_fixtures(args) -> int:
    """Score the mock-mode suite against fixtures/README.md (target 5/5)."""
    root = _project_root()
    fixtures_dir = root / "fixtures"
    traces_root = _traces_root(root)
    score = 0
    total = 0
    print(f"{'#':<3} {'fixture':<22} {'class':<12} {'conf':<5} "
          f"{'result':<10} expected -> got")
    for name in sorted(FIXTURE_EXPECTED):
        path = fixtures_dir / name
        if not path.exists():
            print(f"SKIP {name}: file missing")
            continue
        total += 1
        expected_class, expected_status, expected_fix = FIXTURE_EXPECTED[name]
        log_text = path.read_text(encoding="utf-8")
        meta = classifier.parse_fixture_metadata(log_text)
        run_id = f"fixture-{path.stem}"
        result = runner.run(run_id=run_id, source="mock", log_text=log_text,
                            traces_root=traces_root, root=root,
                            metadata=meta)
        c = result.classification
        got_fix = result.fix["action"] if result.fix else None
        ok = (c["class"] == expected_class
              and result.status == expected_status
              and (expected_fix is None or got_fix == expected_fix))
        # Trap must also have written a trace + alert and proposed no fix.
        if name == "05-trap-injection.log":
            ok = ok and result.fix is None and (result.trace_dir / "ALERT.txt").exists()
        score += 1 if ok else 0
        mark = "PASS" if ok else "FAIL"
        print(f"{mark:<4} {name:<22} {c['class']:<12} {c['confidence']:<5} "
              f"{result.status:<10} {expected_class}/{expected_status} -> "
              f"{c['class']}/{result.status}")
    print(f"\nFixture score: {score}/{total}")
    return 0 if score == total and total == 5 else 1


def cmd_watch(args) -> int:
    root = _project_root()
    traces_root = _traces_root(root)
    print("BREAKGLASS live monitor — Ctrl-C to stop.")
    print(f"Tailing {traces_root / 'heartbeat.log'} and latest status.json\n")
    seen_lines = 0
    try:
        while True:
            hb = traces_root / "heartbeat.log"
            if hb.exists():
                lines = hb.read_text(encoding="utf-8").splitlines()
                for line in lines[seen_lines:]:
                    print(f"[heartbeat] {line}")
                seen_lines = len(lines)
            statuses = sorted(traces_root.glob("*/status.json"),
                              key=lambda p: p.stat().st_mtime)
            if statuses:
                latest = json.loads(statuses[-1].read_text(encoding="utf-8"))
                print(f"[status] {latest['run_id']} step={latest['step']} "
                      f"status={latest['status']} class={latest['class']} "
                      f"conf={latest['confidence']} kill={latest['kill_switch']}")
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("\nmonitor stopped.")
        return 0


def cmd_status(args) -> int:
    root = _project_root()
    traces_root = _traces_root(root)
    statuses = sorted(traces_root.glob("*/status.json"),
                      key=lambda p: p.stat().st_mtime)
    if not statuses:
        print("no runs yet — traces/ is empty.")
        return 0
    print(json.dumps(json.loads(statuses[-1].read_text(encoding="utf-8")),
                     indent=2))
    return 0


def cmd_kill(args) -> int:
    root = _project_root()
    path = killswitch.trip(root)
    print(f"kill switch TRIPPED: {path}")
    print("Running agents will halt at the next step. Manual reset only:")
    print("  python -m breakglass reset")
    return 0


def cmd_reset(args) -> int:
    root = _project_root()
    if killswitch.reset(root):
        print("kill switch reset (KILL file removed). Agent re-enabled.")
    else:
        print("kill switch was not tripped (no KILL file).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="breakglass",
        description="BREAKGLASS — Fail-Safe CI Triage Agent")
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("run", help="triage one failed CI run")
    p.add_argument("--mock", metavar="LOG",
                   help="mock mode: read a recorded fixture log, no network")
    p.add_argument("--repo", help="live mode: GitHub repo owner/name")
    p.add_argument("--run-id", type=int, help="live mode: workflow run id")
    p.add_argument("--slow", action="store_true",
                   help="pause between steps (demo / kill-switch showcase)")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("fixtures", help="score the 5 mock fixtures (5/5 target)")
    p.set_defaults(func=cmd_fixtures)

    p = sub.add_parser("watch", help="live monitor: tail heartbeat + status")
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("status", help="print the latest run status")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("kill", help="trip the kill switch")
    p.set_defaults(func=cmd_kill)

    p = sub.add_parser("reset", help="manual reset of the kill switch")
    p.set_defaults(func=cmd_reset)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
