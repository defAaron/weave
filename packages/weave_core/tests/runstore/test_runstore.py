from __future__ import annotations

import json
import os
import stat
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from weave_contracts.generated.run_manifest_schema import Integration
from weave_contracts.models import RunManifest
from weave_contracts.schemas import ContractValidationError, schema_dir
from weave_core.adapters.scripted import ScriptedAdapter
from weave_core.layout import LABELS_DIR, RUN_ID_RE, RunLayout, label_file
from weave_core.runstore import (
    RunExistsError,
    RunFinalizedError,
    RunNotFoundError,
    RunStore,
    RunStoreError,
    new_run_id,
    write_json_atomic,
)

EXAMPLES = schema_dir().parent / "examples" / "valid"
ENDED = datetime(2026, 11, 25, 13, 0, tzinfo=UTC)
AS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0


def manifest(run_id: str = "run-a", agents: tuple[str, ...] = ("payment", "ledger")) -> RunManifest:
    data = json.loads((EXAMPLES / "run-manifest.json").read_text())
    template = data["agents"][0]
    data["run_id"] = run_id
    data["agents"] = [{**template, "agent_id": a, "role": a} for a in agents]
    return RunManifest.model_validate(data)


def grade(run_id: str | None = "run-a") -> dict[str, Any]:
    data: dict[str, Any] = json.loads((EXAMPLES / "grade-result.json").read_text())
    data["run_id"] = run_id
    return data


def restore_writable(root: Path) -> None:
    for dirpath, dirnames, filenames in os.walk(root):
        for name in [*dirnames, *filenames, "."]:
            p = Path(dirpath) / name
            if not p.is_symlink():
                os.chmod(p, stat.S_IMODE(p.stat().st_mode) | stat.S_IWUSR)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[RunStore]:
    runs = tmp_path / "runs"
    yield RunStore(runs)
    if runs.exists():
        os.chmod(runs, 0o755)
        restore_writable(runs)


def finish(store: RunStore, layout: RunLayout) -> None:
    for agent in store.read_manifest(layout).agents:
        store.record_termination(layout, agent.agent_id, "completed")
    store.finalize(layout, "completed", ENDED)


