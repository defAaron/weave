"""Watches a service that the sandbox image starts for an agent, such as its database.

The container is gone as soon as the agent's process ends, so a check after the end comes too late.
A thread per agent therefore runs a probe command in the sandbox (``docker exec``) every
:data:`INTERVAL_S` seconds. Nothing is written to the agent's output, and a probe never stops,
delays, or restarts anything. What the probe is comes from the configuration.

Definitions:

- **Outage:** two failed probes in a row, :data:`CONFIRM_S` seconds apart, after the service was up.
  The image must start the service before the agent's command, so it counts as up from the agent's
  first output, and before that from the first successful probe.
- ``lost``: an outage was seen and no later probe succeeded.
- ``not_lost``: the last probe succeeded, at most :data:`MAX_AGE_S` seconds before the agent ended.
  With ``outages`` above zero, the service was down for a while and came back.
- ``unavailable``: neither. For example no probe gave an answer, or the last one failed and the
  agent ended before a second one could confirm it.

A probe that could not run (paused or exited container, missing command, timeout) is no answer. An
outage that begins after the last probe, or that begins and ends between two, goes unseen. The cause
is never known for sure: the record says what was observed and stores the evidence command's output.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

from weave_contracts.models import ServiceCheck

INTERVAL_S: Final = 5.0
CONFIRM_S: Final = 1.0
"""Also the interval before the first answer, for at most :data:`STARTUP_S` seconds."""
STARTUP_S: Final = 60.0
MAX_AGE_S: Final = 15.0
EXEC_TIMEOUT_S: Final = 10.0
EVIDENCE_BYTES: Final = 4000

ANSWER: Final = "weave-probe:"
# The exit code of `docker exec` alone cannot tell a failed probe from a container that is gone.
PROBE_SCRIPT: Final = f'"$@" >/dev/null 2>&1; echo "{ANSWER}$?"'
EVIDENCE_SCRIPT: Final = f'"$@" 2>&1 | head -c {EVIDENCE_BYTES}'
NOT_RUN: Final = (126, 127)
"""Shell exit codes for a command that cannot be run or does not exist."""

Exec = Callable[[Sequence[str], float], str | None]
"""Runs a command in the sandbox with a time limit. Its stdout, or None if it could not run."""


@dataclass(frozen=True)
class ServiceProbe:
    name: str
    command: tuple[str, ...]
    """Exits 0 if the service accepts connections. Must limit its own run time."""
    evidence_command: tuple[str, ...] | None = None


def unchecked(probe: ServiceProbe) -> ServiceCheck:
    """The record before anything was observed."""
    return ServiceCheck(
        name=probe.name,
        status="unavailable",
        outages=0,
        checks=0,
        last_check_age_s=None,
        evidence=None,
    )


class ServiceMonitor:
    def __init__(
        self,
        probe: ServiceProbe,
        run: Exec,
        notify: Callable[[dict[str, Any]], object] = lambda _: None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.probe = probe
        self._run = run
        self._notify = notify
        self._clock = clock
        self._created = clock()
        self._lock = threading.Lock()
        self._ended = threading.Event()
        self._ended_at: float | None = None
        self._up: bool | None = None  # None: not known to have started
        self._suspect = False  # the last probe failed and nothing has confirmed it yet
        self._outages = 0
        self._checks = 0
        self._last_at: float | None = None
        self._evidence: str | None = None

    def start(self) -> None:
        threading.Thread(target=self._loop, name="weave-service-check", daemon=True).start()

    def agent_started(self) -> None:
        """The agent produced output, so the image had the service running."""
        with self._lock:
            if self._up is None:
                self._up = True

    def end(self) -> None:
        """The agent ended or is about to be killed. Later answers do not count. Does not wait."""
        with self._lock:
            if self._ended_at is None:
                self._ended_at = self._clock()
        self._ended.set()

    def result(self) -> ServiceCheck:
        self.end()
        with self._lock:
            assert self._ended_at is not None
            age = None if self._last_at is None else max(0.0, self._ended_at - self._last_at)
            status: Literal["lost", "not_lost", "unavailable"] = "unavailable"
            if self._up is False:
                status = "lost"
            elif self._up and not self._suspect and age is not None and age <= MAX_AGE_S:
                status = "not_lost"
            return ServiceCheck(
                name=self.probe.name,
                status=status,
                outages=self._outages,
                checks=self._checks,
                last_check_age_s=None if age is None else round(age, 3),
                evidence=self._evidence,
            )

    # -- probing ------------------------------------------------------------------------------

    def _loop(self) -> None:
        while not self._ended.wait(self._delay()):
            self.check()

    def _delay(self) -> float:
        with self._lock:
            starting = self._last_at is None and self._clock() - self._created < STARTUP_S
            return CONFIRM_S if self._suspect or starting else INTERVAL_S

    def check(self) -> None:
        """One probe."""
        with self._lock:
            was_up = self._up
        answer = self._answer()
        if answer is None:
            return
        with self._lock:
            if self._ended_at is not None or (not answer and was_up is None):
                return  # too late, or the service is still starting
            self._checks += 1
            self._last_at = self._clock()
            lost = not answer and self._suspect
            recovered = answer and self._up is False
            self._suspect = not answer and self._up is True and not lost
            if answer:
                self._up = True
            elif lost:
                self._up = False
                self._outages += 1
            if lost or recovered:
                # Under the lock, so never after the end, when the trace is closed.
                self._notify({"notice": "service_down" if lost else "service_up"})
            collect = lost and self._outages == 1 and self.probe.evidence_command is not None
        if collect:
            self._collect()

    def _answer(self) -> bool | None:
        output = self._run(["sh", "-c", PROBE_SCRIPT, "sh", *self.probe.command], EXEC_TIMEOUT_S)
        code = (output or "").strip().removeprefix(ANSWER)
        if not (output or "").startswith(ANSWER) or not code.isdigit() or int(code) in NOT_RUN:
            return None
        return int(code) == 0

    def _collect(self) -> None:
        assert self.probe.evidence_command is not None
        output = self._run(
            ["sh", "-c", EVIDENCE_SCRIPT, "sh", *self.probe.evidence_command], EXEC_TIMEOUT_S
        )
        with self._lock:
            self._evidence = output or None
