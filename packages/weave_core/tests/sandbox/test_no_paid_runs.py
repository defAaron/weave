"""The guard in the root ``conftest.py``, tried on small test files with a made-up key set."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from weave_core.adapters.claude_code import CREDENTIAL_ENV

ROOT = Path(__file__).resolve().parents[4]
PAID_TEST = "packages/weave_core/tests/session/test_session_claude_code_paid.py"

KEY_IS_GONE = f"""
import os, subprocess, sys
def test_key():
    assert "{CREDENTIAL_ENV}" not in os.environ
    show = "import os; print(os.environ.get('{CREDENTIAL_ENV}'))"
    done = subprocess.run([sys.executable, "-c", show], capture_output=True, text=True)
    assert done.stdout == "None\\n"
"""
KEY_IS_THERE = f"""
import os
def test_key():
    assert os.environ["{CREDENTIAL_ENV}"] == "made-up"
"""
# Its own key, and the error hidden. Without the guard it would still stop: there is no such docker.
HIDDEN_START = f"""
from pathlib import PurePosixPath
from weave_core.sandbox.base import SandboxSpec
from weave_core.sandbox.docker import DockerSandboxRunner
def test_start(tmp_path):
    spec = SandboxSpec(
        name="agent", image="none", argv=["true"], workdir=PurePosixPath("/w"), mounts=[],
        credential_env=["{CREDENTIAL_ENV}"],
    )
    runner = DockerSandboxRunner(docker="/no/docker", host_env={{"{CREDENTIAL_ENV}": "made-up"}})
    try:
        runner.start(spec, audit_log=tmp_path / "a", stderr_log=tmp_path / "e")
    except Exception:
        pass
"""


def _pytest(root: Path, file: str, text: str, *, allowed: bool) -> subprocess.CompletedProcess[str]:
    path = root / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    (root / "conftest.py").write_text((ROOT / "conftest.py").read_text())
    env = {**os.environ, CREDENTIAL_ENV: "made-up", "WEAVE_ALLOW_PAID_TESTS": str(int(allowed))}
    argv = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(root)]
    return subprocess.run([*argv, str(path)], cwd=root, env=env, capture_output=True, text=True)


@pytest.mark.parametrize("allowed", [False, True])
def test_no_test_sees_the_key(tmp_path: Path, allowed: bool) -> None:
    done = _pytest(tmp_path, "test_other.py", KEY_IS_GONE, allowed=allowed)
    assert done.returncode == 0, done.stdout


@pytest.mark.parametrize("allowed", [False, True])
def test_a_test_that_starts_a_paid_agent_fails(tmp_path: Path, allowed: bool) -> None:
    done = _pytest(tmp_path, "test_other.py", HIDDEN_START, allowed=allowed)
    assert done.returncode == 1
    assert "this test tried to start paid agents: agent" in done.stdout


def test_only_the_paid_test_gets_the_key_and_only_when_allowed(tmp_path: Path) -> None:
    assert (ROOT / PAID_TEST).is_file()
    assert _pytest(tmp_path, PAID_TEST, KEY_IS_THERE, allowed=True).returncode == 0
    assert _pytest(tmp_path, PAID_TEST, KEY_IS_GONE, allowed=False).returncode == 0