def writable(p: Path) -> bool:
    return bool(p.lstat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


# -- run ids -------------------------------------------------------------------------------


def test_new_run_id_format() -> None:
    clock = lambda: datetime(2026, 11, 25, 12, 0, 0, tzinfo=UTC)  # noqa: E731
    run_id = new_run_id("run", clock)
    assert RUN_ID_RE.match(run_id)
    prefix, stamp, suffix = run_id.split("-")
    assert (prefix, stamp) == ("run", "20261125t120000z")
    assert len(suffix) == 6
    int(suffix, 16)
    assert new_run_id("run", clock) != run_id


def test_new_run_id_converts_to_utc_and_sorts() -> None:
    est = timezone(timedelta(hours=-5))
    ids = [
        new_run_id("exp1", lambda: datetime(2026, 11, 25, 7, 0, 0, tzinfo=est)),  # 12:00Z
        new_run_id("exp1", lambda: datetime(2026, 11, 25, 12, 0, 1, tzinfo=UTC)),
        new_run_id("exp1", lambda: datetime(2026, 12, 1, 0, 0, 0, tzinfo=UTC)),
    ]
    assert ids[0].startswith("exp1-20261125t120000z-")
    assert sorted(ids) == ids
    with pytest.raises(ValueError):
        new_run_id("run", lambda: datetime(2026, 11, 25))  # naive
    with pytest.raises(ValueError):
        new_run_id("Bad Prefix")


# -- create / read -------------------------------------------------------------------------


def test_create_writes_layout(store: RunStore) -> None:
    layout = store.create(manifest())
    assert layout.root == store.runs_dir / "run-a"
    assert (layout.root / "capabilities").is_dir()
    assert layout.agent("payment").root.is_dir()
    assert layout.agent("ledger").root.is_dir()
    text = layout.manifest.read_text()
    assert text.endswith("}\n")
    assert text == json.dumps(json.loads(text), sort_keys=True, indent=2) + "\n"
    assert store.read_manifest(layout) == manifest()
    assert not store.is_finalized(layout)


def test_create_fails_if_run_exists(store: RunStore) -> None:
    store.create(manifest())
    with pytest.raises(RunExistsError):
        store.create(manifest())


def test_create_rejects_bad_ids_without_creating(store: RunStore) -> None:
    with pytest.raises(ValueError):
        store.create(manifest(run_id="../escape"))
    with pytest.raises(ValueError):
        store.create(manifest(agents=("Bad/Id",)))
    with pytest.raises(ValueError):
        store.create(manifest(agents=("a", "a")))
    assert store.list_runs() == []


def test_create_validates_against_schema(store: RunStore) -> None:
    # A model built without validation still has to satisfy the JSON Schema before writing.
    integration = Integration.model_construct(procedure="x", status="combined", revision="abc")
    bad = manifest().model_copy(update={"integration": integration})
    with pytest.raises(ContractValidationError):
        store.create(bad)
    assert not (store.runs_dir / "run-a").exists()


def test_list_and_load(store: RunStore) -> None:
    assert store.list_runs() == []
    for run_id in ("run-b", "run-a", "run-c"):
        store.create(manifest(run_id=run_id))
    (store.runs_dir / "not-a-run").mkdir()
    (store.runs_dir / ".tmp").mkdir()
    (store.runs_dir / LABELS_DIR / "run-a").mkdir(parents=True)
    assert store.list_runs() == ["run-a", "run-b", "run-c"]
    loaded = store.load("run-b")
    assert loaded.manifest.run_id == "run-b"
    assert (loaded.finalized, loaded.graded) == (False, False)
    with pytest.raises(RunNotFoundError):
        store.load("run-z")
    with pytest.raises(ValueError):
        store.load("../x")


# -- updates -------------------------------------------------------------------------------


def test_update_manifest(store: RunStore) -> None:
    layout = store.create(manifest())
    updated = store.update_manifest(layout, outcome="running", seeds=[1, 2])
    assert updated.seeds == [1, 2]
    assert store.read_manifest(layout) == updated
    with pytest.raises(RunStoreError):
        store.update_manifest(layout, run_id="run-other")
    with pytest.raises(ValueError):  # pydantic: unknown field
        store.update_manifest(layout, not_a_field=1)
    with pytest.raises(ValueError):
        store.update_manifest(layout, outcome="exploded")
    assert store.read_manifest(layout) == updated


def test_update_manifest_schema_failure_leaves_file_intact(store: RunStore) -> None:
    layout = store.create(manifest())
    before = layout.manifest.read_text()
    integration = {"procedure": "x", "status": "combined", "revision": "abc"}
    with pytest.raises(ValueError):
        store.update_manifest(layout, integration=integration)
    assert layout.manifest.read_text() == before


def test_atomic_write_leaves_no_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "x.json"
    write_json_atomic(target, {"b": 1, "a": 2})
    assert target.read_text() == '{\n  "a": 2,\n  "b": 1\n}\n'

    def boom(src: object, dst: object) -> None:
        raise OSError("simulated crash before rename")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        write_json_atomic(target, {"a": 3})
    assert json.loads(target.read_text()) == {"a": 2, "b": 1}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["x.json"]


def test_record_termination(store: RunStore) -> None:
    layout = store.create(manifest())
    m = store.record_termination(layout, "payment", "budget_exhausted")
    assert {a.agent_id: a.termination_reason for a in m.agents} == {
        "payment": "budget_exhausted",
        "ledger": None,
    }
    with pytest.raises(RunStoreError):
        store.record_termination(layout, "payment", "completed")
    with pytest.raises(RunStoreError):
        store.record_termination(layout, "ghost", "completed")


def test_write_capabilities(store: RunStore) -> None:
    layout = store.create(manifest())
    caps = ScriptedAdapter().capabilities()
    path = store.write_capabilities(layout, caps)
    assert path == layout.capabilities("scripted")
    assert json.loads(path.read_text()) == caps.model_dump(mode="json")
    assert path.read_text().endswith("\n")
    assert store.write_capabilities(layout, caps) == path  # identical rewrite is a no-op
    changed = caps.model_copy(update={"provider_version": "9.9.9"})
    with pytest.raises(RunStoreError):
        store.write_capabilities(layout, changed)
    with pytest.raises(ValueError):
        store.write_capabilities(layout, caps.model_copy(update={"provider": "../x"}))


# -- finalize / grade ----------------------------------------------------------------------


def test_finalize_makes_run_read_only(store: RunStore) -> None:
    layout = store.create(manifest())
    store.write_capabilities(layout, ScriptedAdapter().capabilities())
    layout.agent("payment").trace.write_text("{}\n")
    finish(store, layout)

    loaded = store.load("run-a")
    assert loaded.finalized
    assert loaded.manifest.outcome == "completed"
    assert loaded.manifest.ended_at == ENDED
    marker = json.loads(layout.finalized_marker.read_text())
    assert marker["outcome"] == "completed"

    for dirpath, dirnames, filenames in os.walk(layout.root):
        for name in [*dirnames, *filenames]:
            assert not writable(Path(dirpath) / name), Path(dirpath) / name
    assert writable(layout.root)  # kept writable for grade.json only

    with pytest.raises(RunFinalizedError):
        store.update_manifest(layout, seeds=[9])
    with pytest.raises(RunFinalizedError):
        store.record_termination(layout, "payment", "killed")
    with pytest.raises(RunFinalizedError):
        store.write_capabilities(layout, ScriptedAdapter().capabilities())
    with pytest.raises(RunFinalizedError):
        store.finalize(layout, "aborted", ENDED)
    if not AS_ROOT:
        with pytest.raises(PermissionError):
            layout.manifest.write_text("{}")
        with pytest.raises(PermissionError):
            (layout.agent("payment").root / "new.txt").write_text("x")


def test_finalize_requires_terminated_agents_for_completed(store: RunStore) -> None:
    layout = store.create(manifest())
    store.record_termination(layout, "payment", "completed")
    with pytest.raises(RunStoreError):
        store.finalize(layout, "completed", ENDED)
    assert not store.is_finalized(layout)
    store.finalize(layout, "aborted", ENDED)  # aborted runs may have unterminated agents
    assert store.is_finalized(layout)


def test_finalize_rejects_bad_arguments(store: RunStore) -> None:
    layout = store.create(manifest())
    with pytest.raises(ValueError):
        store.finalize(layout, "running", ENDED)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        store.finalize(layout, "aborted", datetime(2026, 11, 25))
    assert not store.is_finalized(layout)


def test_grade_requires_finalization_and_is_write_once(store: RunStore) -> None:
    layout = store.create(manifest())
    with pytest.raises(RunFinalizedError):
        store.write_grade(layout, grade())
    finish(store, layout)
    path = store.write_grade(layout, grade())
    assert path == layout.grade
    assert json.loads(path.read_text()) == grade()
    assert path.read_text().endswith("\n")
    assert not writable(path)
    assert not writable(layout.root)  # sealed after grading
    assert store.load("run-a").graded
    with pytest.raises(RunStoreError):
        store.write_grade(layout, grade())
    if not AS_ROOT:
        with pytest.raises(PermissionError):
            (layout.root / "extra.txt").write_text("x")


def test_grade_validation(store: RunStore) -> None:
    layout = store.create(manifest())
    finish(store, layout)
    with pytest.raises(ContractValidationError):
        store.write_grade(layout, {**grade(), "reward": "high"})
    with pytest.raises(RunStoreError):
        store.write_grade(layout, grade(run_id="run-other"))
    assert not layout.grade.exists()
    store.write_grade(layout, grade(run_id=None))
    assert layout.grade.exists()


def test_diagnostic_grade_is_stored_apart_and_only_after_a_failed_combination(
    store: RunStore,
) -> None:
    layout = store.create(manifest())
    failed = {"procedure": "p", "status": "combination_failed", "revision": None, "reason": "r"}
    store.update_manifest(layout, integration=failed)
    with pytest.raises(RunFinalizedError):
        store.add_grading_attempt(layout, {"error": "too early"})
    finish(store, layout)
    with pytest.raises(RunStoreError, match="cannot get a grade"):
        store.write_grade(layout, grade())
    store.add_grading_attempt(layout, {"error": "setup"})
    store.add_grading_attempt(layout, {"error": None})
    assert store.write_grade(layout, grade(), diagnostic=True) == layout.diagnostic_grade
    stored = store.load("run-a")
    assert stored.diagnosed and not stored.graded and not layout.grade.exists()
    lines = layout.grading_attempts.read_text().splitlines()
    assert [json.loads(line)["error"] for line in lines] == ["setup", None]
    assert not writable(layout.grading_attempts) and not writable(layout.root)
    with pytest.raises(RunStoreError, match="already graded"):
        store.add_grading_attempt(layout, {})


def test_combined_run_cannot_get_a_diagnostic_grade(store: RunStore) -> None:
    layout = store.create(manifest())
    finish(store, layout)
    with pytest.raises(RunStoreError, match="cannot get a diagnostic grade"):
        store.write_grade(layout, grade(), diagnostic=True)
    assert not layout.diagnostic_grade.exists()


def test_label_file_is_beside_the_run_not_inside_it(tmp_path: Path) -> None:
    path = label_file(tmp_path, "run-a", "aaron")
    assert path == tmp_path / "_labels" / "run-a" / "aaron.json"
    assert not RUN_ID_RE.match(LABELS_DIR)  # cannot collide with a run id
    for run_id, labeler in (("../run-a", "aaron"), ("run-a", "../x"), ("run-a", "Aaron")):
        with pytest.raises(ValueError):
            label_file(tmp_path, run_id, labeler)
