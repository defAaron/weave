"""Shared Docker test plumbing for weave_core.

Tests marked ``docker`` need a running Docker daemon and are skipped automatically otherwise.
Containers and networks they create carry a ``weave.test`` label so leftovers can be removed after
the session, whatever the test outcome.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterator

import pytest

from weave_core.sandbox.docker import (
    AGENT_SANDBOX_IMAGE,
    DOCKER_DIR,
    EGRESS_PROXY_IMAGE,
    DockerCli,
)

TEST_LABEL_KEY = "weave.test"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "docker: needs a running Docker daemon (skipped automatically otherwise)"
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    docker_items = [i for i in items if i.get_closest_marker("docker")]
    if docker_items and not DockerCli().available():
        skip = pytest.mark.skip(reason="Docker daemon not available")
        for item in docker_items:
            item.add_marker(skip)


def cleanup_labelled(cli: DockerCli, label: str = TEST_LABEL_KEY) -> None:
    """Remove containers, then networks, carrying ``label`` (``key`` or ``key=value``)."""
    ids = cli.run("ps", "-aq", "--filter", f"label={label}", check=False).stdout.split()
    if ids:
        cli.run("rm", "-f", *ids, check=False)
    nets = cli.run("network", "ls", "-q", "--filter", f"label={label}", check=False)
    for net in nets.stdout.split():
        cli.run("network", "rm", net, check=False)


@pytest.fixture(scope="session")
def docker_images() -> Iterator[DockerCli]:
    """Build both sandbox images (once per session) and clean up labelled leftovers afterwards."""
    cli = DockerCli()
    build = subprocess.run(
        [str(DOCKER_DIR / "build.sh")], capture_output=True, text=True, timeout=1800
    )
    missing = [i for i in (AGENT_SANDBOX_IMAGE, EGRESS_PROXY_IMAGE) if cli.image_info(i) is None]
    if missing:
        tail = (build.stdout + build.stderr)[-1500:]
        pytest.skip(f"could not build {missing} (no network for the build?):\n{tail}")
    try:
        yield cli
    finally:
        cleanup_labelled(cli)
