"""Cleanup removes only what belongs to the same run id *and* runs directory.

A test can use the run id of a real experiment, so the id alone must never be enough. Docker is
replaced by an in-memory stand-in: these tests start and remove nothing.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from weave_core.sandbox.docker import DockerCli, sandbox_labels
from weave_core.session import (
    RUNS_DIR_LABEL,
    Session,
    remove_run_containers,
    runs_dir_id,
)

from .conftest import LocalRunnerFactory, fake_image_info, make_config

RUN_ID = "payments-v1-pilot-01-01-baseline-a"


class FakeDocker(DockerCli):
    """Lists and removes labelled objects. As in Docker, every label filter has to match."""

    def __init__(self) -> None:
        super().__init__("/nonexistent/docker")
        self.containers: dict[str, dict[str, str]] = {}
        self.networks: dict[str, dict[str, str]] = {}

    def add(self, name: str, labels: dict[str, str]) -> None:
        self.containers[name] = labels
        self.networks[f"{name}-int"] = labels

    def run(
        self, *args: str, check: bool = True, timeout: float = 120.0
    ) -> subprocess.CompletedProcess[str]:
        out = ""
        if args[:2] == ("ps", "-aq"):
            out = self._matching(self.containers, args[2:])
        elif args[:3] == ("network", "ls", "-q"):
            out = self._matching(self.networks, args[3:])
        elif args[:2] == ("rm", "-f"):
            for name in args[2:]:
                del self.containers[name]
        elif args[:2] == ("network", "rm"):
            for name in args[2:]:
                del self.networks[name]
        else:
            raise AssertionError(f"unexpected docker {args}")
        return subprocess.CompletedProcess(args, 0, stdout=out, stderr="")

    @staticmethod
    def _matching(objects: dict[str, dict[str, str]], args: tuple[str, ...]) -> str:
        assert args and set(args[::2]) == {"--filter"}
        wanted = [a.removeprefix("label=").split("=", 1) for a in args[1::2]]
        return "\n".join(n for n, lab in objects.items() if all(lab.get(k) == v for k, v in wanted))


def _labels(runs_dir: Path) -> dict[str, str]:
    return {"weave.run": RUN_ID, f"weave.{RUNS_DIR_LABEL}": runs_dir_id(runs_dir)}


def test_same_run_id_in_another_runs_dir_is_left_alone(tmp_path: Path) -> None:
    docker = FakeDocker()
    docker.add("real", _labels(tmp_path / "real"))
    docker.add("started-before-the-label-existed", {"weave.run": RUN_ID})
    docker.add("mine", _labels(tmp_path / "mine"))

    remove_run_containers(RUN_ID, tmp_path / "mine", docker)

    assert set(docker.containers) == {"real", "started-before-the-label-existed"}
    assert set(docker.networks) == {"real-int", "started-before-the-label-existed-int"}


def test_a_later_process_finds_what_a_dead_one_left(tmp_path: Path) -> None:
    (tmp_path / "runs").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "runs")
    docker = FakeDocker()
    docker.add("orphan", _labels(tmp_path / "runs"))

    remove_run_containers(RUN_ID, tmp_path / "link", docker)

    assert docker.containers == {} and docker.networks == {}


def test_a_session_labels_its_containers_and_sweeps_only_those(
    tmp_path: Path, env_dir: Path
) -> None:
    config: Any = make_config(tmp_path, env_dir, {"alpha": []}, run_id=RUN_ID)
    factory = LocalRunnerFactory()
    session = Session(config, runner_factory=factory, image_info=fake_image_info)
    docker = session._cli = FakeDocker()
    docker.add("real", _labels(tmp_path / "elsewhere"))
    docker.add("mine", _labels(config.runs_dir))

    session.run()

    (spec,) = (s for r in factory.runners for s in r.started)
    assert sandbox_labels(spec, "x", "agent").items() >= _labels(config.runs_dir).items()
    assert set(docker.containers) == {"real"}
