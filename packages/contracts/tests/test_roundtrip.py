"""Schema round-trip tests: JSON Schema <-> Pydantic models <-> JSON, over shared examples."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from weave_contracts.models import (
    ConflictReport,
    EnvironmentManifest,
    Experiment,
    ExperimentMetrics,
    GradeResult,
    GraderOutput,
    RunLabels,
    RunManifest,
    RunSummary,
    SymbolIndex,
    Traceability,
    TraceEvent,
)
from weave_contracts.schemas import SCHEMA_NAMES, ContractValidationError, validate

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
MODELS: dict[str, type[BaseModel]] = {
    "environment-manifest": EnvironmentManifest,
    "trace-event": TraceEvent,
    "conflict-report": ConflictReport,
    "grade-result": GradeResult,
    "run-manifest": RunManifest,
    "grader-output": GraderOutput,
    "traceability": Traceability,
    "experiment": Experiment,
    "run-summary": RunSummary,
    "experiment-metrics": ExperimentMetrics,
    "run-labels": RunLabels,
    "symbol-index": SymbolIndex,
}
VALID = sorted((EXAMPLES / "valid").glob("*.json"))
INVALID = sorted((EXAMPLES / "invalid").glob("*.json"))


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_every_contract_has_a_model_and_valid_example() -> None:
    contracts = set(SCHEMA_NAMES) - {"common"}
    assert set(MODELS) == contracts
    assert {p.stem for p in VALID} == contracts


@pytest.mark.parametrize("path", VALID, ids=lambda p: p.stem)
def test_valid_example_round_trips(path: Path) -> None:
    data = _load(path)
    validate(path.stem, data)

    model = MODELS[path.stem].model_validate(data)

    # A full dump (optional fields as null) must still satisfy the schema.
    full = model.model_dump(mode="json", by_alias=True)
    validate(path.stem, full)
    assert MODELS[path.stem].model_validate(full) == model

    # Dumping only the fields that were set reproduces the input exactly.
    assert model.model_dump(mode="json", by_alias=True, exclude_unset=True) == data


@pytest.mark.parametrize("path", INVALID, ids=lambda p: p.stem)
def test_invalid_example_rejected_by_schema_and_model(path: Path) -> None:
    name = path.stem.split("--")[0]
    data = _load(path)
    with pytest.raises(ContractValidationError):
        validate(name, data)
    with pytest.raises(ValidationError):
        MODELS[name].model_validate(data)


def test_run_manifest_without_provider_settings_is_still_valid() -> None:
    """Run records written before the field existed."""
    data = _load(EXAMPLES / "valid" / "run-manifest.json")
    del data["agents"][0]["provider_settings"]
    validate("run-manifest", data)
    assert RunManifest.model_validate(data).agents[0].provider_settings == {}


def test_run_manifest_without_experiment_fields_is_still_valid() -> None:
    """Run records written before the experiment runner existed."""
    data = _load(EXAMPLES / "valid" / "run-manifest.json")
    del data["experiment"], data["synthetic"]
    del data["agents"][0]["termination_detail"], data["integration"]["reason"]
    validate("run-manifest", data)
    manifest = RunManifest.model_validate(data)
    assert manifest.experiment is None and manifest.synthetic is None


def test_validation_error_is_readable() -> None:
    data = _load(EXAMPLES / "valid" / "grade-result.json")
    data["reward"] = 2
    with pytest.raises(ContractValidationError) as exc:
        validate("grade-result", data)
    assert exc.value.errors == ["reward: 2 is greater than the maximum of 1"]
