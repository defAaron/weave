"""The analysis fixed in plan.md, written before any run. Reads stored files only.

  uv run weave-eval metrics --experiment payments-v1-speed-cost-01 --out metrics.json
  uv run python experiments/payments-v1-speed-cost-01/analyze.py metrics.json runs

Every ratio is Baseline B divided by Baseline A, from pairs of neighbouring runs. Below 1 means B
needs less. A pair counts only if both of its runs are valid and have the value.
"""

from __future__ import annotations

import itertools
import json
import math
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from weave_eval import stats

EXPERIMENT = "payments-v1-speed-cost-01"
PLANNED_PAIRS = 10
STALL_S = 10.0
"""A run is disturbed if the machine stood still for longer than this while its agents worked."""
BOOT: dict[str, Any] = {"resamples": 10_000, "seed": 20261229, "confidence": 0.95}
Row = Mapping[str, Any]
Pair = tuple[Row, Row]


@dataclass(frozen=True)
class Ratio:
    pairs: int
    value: float | None
    low: float | None
    high: float | None
    p: float | None

    def __str__(self) -> str:
        if self.value is None:
            return f"unavailable ({self.pairs} pairs)"
        interval = "none" if self.low is None else f"{self.low:.2f} to {self.high:.2f}"
        note = "; interval unreliable: under five pairs" if self.pairs < 5 else ""
        details = f"95% interval {interval}; p = {self.p:.3f}; {self.pairs} pairs{note}"
        return f"{self.value:.2f} ({details})"


def run_number(row: Row) -> int:
    match = re.fullmatch(rf"{EXPERIMENT}-(\d+)-baseline-[ab]", row["run_id"])
    if match is None:
        raise ValueError(f"{row['run_id']} is not a run of {EXPERIMENT}")
    return int(match[1])


def pairs_of(rows: Sequence[Row]) -> list[Pair]:
    """(A, B) for runs 1 and 2, 3 and 4, and so on, where both runs exist and are valid."""
    numbered = {run_number(r): r for r in rows}
    pairs = []
    for first in sorted(n for n in numbered if n % 2 == 1):
        couple = [numbered[n] for n in (first, first + 1) if n in numbered and numbered[n]["valid"]]
        by_config = {r["configuration"]: r for r in couple}
        if len(by_config) == 2:
            pairs.append((by_config["baseline-a"], by_config["baseline-b"]))
    return pairs


def sign_flip_p(logs: Sequence[float]) -> float:
    """Exact two-sided test: how often is the mean at least this far from 0 if signs are random?"""
    observed = abs(math.fsum(logs))
    flips = itertools.product((1, -1), repeat=len(logs))
    hits = sum(
        abs(math.fsum(s * v for s, v in zip(signs, logs, strict=True))) >= observed - 1e-12
        for signs in flips
    )
    return hits / 2 ** len(logs)


def ratio(pairs: Sequence[Pair], key: str) -> Ratio:
    """Geometric mean of B / A, with a percentile bootstrap over pairs."""
    logs = [math.log(b[key] / a[key]) for a, b in pairs if a[key] and b[key]]
    if not logs:
        return Ratio(0, None, None, None, None)
    interval = stats.mean_ci(logs, **BOOT)
    low, high = (None, None) if interval is None else map(math.exp, interval)
    return Ratio(len(logs), math.exp(stats.mean(logs)), low, high, sign_flip_p(logs))


def disturbed(row: Row, runs_dir: Path, samples: Sequence[Row]) -> bool:
    manifest = json.loads((runs_dir / row["run_id"] / "run.json").read_text(encoding="utf-8"))
    start = datetime.fromisoformat(manifest["started_at"])
    end = start + timedelta(seconds=row["agent_wall_clock_s"] or 0)
    # A sample is written after the stall it reports, so look a little past the end.
    return any(
        s["stall_s"] > STALL_S
        and start <= datetime.fromisoformat(s["at"]) <= end + timedelta(seconds=s["stall_s"] + 5)
        for s in samples
    )


def report(metrics: Mapping[str, Any], runs_dir: Path) -> str:
    rows: list[Row] = [r for r in metrics["per_run"] if r["run_id"].startswith(f"{EXPERIMENT}-")]
    if len(rows) != len(metrics["per_run"]):
        raise ValueError("the metrics file contains runs of another experiment, such as the pilot")
    log = runs_dir / "_machine" / f"{EXPERIMENT}.jsonl"
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    samples = [r for r in map(json.loads, lines) if r["kind"] == "sample"]
    bad = {r["run_id"] for r in rows if disturbed(r, runs_dir, samples)}
    pairs = pairs_of(rows)

    def only(keep: Callable[[Row], bool]) -> list[Pair]:
        return [(a, b) for a, b in pairs if keep(a) and keep(b)]

    out = [f"# {EXPERIMENT}", ""]
    if len(pairs) < PLANNED_PAIRS:
        out += [f"**Incomplete:** {len(pairs)} of {PLANNED_PAIRS} planned pairs.", ""]
    if not samples:
        out += ["**No machine log:** disturbed runs could not be found.", ""]
    out += [
        f"- **Primary, agent wall-clock time, B / A:** {ratio(pairs, 'agent_wall_clock_s')}",
        f"- **Secondary, cost, B / A:** {ratio(pairs, 'cost_usd')}",
        "",
        "Checks of the primary measure (they do not replace it):",
        "",
    ]
    for name, chosen in (
        ("without disturbed runs", only(lambda r: r["run_id"] not in bad)),
        ("without capped runs", only(lambda r: not r["capped"])),
        ("only pairs where both succeeded", only(lambda r: r["success"] is True)),
        ("A ran first", [(a, b) for a, b in pairs if run_number(a) < run_number(b)]),
        ("B ran first", [(a, b) for a, b in pairs if run_number(a) > run_number(b)]),
    ):
        out.append(f"- {name}: {ratio(chosen, 'agent_wall_clock_s')}")
    out += ["", "Success. **This task is too easy to compare success; do not compare these.**", ""]
    for config in ("baseline-a", "baseline-b"):
        valid = [r for r in rows if r["configuration"] == config and r["valid"]]
        out.append(f"- {config}: {sum(r['success'] is True for r in valid)} of {len(valid)} valid")
    out += ["", "| Run | Valid | Success | Capped | Disturbed | Agent time, s | Cost, USD |"]
    out.append("|---|---|---|---|---|---:|---:|")
    for r in sorted(rows, key=run_number):
        time, cost = r["agent_wall_clock_s"], r["cost_usd"]
        cells = [
            r["run_id"].removeprefix(f"{EXPERIMENT}-"),
            *(
                {True: "yes", False: "no", None: "unknown"}[v]
                for v in (r["valid"], r["success"], r["capped"], r["run_id"] in bad)
            ),
            "unavailable" if time is None else f"{time:.0f}",
            "unavailable" if cost is None else f"{cost:.4f}",
        ]
        out.append(f"| {' | '.join(cells)} |")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    sys.stdout.write(report(data, Path(sys.argv[2])))
