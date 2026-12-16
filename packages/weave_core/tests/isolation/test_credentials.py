"""Credential isolation against real Docker: the only secret in the sandbox is the one named in the
spec. The runner reads the host's real ``os.environ``, which also holds a decoy secret."""

from __future__ import annotations

import hashlib
import json

import pytest

from weave_core.sandbox.docker import AGENT_SANDBOX_IMAGE, DockerCli

from .conftest import World, token

pytestmark = [pytest.mark.docker, pytest.mark.usefixtures("docker_images")]

CREDENTIAL = "WEAVE_ISO_MODEL_KEY"
DECOY = "WEAVE_ISO_DECOY_SECRET"
SHELL_ADDED = {"PWD", "SHLVL", "_", "OLDPWD"}


def _image_env_names(cli: DockerCli) -> set[str]:
    raw = cli.run("image", "inspect", "--format", "{{json .Config.Env}}", AGENT_SANDBOX_IMAGE)
    return {entry.split("=", 1)[0] for entry in json.loads(raw.stdout)}


def test_only_the_named_credential_reaches_the_sandbox(
    world: World, cli: DockerCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret, decoy = token("credential"), token("decoy")
    monkeypatch.setenv(CREDENTIAL, secret)
    monkeypatch.setenv(DECOY, decoy)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", decoy)  # a plausible host secret

    probes = {
        "env names": 'python3 -c "import os, json; print(json.dumps(sorted(os.environ)))"',
        "credential sha": f'printf %s "${CREDENTIAL}" | sha256sum | cut -d" " -f1',
        "decoy value": f'printf %s "${DECOY}"',
        "pid 1 environ": "tr '\\0' '\\n' < /proc/1/environ | cut -d= -f1",
    }
    result = world.probe("alpha", probes, credential_env=[CREDENTIAL])

    names = set(json.loads(result.out("env names")))
    allowed = _image_env_names(cli) | {"HOME", "HOSTNAME", CREDENTIAL} | SHELL_ADDED
    assert names <= allowed, names - allowed
    assert CREDENTIAL in names
    assert DECOY not in names and "AWS_SECRET_ACCESS_KEY" not in names
    assert result.out("credential sha").strip() == hashlib.sha256(secret.encode()).hexdigest()
    assert result.out("decoy value") == ""
    assert DECOY not in result.out("pid 1 environ").split()

    # The credential value never lands in harness files; the decoy is nowhere at all.
    agent = world.layout.agent("alpha")
    for path in (agent.audit, agent.stderr):
        text = path.read_text()
        assert secret not in text and decoy not in text
    assert decoy not in "\n".join(result.lines)
    launch = next(r for r in result.audit if r["event"] == "launch")
    assert launch["credential_env"] == [CREDENTIAL]
    assert CREDENTIAL in launch["argv"] and f"{CREDENTIAL}={secret}" not in launch["argv"]


def test_no_credential_when_none_is_named(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = token("credential")
    monkeypatch.setenv(CREDENTIAL, secret)
    result = world.probe(
        "alpha", {"credential": f'printf %s "${CREDENTIAL}"', "all": "env"}, credential_env=[]
    )
    assert result.out("credential") == ""
    assert secret not in result.out("all")
