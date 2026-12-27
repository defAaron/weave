"""Check registry, traceability table, and scenario wiring stay consistent."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import yaml
from payments_grader import runner
from payments_grader.registry import BY_ID, CHECKS, CRITERIA, listing, traceability_document
from payments_grader.scenarios.concurrency import generate_plans
from payments_grader.scenarios.seams import generate_expiry_plans

GRADER = Path(__file__).resolve().parents[1]
ENV = GRADER.parents[1]
REQ_DEF = re.compile(r"\*\*(REQ-[A-Z0-9]+-\d+)\.")

# Recorded by several scenarios as they reach the relevant moment, not declared by one scenario.
OPPORTUNISTIC = {
    "functional.readiness",
    "failure-recovery.convergence",
    "failure-recovery.restart-readiness",
    "failure-recovery.delivery-independence",
    "failure-recovery.pending-count",
    "integration.transport-only-delivery",
}


def test_ids_are_unique_and_prefixed_by_criterion() -> None:
    ids = [c.id for c in CHECKS]
    assert len(ids) == len(set(ids))
    for c in CHECKS:
        assert c.criterion in CRITERIA
        assert c.id.startswith(c.criterion + ".")
        assert re.match(r"^[a-z0-9][a-z0-9._-]*$", c.id)
        assert c.description and c.requirement_ids


def test_every_criterion_has_checks() -> None:
    assert {c.criterion for c in CHECKS} == set(CRITERIA)


def test_requirements_are_defined_in_the_contract() -> None:
    defined = set(REQ_DEF.findall((ENV / "tasks" / "contracts.md").read_text()))
    for c in CHECKS:
        assert set(c.requirement_ids) <= defined, c.id


def test_traceability_yaml_matches_registry() -> None:
    table = yaml.safe_load((ENV / "hidden" / "traceability.yaml").read_text())
    assert table == traceability_document()


def test_criteria_match_manifest() -> None:
    manifest = yaml.safe_load((ENV / "manifest.yaml").read_text())
    assert {c["id"] for c in manifest["grading"]["criteria"]} == set(CRITERIA)


def test_list_checks_cli() -> None:
    out = subprocess.run(
        [sys.executable, str(GRADER / "grade.py"), "list-checks"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(out.stdout) == listing()


def test_every_check_is_wired_to_a_scenario_of_the_right_kind() -> None:
    unseeded = {cid for _n, cids, _f in runner.UNSEEDED for cid in cids}
    seeded = {cid for _n, cids, _f in runner.SEEDED_DEFAULT + runner.SEEDED_SHORT for cid in cids}
    for cid in unseeded:
        assert not BY_ID[cid].seeded, cid
    for cid in seeded:
        assert BY_ID[cid].seeded, cid
    assert unseeded | seeded | OPPORTUNISTIC == set(BY_ID)


def test_hypothesis_plans_are_derandomized_by_seed() -> None:
    a = generate_plans(11, 2)
    assert a == generate_plans(11, 2)
    assert a != generate_plans(23, 2)
    assert len(a) == 2


def test_expiry_plans_are_derandomized_and_end_their_outage_near_the_expiry() -> None:
    a = generate_expiry_plans(11, 3)
    assert a == generate_expiry_plans(11, 3)
    assert a != generate_expiry_plans(23, 3)
    assert len(a) == 3
    for plan in a:
        assert 5000 <= plan.outage.start_ms + plan.outage.length_ms <= 10500
        assert any(o.cancel_after_ms is not None for o in plan.orders)
