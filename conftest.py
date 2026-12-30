"""No test may start a paid run, even when an API key is set.

Pytest loads this file for every test of the workspace. The only exception is ``PAID_TEST``, and
only with ``WEAVE_ALLOW_PAID_TESTS=1``. Two independent layers:

1. The key is taken out of the environment, so neither a test nor a process it starts can find it.
2. A sandbox that asks for the key is not started, and the test fails even if it hides the error.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from weave_core.adapters.claude_code import CREDENTIAL_ENV
from weave_core.sandbox.base import SandboxSpec
from weave_core.sandbox.docker import DockerSandboxRunner

PAID_TEST = Path("packages/weave_core/tests/session/test_session_claude_code_paid.py")
ALLOWED = os.environ.get("WEAVE_ALLOW_PAID_TESTS") == "1"

_key = os.environ.get(CREDENTIAL_ENV)
if not ALLOWED:
    os.environ.pop(CREDENTIAL_ENV, None)


def pytest_collection_finish() -> None:
    # The paid test looks for the key when it is imported, so with the opt-in it stays until here.
    os.environ.pop(CREDENTIAL_ENV, None)


@pytest.fixture(autouse=True)
def no_paid_runs(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    if ALLOWED and request.path == request.config.rootpath / PAID_TEST:
        if _key:
            monkeypatch.setenv(CREDENTIAL_ENV, _key)
        yield
        return
    blocked: list[str] = []
    start = DockerSandboxRunner.start

    def guarded(self: DockerSandboxRunner, spec: SandboxSpec, **kwargs: Any) -> Any:
        if CREDENTIAL_ENV in spec.credential_env:
            blocked.append(spec.name)
            raise RuntimeError(f"a test tried to start a paid agent: {spec.name}")
        return start(self, spec, **kwargs)

    # Not the test's own monkeypatch, which it could undo.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(DockerSandboxRunner, "start", guarded)
        yield
    if blocked:
        pytest.fail(f"this test tried to start paid agents: {', '.join(blocked)}")
