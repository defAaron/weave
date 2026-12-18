"""Keep a broken grading setup from becoming an agent's score of 0.

A grader reports "the code does not build" in the same way whether the code is wrong or the setup
is: Docker down, a base image missing, a package registry out of reach, a wrong path. Graders are
frozen, so this is settled around them, in :func:`guarded_grade`:

1. Before grading, Docker must answer and every image the runtime starts from must be present
   locally. Their digests are recorded, and they must be the same afterwards.
2. After a build failure, the untouched starting repository is built and started the same way. If
   that fails too, the setup is at fault and there is no grade.
3. If it works, the code is graded a second time, and that grade counts. A setup problem that came
   and went between the two builds is thereby not counted either.

No grade means :class:`~weave_eval.grading.GradingError`; the run stays ungraded, and grading can be
tried again later.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Protocol

import yaml

from weave_contracts.models import GradeResult
from weave_core.sandbox.docker import DockerCli
from weave_eval.env.manifest import load_manifest
from weave_eval.grading import GradingError, grade
from weave_eval.hashing import IGNORED_NAMES

BUILD_FAILURE_RULE: Final = "build-failure"
BUILD_TIMEOUT_S: Final = 1500
START_TIMEOUT_S: Final = 180
_FROM_RE: Final = re.compile(
    r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?\s*$", re.IGNORECASE | re.MULTILINE
)


class GraderSetup(Protocol):
    def images(self, env_dir: Path) -> dict[str, list[str]]:
        """Id and registry digests of each base image. :class:`GradingError` if Docker does not
        answer or an image is missing."""
        ...

    def starting_repo_problem(self, env_dir: Path) -> str | None:
        """Why the untouched starting repository does not build and start, or ``None``."""
        ...


def base_images(compose: Path) -> list[str]:
    """Images the runtime needs but does not build: those of services without a build, and what
    the built ones start from."""
    try:
        services = (yaml.safe_load(compose.read_text("utf-8")) or {}).get("services") or {}
        found: set[str] = set()
        for service in services.values():
            build = service.get("build")
            if build is None:
                found.add(service["image"])
                continue
            build = {"context": build} if isinstance(build, str) else build
            context = compose.parent / build.get("context", ".")
            text = (context / build.get("dockerfile", "Dockerfile")).read_text("utf-8")
            stages = {"scratch"}
            for image, stage in _FROM_RE.findall(text):
                if image.lower() not in stages:
                    found.add(image)
                stages.add(stage.lower())
    except (OSError, yaml.YAMLError, KeyError, AttributeError) as exc:
        raise GradingError(f"cannot read the grader's images from {compose}: {exc!r}") from exc
    if unresolved := sorted(i for i in found if "$" in i):
        raise GradingError(f"cannot tell which images these are: {', '.join(unresolved)}")
    return sorted(found)


@dataclass(frozen=True)
class DockerSetup:
    """The real one, for environments whose runtime is a compose file."""

    cli: DockerCli = field(default_factory=DockerCli)

    def images(self, env_dir: Path) -> dict[str, list[str]]:
        names = base_images(env_dir / load_manifest(env_dir).runtime.compose)
        if not names:
            return {}
        try:
            if not self.cli.available():
                raise GradingError("Docker does not answer")
            infos = {name: self.cli.image_info(name) for name in names}
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GradingError(f"Docker does not answer: {exc}") from exc
        if missing := [name for name, info in infos.items() if info is None]:
            commands = "; ".join(f"docker pull {name}" for name in missing)
            raise GradingError(f"base images of the grader are not available locally: {commands}")
        return {name: [i.id, *sorted(i.repo_digests)] for name, i in infos.items() if i is not None}

    def starting_repo_problem(self, env_dir: Path) -> str | None:
        env_dir = env_dir.resolve()
        manifest = load_manifest(env_dir)
        compose = env_dir / manifest.runtime.compose
        bases = base_images(compose)
        if not bases:
            return None  # nothing here is built or started
        project = f"wstart{uuid.uuid4().hex[:8]}"
        # Copied to a temporary directory, like the code the grader gets.
        with tempfile.TemporaryDirectory(prefix="weave-grade-") as tmp:
            artifact = Path(tmp).resolve() / "artifact"
            shutil.copytree(
                env_dir / manifest.repo.path,
                artifact,
                symlinks=True,
                ignore=shutil.ignore_patterns(*IGNORED_NAMES),
            )
            env = {**os.environ, "ARTIFACT_DIR": str(artifact), "COMPOSE_PROJECT_NAME": project}

            def run(*args: str, timeout: float) -> str | None:
                cmd = [self.cli.binary, "compose", "-f", str(compose), "-p", project, *args]
                try:
                    done = subprocess.run(
                        cmd, env=env, capture_output=True, text=True, timeout=timeout, check=False
                    )
                except (OSError, subprocess.TimeoutExpired) as exc:
                    return f"{args[0]}: {exc}"
                if done.returncode == 0:
                    return None
                return f"{args[0]}: {(done.stderr or done.stdout).strip()[-1000:]}"

            try:
                # Without the layer cache: an earlier build of the same files would hide that, for
                # example, the package registry cannot be reached now.
                return run("build", "--no-cache", timeout=BUILD_TIMEOUT_S) or run(
                    "up", "-d", "--no-build", "--wait", "--wait-timeout", str(START_TIMEOUT_S),
                    timeout=START_TIMEOUT_S + 120,
                )  # fmt: skip
            finally:
                run("down", "-v", "--remove-orphans", "-t", "2", timeout=180)
                self._remove_built(compose, project, env, bases)

    def _remove_built(
        self, compose: Path, project: str, env: dict[str, str], keep: list[str]
    ) -> None:
        cmd = [self.cli.binary, "compose", "-f", str(compose), "-p", project, "config", "--images"]
        try:
            listed = subprocess.run(
                cmd, env=env, capture_output=True, text=True, timeout=60, check=False
            )
            # Only names that carry this project's own id, never a shared image.
            built = {i for i in listed.stdout.split() if project in i and i not in keep}
            if built:
                self.cli.run("image", "rm", *sorted(built), check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass  # a leftover image is harmless


def _build_failure(result: GradeResult) -> str | None:
    return next((r.detail for r in result.hard_fail.reasons if r.rule == BUILD_FAILURE_RULE), None)


def guarded_grade(
    env_dir: Path,
    grade_once: Callable[[], GradeResult],
    setup: GraderSetup,
    record: dict[str, Any] | None = None,
) -> GradeResult:
    """Grade, but never return a build failure that the setup could have caused. Fills ``record``
    with what was checked, also when it raises."""
    record = {} if record is None else record
    images = record["images"] = setup.images(env_dir)

    def checked() -> GradeResult:
        result = grade_once()
        if setup.images(env_dir) != images:
            raise GradingError("the grader's base images changed while it was grading")
        return result

    result = checked()
    failure = _build_failure(result)
    if failure is None:
        return result
    record["build_failure"] = failure[:2000]
    problem = setup.starting_repo_problem(env_dir)
    record["starting_repo_problem"] = problem
    if problem is not None:
        raise GradingError(
            "the grader reported a build failure, but the untouched starting repository does not "
            f"build and start either, so the setup is at fault: {problem}"
        )
    result = checked()
    record["build_failure_repeated"] = _build_failure(result) is not None
    return result


def grade_artifact(
    env_dir: Path, artifact: Path, *, seeds: list[int] | None = None, run_id: str | None = None
) -> GradeResult:
    """:func:`weave_eval.grading.grade`, guarded."""
    return guarded_grade(
        env_dir, lambda: grade(env_dir, artifact, seeds=seeds, run_id=run_id), DockerSetup()
    )
