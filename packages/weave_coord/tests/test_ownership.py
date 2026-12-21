from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

from weave_contracts.models import EnvironmentManifest
from weave_coord.intel.ownership import Ownership, OwnershipError, globs_overlap
from weave_core.globs import glob_to_regex

REPO_ROOT = Path(__file__).resolve().parents[3]
MANIFEST = REPO_ROOT / "environments" / "payments-v1" / "manifest.yaml"


@pytest.fixture(scope="module")
def payments() -> Ownership:
    data = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
    return Ownership.from_manifest(EnvironmentManifest.model_validate(data))


def test_payments_manifest_owners(payments: Ownership) -> None:
    assert payments.subtasks == ("payment", "inventory", "events")
    assert payments.owner_of("services/payment-service/src/x.ts") == "payment"
    assert payments.owner_of("services/inventory-service/src/a/b.ts") == "inventory"
    assert payments.owner_of("services/event-delivery/package.json") == "events"


@pytest.mark.parametrize(
    "path",
    [
        "services/order-service/src/index.ts",
        "platform/db.ts",
        "services/payment-service-extra/x.ts",
        "package.json",
    ],
)
def test_payments_manifest_unowned(payments: Ownership, path: str) -> None:
    assert payments.owner_of(path) is None


def test_from_globs_and_mapping_round_trip() -> None:
    own = Ownership.from_globs({"a": ["svc/a/**"], "b": ["svc/b/*.ts", "shared/b.ts"]})
    assert own.owner_of("svc/b/x.ts") == "b"
    assert own.owner_of("svc/b/sub/x.ts") is None
    assert own.owner_of("shared/b.ts") == "b"
    assert Ownership.from_globs(own.to_mapping()) == own


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (["services/**"], ["services/payment-service/**"]),
        (["svc/*.ts"], ["svc/x.*"]),
        (["**/index.ts"], ["svc/a/index.ts"]),
        (["svc/a/**"], ["svc/*/x.ts"]),
    ],
)
def test_overlapping_globs_rejected(a: list[str], b: list[str]) -> None:
    with pytest.raises(OwnershipError, match="overlap"):
        Ownership.from_globs({"one": a, "two": b})


def test_overlap_within_one_subtask_is_allowed() -> None:
    own = Ownership.from_globs({"one": ["svc/**", "svc/a/**"], "two": ["lib/**"]})
    assert own.owner_of("svc/a/x.ts") == "one"


def test_duplicate_subtask_rejected() -> None:
    with pytest.raises(OwnershipError, match="twice"):
        Ownership([("a", ["x/**"]), ("a", ["y/**"])])


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("services/a/**", "services/b/**", False),
        ("a/*.ts", "a/*.js", False),
        ("a/*", "a/b/c", False),
        ("src/?.ts", "src/ab.ts", False),
        ("a/**/x", "a/x", True),
        ("a/**/b/*.ts", "a/q/**", True),
        ("**", "anything", True),
    ],
)
def test_globs_overlap_cases(a: str, b: str, expected: bool) -> None:
    assert globs_overlap(a, b) is expected
    assert globs_overlap(b, a) is expected


_glob = st.lists(st.sampled_from(["a", "b", "/", "*", "**/", "**", "?", "."]), max_size=6).map(
    "".join
)
_path = st.lists(st.sampled_from(["a", "b", "/", "."]), max_size=7).map("".join)


@settings(max_examples=300, deadline=None)
@given(_glob, _glob, st.lists(_path, max_size=40))
def test_globs_overlap_never_misses_a_shared_match(a: str, b: str, paths: list[str]) -> None:
    ra: re.Pattern[str] = glob_to_regex(a)
    rb = glob_to_regex(b)
    if any(ra.match(p) and rb.match(p) for p in paths):
        assert globs_overlap(a, b)
