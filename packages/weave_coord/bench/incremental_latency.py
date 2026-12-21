"""Latency of incremental code-graph updates on the payments-v1 starting repo.

Copies ``environments/payments-v1/repo`` (that directory only: never the environment's hidden/,
reference/ or mutants/) into a temporary git repository, builds the graph, then makes N one-file
edits across different files, committing each. The timed section of an update is
``changed_paths`` plus ``IncrementalIndexer.update``; the check against a full rebuild and the
commit run outside it.

    uv run python packages/weave_coord/bench/incremental_latency.py [--edits 20] [--json out.json]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from weave_coord.intel.extract import extract
from weave_coord.intel.graph import CodeGraph
from weave_coord.intel.incremental import IncrementalIndexer, changed_paths
from weave_coord.intel.ownership import Ownership
from weave_coord.intel.paths import check_tree
from weave_eval.env.manifest import load_manifest

REPO_ROOT = Path(__file__).resolve().parents[3]
ENV_DIR = REPO_ROOT / "environments" / "payments-v1"
BUDGET_P95_S = 2.0
PHASES = ("git", "extract", "apply", "total")


@dataclass
class Sample:
    edit: int
    file: str
    kind: str
    extracted: int
    full_rebuild: bool
    equivalent: bool
    git: float
    extract: float
    apply: float
    total: float


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "bench",
        "GIT_AUTHOR_EMAIL": "bench@example.invalid",
        "GIT_COMMITTER_NAME": "bench",
        "GIT_COMMITTER_EMAIL": "bench@example.invalid",
    }
    out = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=env
    )
    return out.stdout.strip()


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _targets(repo: Path, count: int) -> list[str]:
    """Distinct non-test source files, spread across the packages."""
    files = sorted(
        p.relative_to(repo).as_posix()
        for p in repo.rglob("*.ts")
        if "node_modules" not in p.parts and "/src/" in p.as_posix()
    )
    by_package: dict[str, list[str]] = {}
    for f in files:
        by_package.setdefault(f.split("/src/")[0], []).append(f)
    spread: list[str] = []
    while len(spread) < len(files):
        for group in by_package.values():
            if group:
                spread.append(group.pop(0))
    return [spread[i % len(spread)] for i in range(count)]


def _edit(repo: Path, rel: str, i: int) -> str:
    """Append an exported function, or change the parameter type of one appended earlier."""
    path = repo / rel
    text = path.read_text()
    m = re.search(r"export function weaveBench(\d+)\(x: number\): number \{ return x; \}", text)
    if m:
        new = f"export function weaveBench{m.group(1)}(x: string): number {{ return x.length; }}"
        path.write_text(text.replace(m.group(0), new))
        return "change parameter type"
    path.write_text(text + f"\nexport function weaveBench{i}(x: number): number {{ return x; }}\n")
    return "append exported function"


def _percentile(xs: list[float], q: float) -> float:
    """Nearest-rank percentile."""
    s = sorted(xs)
    return s[max(0, math.ceil(q * len(s)) - 1)]


def run(edits: int) -> dict[str, object]:
    source = check_tree(ENV_DIR / "repo")
    ownership = Ownership.from_manifest(load_manifest(ENV_DIR))
    with tempfile.TemporaryDirectory(prefix="weave-bench-") as tmp:
        repo = Path(tmp) / "repo"
        shutil.copytree(source, repo, symlinks=True)
        _git(repo, "init", "-q", "-b", "main")
        head = _commit(repo, "start")

        indexer = IncrementalIndexer(repo, ownership)
        t0 = time.perf_counter()
        indexer.build(head)
        build_s = time.perf_counter() - t0

        # Edit each file twice in a row from the second half on: first append, then change type.
        half = (edits + 1) // 2
        order = _targets(repo, half)
        plan = [(order[i // 2], i) for i in range(edits)] if edits > 1 else [(order[0], 0)]
        samples: list[Sample] = []
        for n, (rel, i) in enumerate(plan):
            kind = _edit(repo, rel, i)
            new = _commit(repo, f"edit {n}")
            start = time.perf_counter()
            changes = changed_paths(repo, indexer.revision, new)
            result = indexer.update(changes, revision=new)
            wall = time.perf_counter() - start
            equivalent = indexer.graph.equivalent(
                CodeGraph.from_index(extract(repo, revision=new), ownership)
            )
            t = result.timings
            samples.append(
                Sample(
                    edit=n,
                    file=rel,
                    kind=kind,
                    extracted=len(result.extracted),
                    full_rebuild=result.full_rebuild,
                    equivalent=equivalent,
                    git=t.git,
                    extract=t.extract,
                    apply=t.apply,
                    total=wall,
                )
            )
    summary = {
        phase: {
            "median": statistics.median(getattr(s, phase) for s in samples),
            "p95": _percentile([getattr(s, phase) for s in samples], 0.95),
            "max": max(getattr(s, phase) for s in samples),
        }
        for phase in PHASES
    }
    machine = f"{platform.platform()} {platform.machine()}, Python {platform.python_version()}"
    node = subprocess.run(["node", "--version"], capture_output=True, text=True, check=False)
    return {
        "date": time.strftime("%Y-%m-%d"),
        "machine": machine,
        "node": node.stdout.strip(),
        "edits": edits,
        "initial_build_s": build_s,
        "summary": summary,
        "budget_p95_s": BUDGET_P95_S,
        "within_budget": summary["total"]["p95"] <= BUDGET_P95_S,
        "all_equivalent": all(s.equivalent for s in samples),
        "samples": [asdict(s) for s in samples],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--edits", type=int, default=20)
    parser.add_argument("--json", type=Path, help="also write the full report here")
    args = parser.parse_args(argv)
    report = run(args.edits)
    for s in report["samples"]:  # type: ignore[attr-defined]
        print(
            f"{s['edit']:>3} {s['file']:<48} {s['kind']:<24} files={s['extracted']:<3}"
            f" total={s['total']:.3f}s extract={s['extract']:.3f}s"
            f" equivalent={s['equivalent']} full={s['full_rebuild']}"
        )
    print(f"\n{report['machine']}, node {report['node']}, {report['date']}")
    print(f"initial build: {report['initial_build_s']:.3f}s")
    print(f"{'phase':<8} {'median':>8} {'p95':>8} {'max':>8}")
    for phase, v in report["summary"].items():  # type: ignore[attr-defined]
        print(f"{phase:<8} {v['median']:>8.3f} {v['p95']:>8.3f} {v['max']:>8.3f}")
    print(
        f"p95 total vs budget {BUDGET_P95_S}s: "
        f"{'within' if report['within_budget'] else 'OVER'}; "
        f"all equivalent to a full rebuild: {report['all_equivalent']}"
    )
    if args.json:
        args.json.write_text(json.dumps(report, indent=2) + "\n")
    return 0 if report["all_equivalent"] else 1


if __name__ == "__main__":
    sys.exit(main())
