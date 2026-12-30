"""The probe right after a restart (REQ-GEN-3): one lost answer is excused, an error is not."""

from types import SimpleNamespace
from typing import Any

import pytest
from payments_grader.api import Resp
from payments_grader.scenarios.common import readiness_probe


def _ctx(*answers: Resp) -> Any:
    left = list(answers)
    api = SimpleNamespace(get=lambda *_a, **_k: left.pop(0))
    return SimpleNamespace(api=api, notes=[], label="s11-default", left=left)


LOST = Resp(None, None, "ReadTimeout: timed out")


@pytest.mark.parametrize(
    ("svc", "good"),
    [
        ("inventory-service", Resp(404, {})),
        ("payment-service", Resp(404, {})),
        ("event-delivery", Resp(200, {"pending": 0})),
    ],
)
def test_one_lost_answer_is_excused_and_noted(svc: str, good: Resp) -> None:
    ctx = _ctx(LOST, good)
    assert readiness_probe(ctx, svc) is None
    assert "second request" in ctx.notes[0]
    assert readiness_probe(_ctx(good), svc) is None


def test_a_hang_is_still_reported() -> None:
    ctx = _ctx(LOST, LOST)
    assert "ReadTimeout" in (readiness_probe(ctx, "payment-service") or "")
    assert ctx.notes == []


@pytest.mark.parametrize(
    "bad", [Resp(503, {}), Resp(None, None, "ConnectError: connection refused")]
)
def test_an_error_answer_is_not_asked_again(bad: Resp) -> None:
    ctx = _ctx(bad, Resp(404, {}))
    assert readiness_probe(ctx, "payment-service") is not None
    assert len(ctx.left) == 1
