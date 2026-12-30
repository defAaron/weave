"""Shared Docker test plumbing for weave_core.

Tests marked ``docker`` need a running Docker daemon and are skipped automatically otherwise. With
``WEAVE_REQUIRE_DOCKER_TESTS=1`` (set by CI) a missing daemon is an error instead. With a daemon, an
image that fails to build always fails the tests that need it; it never skips them.
Containers and networks they create carry this test session's own ``weave.test-session`` label, so
leftovers can be removed afterwards without touching a real run or another test session.
"""

from __future__ import annotations

import os
import secrets
import subprocess
from collections.abc import Iterator

import pytest

from weave_core.sandbox.docker import (
    AGENT_SANDBOX_IMAGE,
    DOCKER_DIR,
    EGRESS_PROXY_IMAGE,
    DockerCli,
)

# Always a new value, also when an outer test session set one. Test modules read it from here.
os.environ["WEAVE_TEST_SESSION"] = secrets.token_hex(8)
TEST_SESSION_LABEL = f"weave.test-session={os.environ['WEAVE_TEST_SESSION']}"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "docker: needs a running Docker daemon (skipped automatically otherwise)"
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    docker_items = [i for i in items if i.get_closest_marker("docker")]
    if docker_items and not DockerCli().available():
        if os.environ.get("WEAVE_REQUIRE_DOCKER_TESTS") == "1":
            raise pytest.UsageError("WEAVE_REQUIRE_DOCKER_TESTS=1 but no Docker daemon")
        skip = pytest.mark.skip(reason="Docker daemon not available")
        for item in docker_items:
            item.add_marker(skip)


def cleanup_labelled(cli: DockerCli, label: str = TEST_SESSION_LABEL) -> None:
    """Remove containers, then networks, carrying ``label`` (``key=value``)."""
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
    if build.returncode != 0 or missing:
        # Older images of the same tags may exist; testing those would prove nothing.
        tail = (build.stdout + build.stderr)[-1500:]
        pytest.fail(f"sandbox image build failed (missing: {missing or 'none'}):\n{tail}")
    try:
        yield cli
    finally:
        cleanup_labelled(cli)
