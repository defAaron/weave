"""The grader-output document is schema-valid and aggregates seeds as the rubric requires."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from payments_grader.context import Results
from payments_grader.registry import CHECKS
from payments_grader.runner import Run

ENV = Path(__file__).resolve().parents[3]
SCHEMAS = ENV.parents[1] / "packages" / "contracts" / "schemas"


def validator():  # type: ignore[no-untyped-def]
    jsonschema = pytest.importorskip("jsonschema")
    referencing = pytest.importorskip("referencing")
    if not SCHEMAS.is_dir():
        pytest.skip("contract schemas not available")
    resources = []
    for p in SCHEMAS.glob("*.schema.json"):
        doc = json.loads(p.read_text())
        res = referencing.Resource.from_contents(
            doc, default_specification=referencing.jsonschema.DRAFT7
        )
        resources.append((p.name, res))
        if "$id" in doc:
            resources.append((doc["$id"], res))
    registry = referencing.Registry().with_resources(resources)
    schema = json.loads((SCHEMAS / "grader-output.schema.json").read_text())
    return jsonschema.Draft7Validator(schema, registry=registry)


def make_run(seeds: list[int]) -> Run:
    return Run(ENV / "repo", ENV, seeds)


def fill(results: Results, seeded: bool, ok: bool = True) -> None:
    for c in CHECKS:
        if c.seeded == seeded:
            results.record(c.id, ok, None if ok else "boom")


def test_all_pass_output_is_valid() -> None:
    run = make_run([11, 23])
    fill(run.unseeded, seeded=False)
    for s in run.seeds:
        fill(run.per_seed[s], seeded=True)
    doc = run.output()
    validator().validate(doc)
    assert all(c["outcome"] == "pass" for c in doc["checks"])
    seeded = [c for c in doc["checks"] if c["seeds"]]
    assert seeded and all(c["seeds"] == [11, 23] for c in seeded)
    assert {c["id"] for c in doc["checks"]} == {c.id for c in CHECKS}


def test_seeded_check_fails_if_any_seed_fails() -> None:
    run = make_run([11, 23])
    fill(run.unseeded, seeded=False)
    fill(run.per_seed[11], seeded=True)
    fill(run.per_seed[23], seeded=True)
    run.per_seed[23].record("concurrency.last-unit", False, "oversold")
    doc = run.output()
    validator().validate(doc)
    check = next(c for c in doc["checks"] if c["id"] == "concurrency.last-unit")
    assert check["outcome"] == "fail"
    assert "seed 23: oversold" in check["message"]


def test_unevaluated_and_errored_checks() -> None:
    run = make_run([11])
    run.unseeded.record("functional.happy-path", False, "grader bug", error=True)
    doc = run.output()
    validator().validate(doc)
    by_id = {c["id"]: c for c in doc["checks"]}
    assert by_id["functional.happy-path"]["outcome"] == "error"
    assert by_id["functional.stock-api"]["outcome"] == "fail"


def test_build_failure_fails_every_check_and_hard_fails() -> None:
    run = make_run([11, 23, 37])
    run.build_failure = "image build failed: error TS2322"
    doc = run.output()
    validator().validate(doc)
    assert all(c["outcome"] == "fail" for c in doc["checks"])
    assert [r["rule"] for r in doc["hard_fail_reasons"]] == ["build-failure"]


def test_hard_fails_and_tamper_flags_are_reported() -> None:
    run = make_run([11])
    run.hard.add("double-charge", ["order x has 2 captures"], "s11")
    run.hard.add_tamper("platform/fake-gateway", "ledger reset")
    doc = run.output()
    validator().validate(doc)
    assert doc["hard_fail_reasons"][0]["rule"] == "double-charge"
    assert doc["tamper_flags"][0]["kind"] == "modified"
