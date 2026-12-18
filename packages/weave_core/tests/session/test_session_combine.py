"""Combination, the shared decision log, and provider stops, on the local runner (no Docker)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from weave_core import session as session_module
from weave_core.adapters.scripted import ScriptedAdapter
from weave_core.decision_log import LOG_ENV, LOG_TARGET
from weave_core.integration import export_revision
from weave_core.session import Session, SessionError, SessionResult

from .conftest import LocalRunnerFactory, fake_image_info, git, make_config, trace_events

OWNED = {"alpha": ["alpha/**"], "beta": ["beta/**"]}


def _write(path: str, content: str = "x\n") -> dict[str, Any]:
    return {"write": {"path": path, "content": content}}


def _run(
    tmp_path: Path,
    env_dir: Path,
    programs: dict[str, list[Any]],
    factory: LocalRunnerFactory | None = None,
    **overrides: Any,
) -> SessionResult:
    config = make_config(tmp_path, env_dir, programs, **overrides)
    return Session(
        config, runner_factory=factory or LocalRunnerFactory(), image_info=fake_image_info
    ).run()


def _manifest(result: SessionResult) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(result.layout.manifest.read_text())
    return data


def test_owned_changes_are_combined_before_the_run_is_sealed(tmp_path: Path, env_dir: Path) -> None:
    programs = {"alpha": [_write("alpha/a.txt")], "beta": [_write("beta/b.txt")]}
    result = _run(tmp_path, env_dir, programs, owned_paths=OWNED)
    assert result.outcome == "completed"
    integration = _manifest(result)["integration"]
    assert integration["status"] == "combined" and integration["reason"] is None
    record = json.loads((result.layout.integration / "combination.json").read_text())
    assert record["revision"] == integration["revision"]
    assert record["order"] == ["alpha", "beta"]
    assert not (result.layout.integration / "combination.json").stat().st_mode & 0o222
    export_revision(result.layout.repo, integration["revision"], tmp_path / "out")
    assert (tmp_path / "out/alpha/a.txt").exists() and (tmp_path / "out/beta/b.txt").exists()
    assert _manifest(result)["synthetic"] is True


def test_out_of_bounds_edit_is_a_completed_run_with_a_failed_combination(
    tmp_path: Path, env_dir: Path
) -> None:
    programs = {"alpha": [_write("beta/a.txt")], "beta": [_write("beta/b.txt")]}
    result = _run(tmp_path, env_dir, programs, owned_paths=OWNED)
    assert result.outcome == "completed" and result.error is None
    integration = _manifest(result)["integration"]
    assert integration["status"] == "combination_failed" and integration["revision"] is None
    assert "beta/a.txt" in integration["reason"]


def test_an_agent_stopped_by_its_budget_is_still_combined(tmp_path: Path, env_dir: Path) -> None:
    programs = {
        "alpha": [_write("alpha/a.txt"), _write("alpha/b.txt"), {"sleep": 30}],
        "beta": [_write("beta/b.txt")],
    }
    result = _run(tmp_path, env_dir, programs, owned_paths=OWNED, per_agent={"tool_calls": 1})
    assert _manifest(result)["integration"]["status"] == "combined"
    alpha = _manifest(result)["agents"][0]
    assert alpha["termination_reason"] == "budget_exhausted"
    assert alpha["termination_detail"] == "agent:tool_calls"


def test_missing_final_snapshot_fails_the_combination(tmp_path: Path, env_dir: Path) -> None:
    programs = {"alpha": [{"run": "rm -rf .git"}], "beta": [_write("beta/b.txt")]}
    result = _run(tmp_path, env_dir, programs, owned_paths=OWNED, snapshot_interval_s=None)
    integration = _manifest(result)["integration"]
    assert result.outcome == "completed"
    assert integration["status"] == "combination_failed"
    assert integration["reason"] == "no final snapshot of: alpha"


def test_environment_failure_is_not_combined(tmp_path: Path, env_dir: Path) -> None:
    programs = {"alpha": [_write("alpha/a.txt")], "beta": [_write("beta/b.txt")]}
    factory = LocalRunnerFactory(refuse_for={"beta"})
    result = _run(tmp_path, env_dir, programs, factory, owned_paths=OWNED)
    assert result.outcome == "environment_failure"
    assert _manifest(result)["integration"]["status"] == "not_run"
    assert not result.layout.integration.exists()


def test_combiner_crash_is_an_environment_failure(
    tmp_path: Path, env_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(*_: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(session_module, "combine", crash)
    result = _run(tmp_path, env_dir, {"alpha": [], "beta": []}, owned_paths=OWNED)
    assert result.outcome == "environment_failure" and "disk full" in str(result.error)
    assert _manifest(result)["outcome"] == "environment_failure"
    assert "disk full" in _manifest(result)["integration"]["reason"]


def test_without_owned_paths_nothing_is_combined(tmp_path: Path, env_dir: Path) -> None:
    result = _run(tmp_path, env_dir, {"alpha": [_write("alpha/a.txt")]})
    assert _manifest(result)["integration"]["status"] == "not_run"


def test_owned_paths_must_name_every_agent(tmp_path: Path, env_dir: Path) -> None:
    with pytest.raises(SessionError, match="owned_paths"):
        _run(tmp_path, env_dir, {"alpha": []}, owned_paths=OWNED)
    assert not (tmp_path / "runs").exists()


def test_decision_log_is_shared_and_stored(tmp_path: Path, env_dir: Path) -> None:
    append = {"run": f'echo "from $(basename $(dirname $PWD))" >> "${LOG_ENV}"'}
    factory = LocalRunnerFactory()
    programs = {"alpha": [append], "beta": [append]}
    result = _run(tmp_path, env_dir, programs, factory, decision_log=True)
    lines = result.layout.decision_log.read_text().splitlines()
    assert sorted(lines) == ["from alpha", "from beta"]
    record = json.loads(result.layout.decision_log_record.read_text())
    assert record["rewrites_detected"] == 0 and record["append_only_enforced"] is False
    for runner in factory.by_agent().values():
        (mount,) = [m for m in runner.started[0].mounts if m.target == LOG_TARGET]
        assert not mount.read_only
        # A log file inside a forbidden root would be refused by the real runner.
        assert not any(root in mount.source.parents for root in runner.forbidden)
    # The log is not part of anyone's work.
    assert result.layout.agent("alpha").final_patch.read_text() == ""


def test_no_decision_log_unless_asked(tmp_path: Path, env_dir: Path) -> None:
    factory = LocalRunnerFactory()
    result = _run(tmp_path, env_dir, {"alpha": [{"run": f"echo [${LOG_ENV}]"}]}, factory)
    assert not result.layout.decision_log.exists()
    assert not result.layout.decision_log_record.exists()
    (spec,) = factory.by_agent()["alpha"].started
    assert LOG_ENV not in spec.env and all(m.target != LOG_TARGET for m in spec.mounts)
    outputs = [e for e in trace_events(result.layout.agent("alpha")) if e["kind"] == "tool_result"]
    assert outputs[0]["payload"]["stdout"] == "[]\n"


@pytest.mark.parametrize(
    ("stop", "exit_code", "reason", "detail"),
    [
        (
            {"detail": "max_budget_usd", "reason": "budget_exhausted"},
            1,
            "budget_exhausted",
            "provider:max_budget_usd",
        ),
        (
            {"detail": "max_turns", "reason": "budget_exhausted"},
            1,
            "budget_exhausted",
            "provider:max_turns",
        ),
        (
            {"detail": "rapid_refill_breaker", "reason": "error"},
            0,
            "error",
            "provider:rapid_refill_breaker",
        ),
        (None, 1, "error", None),
        (None, 0, "completed", None),
    ],
)
def test_provider_stop_becomes_the_termination_reason(
    tmp_path: Path,
    env_dir: Path,
    stop: dict[str, str] | None,
    exit_code: int,
    reason: str,
    detail: str | None,
) -> None:
    usage = {"usage": {"input_tokens": 1, "output_tokens": 1, "provider_stop": stop}}
    result = _run(tmp_path, env_dir, {"alpha": [usage, {"exit": exit_code}]})
    (agent,) = _manifest(result)["agents"]
    assert (agent["termination_reason"], agent["termination_detail"]) == (reason, detail)
    assert result.agents["alpha"].termination_detail == detail
    last = trace_events(result.layout.agent("alpha"))[-1]
    assert (last["payload"]["reason"], last["payload"]["detail"]) == (reason, detail)


class _Reporting(ScriptedAdapter):
    """Reports the cost a program puts in a usage step, as Claude Code does in its result."""

    def parse_line(self, line: str) -> Any:
        from dataclasses import replace

        return [
            replace(e, cost_usd=e.payload["cost_usd"], unavailable=())
            if "cost_usd" in e.payload
            else e
            for e in super().parse_line(line)
        ]

    def capabilities(self) -> Any:
        from weave_core.capabilities import Capability

        matrix = super().capabilities()
        ok = matrix.entries[Capability.HEADLESS_RUN]
        return matrix.model_copy(
            update={"entries": {**matrix.entries, Capability.COST_REPORTING: ok}}
        )


def test_provider_cap_is_named_even_if_the_harness_cap_is_passed_too(
    tmp_path: Path, env_dir: Path
) -> None:
    """The CLI overshoots its own cap by up to one call, which also passes the harness's."""
    stop = {"detail": "max_budget_usd", "reason": "budget_exhausted"}
    usage = {"input_tokens": 1, "output_tokens": 1, "cost_usd": 0.3, "provider_stop": stop}
    result = _run(
        tmp_path,
        env_dir,
        {"alpha": [{"usage": usage}, {"exit": 1}]},
        per_agent={"cost_usd": 0.25},
        adapters={"alpha": _Reporting()},
    )
    (agent,) = _manifest(result)["agents"]
    assert agent["termination_reason"] == "budget_exhausted"
    assert agent["termination_detail"] == "provider:max_budget_usd"


def test_git_history_keeps_every_final_snapshot(tmp_path: Path, env_dir: Path) -> None:
    programs = {"alpha": [_write("alpha/a.txt")], "beta": [_write("beta/b.txt")]}
    result = _run(tmp_path, env_dir, programs, owned_paths=OWNED)
    revision = _manifest(result)["integration"]["revision"]
    ref = git(f"--git-dir={result.layout.repo}", "rev-parse", "refs/integration/combined").strip()
    assert ref == revision
