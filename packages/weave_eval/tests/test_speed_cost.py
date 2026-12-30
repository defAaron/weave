"""The speed and cost experiment's own files: settings, analysis, and machine check. No model."""

from __future__ import annotations

import importlib.util
import json
import math
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from weave_eval.experiment import check_approval, load_experiment

EXPERIMENT_DIR = Path(__file__).resolve().parents[3] / "experiments" / "payments-v1-speed-cost-01"
START = datetime(2026, 1, 1, tzinfo=UTC)


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"speed_{name}", EXPERIMENT_DIR / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


analyze = _load("analyze")
machine = _load("machine")


def test_settings_are_as_planned() -> None:
    loaded = load_experiment(EXPERIMENT_DIR / "speed-cost.yaml")
    d = loaded.definition
    assert loaded.manifest.frozen and loaded.manifest.version == "0.3.0"
    couples = list(zip(d.runs[::2], d.runs[1::2], strict=True))
    a_first, b_first = ("baseline-a", "baseline-b"), ("baseline-b", "baseline-a")
    assert couples == [a_first, b_first] * 5
    assert not d.budget.shares_ceiling_with
    # Room for the last run to pass its cap by the most one call can cost, per agent.
    assert d.budget.ceiling_usd is not None and d.budget.ceiling_usd + 3 * 0.08 <= 5


def test_a_copy_without_approval_is_refused(tmp_path: Path) -> None:
    """On a copy, because the committed file may be approved later."""
    data = yaml.safe_load((EXPERIMENT_DIR / "speed-cost.yaml").read_text())
    data["environment"]["path"] = str((EXPERIMENT_DIR / data["environment"]["path"]).resolve())
    data["approval"] = {"approved_ceiling_usd": None, "approved_by": None, "date": None}
    copy = tmp_path / "speed-cost.yaml"
    copy.write_text(yaml.safe_dump(data, sort_keys=False))
    assert any("not approved" in p for p in check_approval(load_experiment(copy)))


def _row(number: int, config: str, seconds: float, cost: float, **changes: Any) -> dict[str, Any]:
    return {
        "run_id": f"payments-v1-speed-cost-01-{number:02d}-{config}",
        "configuration": config,
        "valid": True,
        "success": True,
        "capped": False,
        "agent_wall_clock_s": seconds,
        "cost_usd": cost,
        **changes,
    }


def _rows(pairs: int, seconds_b: float = 300.0) -> list[dict[str, Any]]:
    rows = []
    for k in range(pairs):
        a, b = (1, 2) if k % 2 == 0 else (2, 1)
        rows.append(_row(2 * k + a, "baseline-a", 600.0 + k, 0.10))
        rows.append(_row(2 * k + b, "baseline-b", seconds_b + k, 0.12))
    return rows


def _store(runs: Path, rows: list[dict[str, Any]]) -> None:
    for r in rows:
        (runs / r["run_id"]).mkdir(parents=True)
        started = START + timedelta(hours=analyze.run_number(r))
        (runs / r["run_id"] / "run.json").write_text(
            json.dumps({"started_at": started.isoformat()})
        )


def test_ratio_is_b_over_a_with_an_exact_test() -> None:
    result = analyze.ratio(analyze.pairs_of(_rows(10)), "agent_wall_clock_s")
    assert result.pairs == 10 and result.value == pytest.approx(0.5, abs=0.01)
    assert result.low <= result.value <= result.high < 1
    assert result.p == 2 / 1024  # all ten pairs point the same way
    assert analyze.sign_flip_p([1.0, -1.0]) == 1.0
    assert analyze.sign_flip_p([math.log(2)] * 3) == 0.25


def test_an_invalid_run_drops_its_whole_pair() -> None:
    rows = _rows(3)
    rows[0]["valid"] = False
    pairs = analyze.pairs_of(rows)
    assert [analyze.run_number(a) for a, _ in pairs] == [4, 5]


def test_report_finds_disturbed_runs_and_warns_about_success(tmp_path: Path) -> None:
    rows = _rows(10)
    _store(tmp_path, rows)
    log = tmp_path / "_machine" / "payments-v1-speed-cost-01.jsonl"
    log.parent.mkdir()
    times = {3: 100, 6: 5000}  # during run 3's agents; long after run 6's
    log.write_text(
        "".join(
            json.dumps(
                {
                    "at": (START + timedelta(hours=h, seconds=s)).isoformat(),
                    "kind": "sample",
                    "stall_s": 30.0,
                }
            )
            + "\n"
            for h, s in times.items()
        )
    )
    text = analyze.report({"per_run": rows}, tmp_path)
    assert "Incomplete" not in text and "do not compare these" in text
    assert "without disturbed runs: 0.50" in text and "9 pairs" in text
    assert [line.split(" | ")[4] for line in text.splitlines() if "-baseline-" in line].count(
        "yes"
    ) == 1


def test_pilot_runs_are_refused(tmp_path: Path) -> None:
    rows = _rows(1)
    rows.append({**rows[0], "run_id": "payments-v1-pilot-01-01-baseline-a"})
    with pytest.raises(ValueError, match="another experiment"):
        analyze.report({"per_run": rows}, tmp_path)


QUIET: dict[str, Any] = {
    "idle_percent": 90.0,
    "free_memory_percent": 50.0,
    "on_mains": True,
    "low_power_mode": False,
    "backup_running": False,
    "containers": ["other-1"],
}


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({}, None),
        ({"idle_percent": 40.0}, "processor idle"),
        ({"idle_percent": None}, "processor idle"),
        ({"free_memory_percent": 10.0}, "free memory"),
        ({"on_mains": False}, "mains"),
        ({"low_power_mode": True}, "low power"),
        ({"backup_running": True}, "backup"),
        ({"containers": None}, "Docker"),
        ({"containers": []}, "other containers changed"),
    ],
)
def test_what_counts_as_quiet(change: dict[str, Any], problem: str | None) -> None:
    found = machine.problems({**QUIET, **change}, ["other-1"])
    assert found == [] if problem is None else (len(found) == 1 and problem in found[0])


def test_scripts_parse() -> None:
    subprocess.run(["bash", "-n", str(EXPERIMENT_DIR / "run.sh")], check=True)
