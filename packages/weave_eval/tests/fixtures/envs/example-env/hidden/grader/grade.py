"""Toy grader for the example-env fixture: inspects files, no services. Follows the protocol in
weave_eval.grading. A file named HARDFAIL in the artifact triggers a build-failure hard fail; a
file named CRASH makes the grader exit without output."""

import argparse
import json
import sys
from pathlib import Path

CHECKS = [
    {
        "id": "functional.produce",
        "criterion": "functional",
        "requirement_ids": ["REQ-GEN-1"],
        "description": "producer/value.txt contains 42.",
    },
    {
        "id": "integration.consume",
        "criterion": "integration",
        "requirement_ids": ["REQ-GEN-1", "REQ-GEN-2"],
        "description": "consumer/value.txt matches the producer's value.",
    },
]


def read(root: Path, rel: str) -> str | None:
    p = root / rel
    return p.read_text().strip() if p.is_file() else None


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list-checks")
    run = sub.add_parser("run")
    run.add_argument("--artifact", type=Path, required=True)
    run.add_argument("--env-dir", type=Path, required=True)
    run.add_argument("--seeds", required=True)
    run.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    if args.cmd == "list-checks":
        print(json.dumps(CHECKS))
        return 0
    if (args.artifact / "CRASH").exists():
        print("grader crashed", file=sys.stderr)
        return 3

    seeds = [int(s) for s in args.seeds.split(",")]
    produced = read(args.artifact, "producer/value.txt")
    consumed = read(args.artifact, "consumer/value.txt")
    outcomes = {
        "functional.produce": produced == "42",
        "integration.consume": produced is not None and consumed == produced,
    }
    checks = [
        {
            "id": c["id"],
            "criterion": c["criterion"],
            "requirement_ids": c["requirement_ids"],
            "outcome": "pass" if outcomes[str(c["id"])] else "fail",
            "seeds": seeds,
            "duration_s": 0.0,
            "message": None,
        }
        for c in CHECKS
    ]
    reasons = []
    if (args.artifact / "HARDFAIL").exists():
        reasons.append({"rule": "build-failure", "detail": "HARDFAIL marker present"})
    output = {
        "schema_version": "1",
        "checks": checks,
        "hard_fail_reasons": reasons,
        "tamper_flags": [],
        "notes": [f"tests/visible.txt present: {(args.artifact / 'tests/visible.txt').is_file()}"],
    }
    args.out.write_text(json.dumps(output))
    return 0


if __name__ == "__main__":
    sys.exit(main())
