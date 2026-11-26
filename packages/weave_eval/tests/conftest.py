from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

FIXTURE_ENV = Path(__file__).parent / "fixtures" / "envs" / "example-env"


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
