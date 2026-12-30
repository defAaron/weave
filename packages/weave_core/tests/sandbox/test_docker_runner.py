"""End-to-end sandbox tests against a real Docker daemon. Skipped when Docker is unavailable."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from weave_core.adapters.base import AgentLaunchSpec
from weave_core.adapters.scripted import ScriptedAdapter
from weave_core.sandbox.audit import read_audit
from weave_core.sandbox.base import Mount, NetworkPolicy, Resources, SandboxSpec
from weave_core.sandbox.docker import (
    AGENT_SANDBOX_IMAGE,
    EGRESS_PROXY_IMAGE,
    DockerCli,
    DockerSandboxProcess,
    DockerSandboxRunner,
    SandboxOptions,
)

pytestmark = pytest.mark.docker

LABELS = {"weave.test": "sandbox", "weave.test-session": os.environ["WEAVE_TEST_SESSION"]}
LABEL_ARGS = tuple(a for k, v in LABELS.items() for a in ("--label", f"{k}={v}"))


@pytest.fixture
def cli(docker_images: DockerCli) -> DockerCli:
    return docker_images


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "workspace"
    ws.mkdir()
    return ws


def _spec(name: str, workspace: Path, argv: list[str], **kw: Any) -> SandboxSpec:
    base: dict[str, Any] = {
        "name": name,
        "image": AGENT_SANDBOX_IMAGE,
        "argv": argv,
        "workdir": PurePosixPath("/workspace"),
        "mounts": [Mount(workspace, PurePosixPath("/workspace"), read_only=False)],
        "labels": LABELS,
        "resources": Resources(cpus=1, memory_mb=512, pids=128),
    }
    base.update(kw)
    return SandboxSpec(**base)


def _run(
    runner: DockerSandboxRunner, spec: SandboxSpec, tmp_path: Path, timeout: float = 120
) -> tuple[list[str], int | None, list[dict[str, Any]]]:
    audit = tmp_path / "audit.jsonl"
    proc = runner.start(spec, audit_log=audit, stderr_log=tmp_path / "stderr.log")
    try:
        lines = list(proc.stdout_lines())
        code = proc.wait(timeout)
    finally:
        proc.close()
    return lines, code, read_audit(audit)


def _container_exists(cli: DockerCli, name: str) -> bool:
    return cli.run("container", "inspect", name, check=False).returncode == 0


def _network_exists(cli: DockerCli, name: str) -> bool:
    return cli.run("network", "inspect", name, check=False).returncode == 0


def test_scripted_agent_runs_as_non_root_with_read_only_root(
    cli: DockerCli, tmp_path: Path, workspace: Path
) -> None:
    program = {
        "steps": [
            {"message": "hello from the sandbox"},
            {"usage": {"input_tokens": 3, "output_tokens": 4}},
            {"run": "id -u; id -g; echo $HOME"},
            {"write": {"path": "out/a.txt", "content": "written"}},
            {"run": "touch /rootfs-probe"},
            {"run": "touch /tmp/probe && touch $HOME/probe && echo writable"},
            {"run": "touch /weave/input/x"},
        ]
    }
    inp = tmp_path / "input"
    inp.mkdir()
    (inp / "program.json").write_text(json.dumps(program))
    adapter = ScriptedAdapter()
    command = adapter.build_command(
        AgentLaunchSpec(
            agent_id="a1",
            role="r",
            model="none",
            prompt_file=PurePosixPath("/weave/input/program.json"),
        )
    )
    support = [Mount(host, target) for target, host in adapter.support_files().items()]
    spec = _spec(
        "scripted",
        workspace,
        list(command.argv),
        mounts=[
            Mount(workspace, PurePosixPath("/workspace"), read_only=False),
            Mount(inp, PurePosixPath("/weave/input")),
            *support,
        ],
    )
    lines, code, audit = _run(DockerSandboxRunner(), spec, tmp_path)
    assert code == 0, (tmp_path / "stderr.log").read_text()
    events = [e for line in lines for e in adapter.parse_line(line)]
    assert [e.kind for e in events if e.kind == "error"] == []
    results = [e.payload for e in events if e.kind == "tool_result"]
    opts = SandboxOptions()
    assert opts.uid != 0
    assert results[0]["stdout"].split() == [str(opts.uid), str(opts.gid), "/home/agent"]
    assert (workspace / "out" / "a.txt").read_text() == "written"
    assert results[2]["exit_code"] != 0 and "Read-only file system" in results[2]["stderr"]
    assert results[3]["exit_code"] == 0 and results[3]["stdout"].strip() == "writable"
    assert results[4]["exit_code"] != 0  # read-only input mount
    assert events[-1].payload.get("done") is True

    kinds = [r["event"] for r in audit]
    assert kinds == ["launch", "exit"]
    launch = audit[0]
    assert launch["image_id"].startswith("sha256:")
    assert launch["network"]["mode"] == "none"
    assert {m["target"]: m["read_only"] for m in launch["mounts"]} == {
        "/workspace": False,
        "/weave/input": True,
        "/weave/agent/scripted_agent.py": True,
    }
    assert audit[1]["exit_code"] == 0 and audit[1]["duration_s"] > 0
    assert not _container_exists(cli, launch["sandbox"])


def test_user_missing_from_the_image_can_run_postgres(
    cli: DockerCli, tmp_path: Path, workspace: Path
) -> None:
    """Linux hosts run sandboxes as the host user, whose uid the image does not know."""
    runner = DockerSandboxRunner(options=SandboxOptions(uid=1234, gid=2345))
    script = "id -un; id -u; initdb -D /tmp/pg >/dev/null && echo initdb-ok"
    lines, code, _ = _run(runner, _spec("identity", workspace, ["sh", "-c", script]), tmp_path)
    assert code == 0, (tmp_path / "stderr.log").read_text()
    assert lines == ["agent", "1234", "initdb-ok"]


def test_limits_visible_and_kill_is_audited(
    cli: DockerCli, tmp_path: Path, workspace: Path
) -> None:
    runner = DockerSandboxRunner()
    spec = _spec(
        "limits",
        workspace,
        ["sh", "-c", "echo started; sleep 300"],
        resources=Resources(cpus=0.5, memory_mb=256, pids=64),
    )
    audit_path = tmp_path / "audit.jsonl"
    proc = runner.start(spec, audit_log=audit_path, stderr_log=tmp_path / "stderr.log")
    try:
        lines = proc.stdout_lines()
        assert next(lines) == "started"
        info = json.loads(cli.run("inspect", proc.name).stdout)[0]
        host = info["HostConfig"]
        assert host["Memory"] == 256 * 1024 * 1024
        assert host["MemorySwap"] == 256 * 1024 * 1024
        assert host["PidsLimit"] == 64
        assert host["NanoCpus"] == 500_000_000
        assert host["ReadonlyRootfs"] is True
        assert host["CapDrop"] == ["ALL"]
        assert "no-new-privileges" in host["SecurityOpt"]
        assert host["NetworkMode"] == "none"
        assert host["AutoRemove"] is True
        assert info["Config"]["User"] == SandboxOptions().user
        assert info["Config"]["Labels"]["weave.test"] == "sandbox"
        assert proc.wait(0.5) is None
        t0 = time.monotonic()
        proc.kill("budget exceeded: wall clock")
        code = proc.wait(30)
        assert code is not None and code != 0
        assert time.monotonic() - t0 < 30
    finally:
        proc.close()
    audit = read_audit(audit_path)
    assert [r["event"] for r in audit] == ["launch", "kill", "exit"]
    assert audit[1]["reason"] == "budget exceeded: wall clock"
    assert audit[2]["killed"] is True and audit[2]["kill_reason"] == "budget exceeded: wall clock"
    assert not _container_exists(cli, proc.name)


def test_network_none_blocks_outbound(cli: DockerCli, tmp_path: Path, workspace: Path) -> None:
    script = (
        "curl -sS --max-time 5 -o /dev/null https://example.com; echo curl_rc=$?; "
        "python3 -c \"import socket; socket.create_connection(('1.1.1.1', 443), 3)\" "
        "2>/dev/null; echo py_rc=$?"
    )
    lines, code, _ = _run(
        DockerSandboxRunner(), _spec("nonet", workspace, ["sh", "-c", script]), tmp_path
    )
    assert code == 0
    assert "curl_rc=0" not in lines and any(x.startswith("curl_rc=") for x in lines)
    assert "py_rc=1" in lines


def test_credential_reaches_container_but_not_audit(
    cli: DockerCli, tmp_path: Path, workspace: Path
) -> None:
    secret = f"sk-test-{secrets.token_hex(16)}"
    runner = DockerSandboxRunner(host_env={"WEAVE_TEST_TOKEN": secret})
    spec = _spec(
        "cred",
        workspace,
        ["sh", "-c", 'printf %s "$WEAVE_TEST_TOKEN" | sha256sum | cut -d" " -f1'],
        credential_env=["WEAVE_TEST_TOKEN"],
    )
    lines, code, audit = _run(runner, spec, tmp_path)
    assert code == 0
    assert lines == [hashlib.sha256(secret.encode()).hexdigest()]
    text = (tmp_path / "audit.jsonl").read_text()
    assert secret not in text
    assert "WEAVE_TEST_TOKEN" in audit[0]["argv"]
    assert audit[0]["credential_env"] == ["WEAVE_TEST_TOKEN"]
    assert secret not in (tmp_path / "stderr.log").read_text()


@pytest.fixture
def egress_net(cli: DockerCli) -> Iterator[str]:
    """A normal bridge network with a target server answering HTTP on port 443 under two names."""
    net = f"weave-test-egress-{secrets.token_hex(3)}"
    target = f"{net}-target"
    cli.run("network", "create", *LABEL_ARGS, net)
    try:
        cli.run(
            "run", "-d", "--rm", "--pull", "never", "--name", target,
            *LABEL_ARGS,
            "--network", net, "--network-alias", "allowed.test", "--network-alias", "denied.test",
            "--user", "0", "--entrypoint", "python3", EGRESS_PROXY_IMAGE,
            "-m", "http.server", "443", "--bind", "0.0.0.0", "--directory", "/opt/weave",
        )  # fmt: skip
        yield net
    finally:
        cli.run("rm", "-f", target, check=False)
        cli.run("network", "rm", net, check=False)


def test_provider_only_allows_allowlisted_host_and_denies_others(
    cli: DockerCli, tmp_path: Path, workspace: Path, egress_net: str
) -> None:
    runner = DockerSandboxRunner(options=SandboxOptions(egress_network=egress_net))
    script = "; ".join(
        [
            "for i in 1 2 3 4 5 6 7 8 9 10; do "
            "curl -s -o /dev/null --max-time 3 -p http://allowed.test:443/ && break; "
            "sleep 0.5; done",
            "curl -sS -o /dev/null --max-time 10 -p -w 'allowed=%{http_code}\\n' "
            "http://allowed.test:443/egress_proxy.py",
            "curl -s -o /dev/null --max-time 10 -p -w 'denied=%{http_connect}\\n' "
            "http://denied.test:443/; echo denied_rc=$?",
            "curl -s -o /dev/null --max-time 10 -w 'plain=%{http_code}\\n' "
            "http://allowed.test:443/; echo plain_rc=$?",
            "curl -s -o /dev/null --max-time 5 --noproxy '*' http://allowed.test:443/; "
            "echo direct_rc=$?",
        ]
    )
    spec = _spec(
        "egress",
        workspace,
        ["sh", "-c", script],
        network=NetworkPolicy("provider_only", ["allowed.test"]),
    )
    lines, code, audit = _run(runner, spec, tmp_path)
    assert code == 0, (tmp_path / "stderr.log").read_text()
    assert "allowed=200" in lines, lines
    assert "denied=403" in lines and "denied_rc=0" not in lines, lines
    assert "plain=403" in lines, lines  # absolute-form HTTP through the proxy is refused
    assert "direct_rc=0" not in lines, lines

    launch = audit[0]
    internal, proxy = launch["network"]["internal_network"], launch["network"]["proxy"]
    assert launch["network"]["mode"] == "provider_only"
    denied = [r for r in audit if r["event"] == "egress_denied"]
    assert any(r["target"] == "denied.test:443" for r in denied)
    assert any(r["reason"] == "only CONNECT is permitted" for r in denied)
    (summary,) = [r for r in audit if r["event"] == "egress_summary"]
    assert summary["allowed"].get("allowed.test:443", 0) >= 1
    assert audit[-1]["event"] == "exit"
    assert not _network_exists(cli, internal)
    assert not _container_exists(cli, proxy)
    assert not _container_exists(cli, launch["sandbox"])


def _host_can_reach(host: str, port: int = 443) -> bool:
    try:
        socket.create_connection((host, port), 5).close()
        return True
    except OSError:
        return False


def test_provider_only_real_public_host(cli: DockerCli, tmp_path: Path, workspace: Path) -> None:
    if not _host_can_reach("example.com"):
        pytest.skip("host cannot reach example.com:443")
    script = (
        "curl -sS -o /dev/null --max-time 15 -w 'allowed=%{http_code}\\n' https://example.com/; "
        "curl -s -o /dev/null --max-time 15 -w 'denied=%{http_connect}\\n' https://example.org/; "
        "echo finished"
    )
    spec = _spec(
        "public",
        workspace,
        ["sh", "-c", script],
        network=NetworkPolicy("provider_only", ["example.com"]),
    )
    lines, code, _ = _run(DockerSandboxRunner(), spec, tmp_path)
    assert code == 0
    assert "allowed=200" in lines and "denied=403" in lines, lines


def test_close_kills_running_sandbox_from_another_thread(
    cli: DockerCli, tmp_path: Path, workspace: Path
) -> None:
    runner = DockerSandboxRunner()
    proc: DockerSandboxProcess = runner.start(
        _spec("bg", workspace, ["sleep", "300"]),
        audit_log=tmp_path / "audit.jsonl",
        stderr_log=tmp_path / "stderr.log",
    )
    killer = threading.Timer(1.0, proc.kill, args=("operator stop",))
    killer.start()
    code = proc.wait(60)
    killer.join()
    proc.close()
    assert code is not None and code != 0
    events = [r["event"] for r in read_audit(tmp_path / "audit.jsonl")]
    assert events == ["launch", "kill", "exit"]
