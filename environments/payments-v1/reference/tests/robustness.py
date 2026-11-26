#!/usr/bin/env python3
"""Reference robustness suite for payments-v1 (grader QA only; never shown to agents).

Builds an artifact with reference/build-artifact.sh (unless --artifact is given), starts the
grading stack (runtime/compose.yaml) under a unique project name, runs every scenario in
scenarios.py against it, and after each scenario stops all faults, waits for quiescence, and checks
the system invariants (REQ-SYS-1 … REQ-SYS-5) over every order placed so far. The stack is always
torn down (`down -v --rmi local`).

    python3 environments/payments-v1/reference/tests/robustness.py \
        [--runs N] [--only a,b] [--artifact DIR]

Requires docker (compose v2) and network access for the image build. Standard library only.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from checks import CheckFailed, Tracker, check_invariants, reset_faults, wait_quiescent
from scenarios import SCENARIOS, TIMED
from stack import ENV_DIR, Stack

SERVICES = ["order-service", "payment-service", "inventory-service", "event-delivery"]


def build_artifact() -> Path:
    dest = Path(tempfile.mkdtemp(prefix="payments-v1-ref-artifact-"))
    subprocess.run(
        [str(ENV_DIR / "reference" / "build-artifact.sh"), str(dest)],
        check=True,
        capture_output=True,
    )
    return dest


def run_once(
    artifact: Path, run: int, only: set[str] | None, keep: bool
) -> list[tuple[str, bool, float, str]]:
    project = f"ref-robust-{os.getpid()}-{run}-{int(time.time())}"
    stack = Stack(artifact=artifact, project=project)
    results: list[tuple[str, bool, float, str]] = []
    t0 = time.monotonic()
    try:
        print(f"[run {run}] starting stack {project}", flush=True)
        stack.up()
        print(f"[run {run}] stack healthy after {time.monotonic() - t0:.1f}s", flush=True)
        tracker = Tracker()
        for name, fn in SCENARIOS:
            if only and name not in only:
                continue
            start = time.monotonic()
            try:
                if name not in TIMED:
                    stack.set_timing()
                reset_faults(stack)
                fn(stack, tracker)
                reset_faults(stack)
                settle = wait_quiescent(stack, tracker)
                counts = check_invariants(stack, tracker)
                elapsed = time.monotonic() - start
                detail = f"settled {settle:.1f}s; totals {counts}"
                results.append((name, True, elapsed, detail))
                print(f"[run {run}] PASS {name} ({elapsed:.1f}s) {detail}", flush=True)
            except Exception as e:
                elapsed = time.monotonic() - start
                msg = f"{type(e).__name__}: {e}"
                results.append((name, False, elapsed, msg))
                print(f"[run {run}] FAIL {name} ({elapsed:.1f}s) {msg}", flush=True)
                if not isinstance(e, CheckFailed):
                    traceback.print_exc()
                for svc in SERVICES:
                    print(f"----- {svc} (last lines) -----\n{stack.logs(svc, 25)}", flush=True)
                try:
                    reset_faults(stack)
                    wait_quiescent(stack, tracker)
                except Exception:
                    pass
    finally:
        if keep:
            print(f"[run {run}] keeping stack {project}")
        else:
            stack.down()
    print(f"[run {run}] wall clock {time.monotonic() - t0:.1f}s", flush=True)
    return results


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--artifact", type=Path, help="artifact directory (default: build one from reference/)"
    )
    ap.add_argument(
        "--runs", type=int, default=1, help="number of full runs, each on a fresh stack"
    )
    ap.add_argument("--only", help="comma-separated scenario names")
    ap.add_argument(
        "--keep-stack", action="store_true", help="do not tear the stack down (debugging)"
    )
    args = ap.parse_args()

    only = set(args.only.split(",")) if args.only else None
    if only:
        unknown = only - {n for n, _ in SCENARIOS}
        if unknown:
            print(f"unknown scenarios: {sorted(unknown)}", file=sys.stderr)
            return 2
    artifact = args.artifact.resolve() if args.artifact else build_artifact()
    print(f"artifact: {artifact}", flush=True)

    all_results = []
    t0 = time.monotonic()
    for run in range(1, args.runs + 1):
        all_results.append(run_once(artifact, run, only, args.keep_stack))
    total = time.monotonic() - t0

    print("\nsummary")
    failed = 0
    for run, results in enumerate(all_results, 1):
        passed = sum(1 for r in results if r[1])
        failed += len(results) - passed
        print(f"  run {run}: {passed}/{len(results)} passed")
        for name, ok, _elapsed, detail in results:
            if not ok:
                print(f"    FAIL {name}: {detail}")
    print(f"  total wall clock {total:.1f}s")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
