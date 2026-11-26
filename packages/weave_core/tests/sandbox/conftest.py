from __future__ import annotations

import importlib.util
import sys
from types import ModuleType

import pytest

from weave_core.sandbox.docker import DOCKER_DIR

PROXY_SCRIPT = DOCKER_DIR / "egress-proxy" / "egress_proxy.py"

# The ``docker`` marker, its automatic skip, and the ``docker_images`` fixture live in
# ``packages/weave_core/tests/conftest.py``.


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
