"""Load the contract JSON Schemas and validate instances against them.

Schemas live in ``packages/contracts/schemas`` and are the source of truth; the Pydantic models in
``weave_contracts.generated`` and the TypeScript types are generated from them.
"""

from __future__ import annotations

import json
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any, Final

from jsonschema import Draft7Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT7

SCHEMA_NAMES: Final = (
    "common",
    "environment-manifest",
    "trace-event",
    "conflict-report",
    "grade-result",
    "run-manifest",
    "grader-output",
    "traceability",
    "experiment",
    "run-summary",
    "experiment-metrics",
    "run-labels",
    "symbol-index",
)


class ContractValidationError(ValueError):
    """Raised when an instance does not satisfy a contract schema."""

    def __init__(self, schema_name: str, errors: list[str]) -> None:
        self.schema_name = schema_name
        self.errors = errors
        joined = "\n  - ".join(errors)
        super().__init__(f"invalid {schema_name}:\n  - {joined}")


def schema_dir() -> Path:
    """Directory holding ``*.schema.json``: packaged copy if installed as a wheel, else the repo."""
    packaged = resources.files("weave_contracts") / "schemas"
    if packaged.is_dir():
        return Path(str(packaged))
    return Path(__file__).resolve().parents[2] / "schemas"


@cache
def load_schema(name: str) -> dict[str, Any]:
    if name not in SCHEMA_NAMES:
        raise KeyError(f"unknown schema {name!r}; expected one of {SCHEMA_NAMES}")
    with (schema_dir() / f"{name}.schema.json").open(encoding="utf-8") as fh:
        schema: dict[str, Any] = json.load(fh)
    return schema


@cache
def _registry() -> Registry[Any]:
    pairs = []
    for n in SCHEMA_NAMES:
        schema = load_schema(n)
        pairs.append((schema["$id"], Resource.from_contents(schema, default_specification=DRAFT7)))
    return Registry().with_resources(pairs)


@cache
def validator(name: str) -> Draft7Validator:
    return Draft7Validator(
        load_schema(name),
        registry=_registry(),
        format_checker=Draft7Validator.FORMAT_CHECKER,
    )


def validation_errors(name: str, instance: Any) -> list[str]:
    """Return human-readable validation errors (empty if valid)."""
    errors = sorted(validator(name).iter_errors(instance), key=lambda e: list(e.absolute_path))
    return [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in errors]


def validate(name: str, instance: Any) -> None:
    """Raise :class:`ContractValidationError` if ``instance`` does not satisfy schema ``name``."""
    errors = validation_errors(name, instance)
    if errors:
        raise ContractValidationError(name, errors)
