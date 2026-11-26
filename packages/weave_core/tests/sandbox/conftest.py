from __future__ import annotations

import importlib.util
import subprocess
import sys
from collections.abc import Iterator
from types import ModuleType

import pytest

from weave_core.sandbox.docker import (
    AGENT_SANDBOX_IMAGE,
    DOCKER_DIR,
    EGRESS_PROXY_IMAGE,
    DockerCli,
)

PROXY_SCRIPT = DOCKER_DIR / "egress-proxy" / "egress_proxy.py"
TEST_LABEL = "weave.test=sandbox"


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


def load_proxy_module() -> ModuleType:
    """Import docker/egress-proxy/egress_proxy.py (not a package) by path."""
    name = "weave_egress_proxy"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, PROXY_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def proxy_module() -> ModuleType:
    return load_proxy_module()


def _cleanup_labelled(cli: DockerCli) -> None:
    ids = cli.run("ps", "-aq", "--filter", f"label={TEST_LABEL}", check=False).stdout.split()
    if ids:
        cli.run("rm", "-f", *ids, check=False)
    nets = cli.run("network", "ls", "-q", "--filter", f"label={TEST_LABEL}", check=False)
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
        _cleanup_labelled(cli)
