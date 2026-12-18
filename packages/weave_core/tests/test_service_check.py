"""The service monitor's rules, with canned probe answers and a fake clock."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from weave_core.service_check import (
    ANSWER,
    CONFIRM_S,
    INTERVAL_S,
    MAX_AGE_S,
    STARTUP_S,
    ServiceMonitor,
    ServiceProbe,
)

UP, DOWN, NO_ANSWER = f"{ANSWER}0\n", f"{ANSWER}2\n", None


class Bench:
    """``probe`` plays one probe; every probe takes one second of the fake clock."""

    def __init__(self) -> None:
        self.now = 100.0
        self.next: str | None = UP
        self.evidence: str | None = "last log lines"
        self.evidence_runs = 0
        self.notices: list[dict[str, Any]] = []
        self.monitor = ServiceMonitor(
            ServiceProbe("database", ("ready?",), ("show-log",)),
            self.run,
            notify=self.notices.append,
            clock=lambda: self.now,
        )

    def run(self, argv: Sequence[str], timeout: float) -> str | None:
        if argv[-1] == "show-log":
            self.evidence_runs += 1
            return self.evidence
        return self.next

    def probe(self, *outputs: str | None) -> None:
        for output in outputs:
            self.now += 1
            self.next = output
            self.monitor.check()


@pytest.fixture
def bench() -> Bench:
    return Bench()


def test_a_service_that_answers_is_not_lost(bench: Bench) -> None:
    bench.probe(UP, UP)
    bench.now += 3
    result = bench.monitor.result()
    assert (result.status, result.outages, result.checks) == ("not_lost", 0, 2)
    assert (result.last_check_age_s, result.evidence) == (3.0, None)
    assert bench.notices == []


def test_two_failures_in_a_row_are_an_outage_with_evidence(bench: Bench) -> None:
    bench.probe(UP, DOWN, DOWN, DOWN)
    result = bench.monitor.result()
    assert (result.status, result.outages) == ("lost", 1)
    assert result.evidence == "last log lines"
    assert bench.evidence_runs == 1
    assert bench.notices == [{"notice": "service_down"}]


def test_one_failure_between_successes_is_not_an_outage(bench: Bench) -> None:
    bench.probe(UP, DOWN, UP)
    result = bench.monitor.result()
    assert (result.status, result.outages) == ("not_lost", 0)


def test_a_service_that_came_back_is_not_lost_but_the_outage_is_counted(bench: Bench) -> None:
    bench.probe(UP, DOWN, DOWN, UP, DOWN, DOWN, UP)
    result = bench.monitor.result()
    assert (result.status, result.outages) == ("not_lost", 2)
    assert [n["notice"] for n in bench.notices] == ["service_down", "service_up"] * 2
    assert bench.evidence_runs == 1, "evidence is for the first outage"


def test_without_an_answer_it_is_unavailable(bench: Bench) -> None:
    bench.monitor.agent_started()
    bench.probe(NO_ANSWER, "garbage", f"{ANSWER}127\n", f"{ANSWER}126\n")
    result = bench.monitor.result()
    assert (result.status, result.checks) == ("unavailable", 0)
    assert result.last_check_age_s is None


def test_an_old_success_does_not_stand_for_the_end(bench: Bench) -> None:
    bench.probe(UP)
    bench.now += MAX_AGE_S + 1
    assert bench.monitor.result().status == "unavailable"


def test_an_unconfirmed_failure_at_the_end_is_unavailable(bench: Bench) -> None:
    bench.probe(UP, DOWN, NO_ANSWER)
    assert bench.monitor.result().status == "unavailable"


def test_failures_while_the_service_starts_are_ignored(bench: Bench) -> None:
    bench.probe(DOWN, DOWN, DOWN)
    assert bench.monitor.result().status == "unavailable"


def test_the_agents_first_output_proves_that_the_service_was_up(bench: Bench) -> None:
    """The agent may stop the server before the first probe has seen it."""
    bench.probe(DOWN)
    bench.monitor.agent_started()
    bench.probe(DOWN, DOWN)
    assert bench.monitor.result().status == "lost"


def test_answers_after_the_end_do_not_count(bench: Bench) -> None:
    """The kill that ends the agent also stops the service."""
    bench.probe(UP)
    bench.monitor.end()
    bench.probe(DOWN, DOWN)
    result = bench.monitor.result()
    assert (result.status, result.outages, result.checks) == ("not_lost", 0, 1)
    assert bench.notices == []


def test_intervals(bench: Bench) -> None:
    assert bench.monitor._delay() == CONFIRM_S, "look often until the first answer"
    bench.now += STARTUP_S
    assert bench.monitor._delay() == INTERVAL_S, "but not forever"
    bench.probe(UP)
    assert bench.monitor._delay() == INTERVAL_S
    bench.probe(DOWN)
    assert bench.monitor._delay() == CONFIRM_S
