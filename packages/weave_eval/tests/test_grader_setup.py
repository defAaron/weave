"""Is a build failure the code's fault or the setup's? Partly with the real payments-v1 grader."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from weave_contracts.models import GradeResult
from weave_core.sandbox.docker import DockerCli, ImageInfo
from weave_eval.grader_setup import DockerSetup, base_images, guarded_grade
from weave_eval.grading import GradingError, grade

ENV_DIR = Path(__file__).resolve().parents[3] / "environments" / "payments-v1"
BASES = ["node:22-slim", "postgres:16"]


def test_base_images_are_read_from_the_runtime(tmp_path: Path) -> None:
    assert base_images(ENV_DIR / "runtime" / "compose.yaml") == BASES
    compose = tmp_path / "compose.yaml"
    compose.write_text("services: {a: {build: .}, b: {image: redis:7}}")
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text("FROM --platform=linux/amd64 one:1 AS x\nFROM x\nfrom two:2 as y\n")
    assert base_images(compose) == ["one:1", "redis:7", "two:2"]
    dockerfile.write_text("ARG B\nFROM $B\n")
    with pytest.raises(GradingError, match="cannot tell which"):
        base_images(compose)


class _Cli(DockerCli):
    def available(self) -> bool:
        return os.environ.get("TEST_DOCKER") == "up"

    def image_info(self, image: str) -> ImageInfo | None:
        return ImageInfo("sha256:1", ("postgres@sha256:2",)) if image == "postgres:16" else None


def test_docker_and_images_are_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    setup = DockerSetup(_Cli())
    with pytest.raises(GradingError, match="Docker does not answer"):
        setup.images(ENV_DIR)
    monkeypatch.setenv("TEST_DOCKER", "up")
    with pytest.raises(GradingError, match="docker pull node:22-slim"):
        setup.images(ENV_DIR)


@pytest.fixture(scope="module")
def grader_images() -> None:
    cli = DockerCli()
    for image in BASES:
        if cli.image_info(image) is None:
            cli.run("pull", "--quiet", image, timeout=600)


@pytest.fixture
def broken_code(tmp_path: Path) -> Path:
    artifact = tmp_path / "artifact"
    shutil.copytree(ENV_DIR / "repo", artifact)
    entry = artifact / "services" / "payment-service" / "src" / "index.ts"
    entry.write_text(entry.read_text() + "\nconst wrong: number = 'text';\n")
    return artifact


def _grade(artifact: Path, record: dict[str, Any]) -> GradeResult:
    return guarded_grade(
        ENV_DIR, lambda: grade(ENV_DIR, artifact, seeds=[11]), DockerSetup(), record
    )


@pytest.mark.docker
def test_code_that_does_not_build_counts_against_the_agent(
    grader_images: None, broken_code: Path
) -> None:
    record: dict[str, Any] = {}
    result = _grade(broken_code, record)
    assert [r.rule for r in result.hard_fail.reasons] == ["build-failure"]
    assert (result.composite, result.reward, result.success) == (0.0, 0.0, False)
    assert record["starting_repo_problem"] is None and record["build_failure_repeated"] is True
    assert sorted(record["images"]) == BASES
    assert all("sha256:" in d for digests in record["images"].values() for d in digests)
    left = DockerCli().run("image", "ls", "--format", "{{.Repository}}").stdout
    assert "wstart" not in left


@pytest.mark.docker
def test_build_that_fails_for_everybody_gives_no_grade_until_it_is_repaired(
    grader_images: None, broken_code: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every image build fails, as without a package registry. Even code that would not build anyway
    gets no grade then, because nobody can tell."""
    real = shutil.which("docker")
    shim = tmp_path / "bin" / "docker"
    shim.parent.mkdir()
    shim.write_text(
        "#!/bin/sh\n"
        'for a in "$@"; do [ "$a" = build ] && { echo "registry unreachable" >&2; exit 1; }; done\n'
        f'exec "{real}" "$@"\n'
    )
    shim.chmod(0o755)
    record: dict[str, Any] = {}
    with monkeypatch.context() as broken:
        broken.setenv("PATH", f"{shim.parent}{os.pathsep}{os.environ['PATH']}")
        with pytest.raises(GradingError, match=r"setup is at fault: build: registry unreachable"):
            _grade(broken_code, record)
    assert "registry unreachable" in record["build_failure"]
    # The same code later, with the setup repaired: now it is the code.
    assert _grade(broken_code, {}).hard_fail.failed
