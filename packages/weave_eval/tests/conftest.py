"""Shared fixtures, and the rules for tests that need Docker.

Tests marked ``docker`` are skipped without a Docker daemon. With ``WEAVE_REQUIRE_DOCKER_TESTS=1``
(set by CI) a missing daemon is an error instead. An image that fails to build always fails the
tests that need it; it never skips them.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from weave_core.sandbox.docker import DockerCli

FIXTURE_ENV = Path(__file__).parent / "fixtures" / "envs" / "example-env"
PAYMENTS_IMAGE = "weave/payments-v1-agent:0.2.0"
PAYMENTS_BUILD = (
    Path(__file__).resolve().parents[3] / "environments/payments-v1/runtime/agent/build.sh"
)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "docker: needs a running Docker daemon (skipped automatically otherwise)"
    )


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    docker_items = [i for i in items if i.get_closest_marker("docker")]
    if docker_items and not DockerCli().available():
        if os.environ.get("WEAVE_REQUIRE_DOCKER_TESTS") == "1":
            raise pytest.UsageError("WEAVE_REQUIRE_DOCKER_TESTS=1 but no Docker daemon")
        for item in docker_items:
            item.add_marker(pytest.mark.skip(reason="Docker daemon not available"))


@pytest.fixture(scope="session")
def payments_image() -> str:
    """The payments-v1 agent image, built from this checkout once per session."""
    # Without this, every build gives the image a new id, even if nothing changed, and the runner
    # refuses to continue an experiment whose image id changed.
    env = {**os.environ, "BUILDX_NO_DEFAULT_ATTESTATIONS": "1"}
    build = subprocess.run(
        [str(PAYMENTS_BUILD)], capture_output=True, text=True, timeout=1800, env=env
    )
    if build.returncode != 0 or DockerCli().image_info(PAYMENTS_IMAGE) is None:
        # An older image of the same tag may exist; testing it would prove nothing.
        tail = (build.stdout + build.stderr)[-1500:]
        pytest.fail(f"could not build {PAYMENTS_IMAGE} (no network for the build?):\n{tail}")
    return PAYMENTS_IMAGE


@pytest.fixture
def env_dir(tmp_path: Path) -> Path:
    """A writable copy of the example environment."""
    dest = tmp_path / "example-env"
    shutil.copytree(FIXTURE_ENV, dest)
    return dest


@pytest.fixture
def edit_manifest(env_dir: Path) -> Callable[[Callable[[dict[str, Any]], None]], Path]:
    """Apply an in-place mutation to the copied manifest and return the env dir."""

    def apply(mutate: Callable[[dict[str, Any]], None]) -> Path:
        path = env_dir / "manifest.yaml"
        data = yaml.safe_load(path.read_text())
        mutate(data)
        path.write_text(yaml.safe_dump(data, sort_keys=False))
        return env_dir

    return apply
