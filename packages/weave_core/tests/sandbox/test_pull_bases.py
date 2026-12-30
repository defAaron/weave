"""``docker/pull-bases.sh`` against a fake ``docker`` command: no registry, no waiting."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from weave_core.sandbox.docker import DOCKER_DIR

LIMITED = "toomanyrequests: Data limit exceeded"
FAKE = """#!/bin/sh
echo "$3" >> "$FAKE_DIR/calls"
if [ "$(wc -l < "$FAKE_DIR/calls")" -le "$FAKE_FAILURES" ]; then echo "$FAKE_ERROR" >&2; exit 1; fi
"""


def _run(
    tmp_path: Path, *images: str, failures: int = 0, error: str = LIMITED
) -> tuple[subprocess.CompletedProcess[str], list[str], list[str]]:
    """Result, the images pulled, and the waits between attempts."""
    for name, body in {
        "docker": FAKE,
        "sleep": '#!/bin/sh\necho "$1" >> "$FAKE_DIR/waits"\n',
    }.items():
        (tmp_path / name).write_text(body)
        (tmp_path / name).chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "FAKE_DIR": str(tmp_path),
        "FAKE_FAILURES": str(failures),
        "FAKE_ERROR": error,
    }
    done = subprocess.run(
        [str(DOCKER_DIR / "pull-bases.sh"), *images], env=env, capture_output=True, text=True
    )
    calls, waits = tmp_path / "calls", tmp_path / "waits"
    return (
        done,
        calls.read_text().split() if calls.exists() else [],
        waits.read_text().split() if waits.exists() else [],
    )


def test_waits_longer_after_each_refusal(tmp_path: Path) -> None:
    done, calls, waits = _run(tmp_path, "postgres:16", failures=3)
    assert done.returncode == 0, done.stderr
    assert calls == ["postgres:16"] * 4
    assert waits == ["10", "20", "40"]


def test_gives_up_with_the_registry_error(tmp_path: Path) -> None:
    done, calls, waits = _run(tmp_path, "postgres:16", failures=99)
    assert done.returncode != 0 and LIMITED in done.stderr
    assert len(calls) == 6 and len(waits) == 5


def test_does_not_wait_for_an_image_that_does_not_exist(tmp_path: Path) -> None:
    done, calls, waits = _run(tmp_path, "postgres:nope", failures=99, error="manifest unknown")
    assert done.returncode != 0
    assert len(calls) == 1 and waits == []


@pytest.mark.parametrize("name", ["agent-sandbox", "egress-proxy"])
def test_pulls_exactly_what_the_dockerfile_pins(tmp_path: Path, name: str) -> None:
    done, calls, _ = _run(tmp_path, name)
    assert done.returncode == 0, done.stderr
    assert len(calls) == 1 and "@sha256:" in calls[0]
    assert f"FROM {calls[0]}" in (DOCKER_DIR / name / "Dockerfile").read_text()
