"""Runner argv construction and refusals. No Docker: refusals precede any docker call."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from weave_core.sandbox.audit import AuditLog, read_audit
from weave_core.sandbox.base import (
    Mount,
    MountViolation,
    NetworkPolicy,
    Resources,
    SandboxRefused,
    SandboxSpec,
)
from weave_core.sandbox.docker import (
    DockerSandboxRunner,
    EgressProxy,
    ProxyEndpoint,
    SandboxOptions,
    audit_egress,
    build_run_argv,
    container_name,
    default_identity,
    docker_socket_paths,
    identity_mounts,
    validate_spec,
)

SECRET = "sk-test-DO-NOT-LEAK-0123456789"
NO_DOCKER = "/nonexistent/docker"


def _spec(tmp_path: Path, **kw: object) -> SandboxSpec:
    ws = tmp_path / "ws"
    inp = tmp_path / "input"
    ws.mkdir(exist_ok=True)
    inp.mkdir(exist_ok=True)
    base: dict[str, object] = {
        "name": "payment",
        "image": "weave/agent-sandbox:0.1.0",
        "argv": ["python3", "/weave/agent/scripted_agent.py", "/weave/input/program.json"],
        "workdir": PurePosixPath("/workspace"),
        "mounts": [
            Mount(ws, PurePosixPath("/workspace"), read_only=False),
            Mount(inp, PurePosixPath("/weave/input")),
        ],
        "env": {"WEAVE_AGENT_ID": "payment"},
        "credential_env": ["MODEL_API_KEY"],
        "resources": Resources(cpus=1.5, memory_mb=2048, pids=256),
        "labels": {"run": "r1", "weave.agent": "payment"},
    }
    base.update(kw)
    return SandboxSpec(**base)  # type: ignore[arg-type]


def _flag_values(argv: list[str], flag: str) -> list[str]:
    return [argv[i + 1] for i, a in enumerate(argv) if a == flag]


def test_argv_limits_security_and_mounts(tmp_path: Path) -> None:
    spec = _spec(tmp_path)
    opts = SandboxOptions(uid=1234, gid=2345)
    argv = build_run_argv(spec, name="weave-payment-abcd", options=opts)
    assert argv[:3] == ["docker", "run", "--rm"]
    assert _flag_values(argv, "--pull") == ["never"]
    assert _flag_values(argv, "--name") == ["weave-payment-abcd"]
    assert _flag_values(argv, "--cpus") == ["1.5"]
    assert _flag_values(argv, "--memory") == ["2048m"]
    assert _flag_values(argv, "--memory-swap") == ["2048m"]
    assert _flag_values(argv, "--pids-limit") == ["256"]
    assert _flag_values(argv, "--cap-drop") == ["ALL"]
    assert _flag_values(argv, "--security-opt") == ["no-new-privileges"]
    assert _flag_values(argv, "--user") == ["1234:2345"]
    assert "--read-only" in argv and "--init" in argv
    tmpfs = _flag_values(argv, "--tmpfs")
    assert tmpfs[0].startswith("/tmp:")
    assert tmpfs[1].startswith("/home/agent:") and "uid=1234,gid=2345" in tmpfs[1]
    assert tmpfs[2].startswith("/dev/mqueue:ro,")
    assert _flag_values(argv, "--ipc") == ["none"]
    assert _flag_values(argv, "--network") == ["none"]
    assert _flag_values(argv, "--workdir") == ["/workspace"]
    mounts = _flag_values(argv, "--mount")
    ws, inp = (tmp_path / "ws").resolve(), (tmp_path / "input").resolve()
    assert mounts == [
        f"type=bind,source={ws},target=/workspace",
        f"type=bind,source={inp},target=/weave/input,readonly",
    ]
    labels = _flag_values(argv, "--label")
    assert "weave.managed=true" in labels and "weave.run=r1" in labels
    assert "weave.agent=payment" in labels and "weave.role=agent" in labels
    env = _flag_values(argv, "--env")
    assert "HOME=/home/agent" in env and "WEAVE_AGENT_ID=payment" in env
    assert "MODEL_API_KEY" in env  # by name only
    image_at = argv.index("weave/agent-sandbox:0.1.0")
    assert argv[image_at + 1 :] == list(spec.argv)


def test_argv_provider_only_uses_internal_network_and_proxy_env(tmp_path: Path) -> None:
    spec = _spec(tmp_path, network=NetworkPolicy("provider_only", ["api.example.com"]))
    proxy = ProxyEndpoint(
        host="weave-payment-abcd-proxy", port=3128, network="weave-payment-abcd-int"
    )
    argv = build_run_argv(spec, name="weave-payment-abcd", options=SandboxOptions(), proxy=proxy)
    assert _flag_values(argv, "--network") == ["weave-payment-abcd-int"]
    env = _flag_values(argv, "--env")
    for key in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
        assert f"{key}=http://weave-payment-abcd-proxy:3128" in env
    assert any(e.startswith("NO_PROXY=") for e in env)
    with pytest.raises(ValueError):
        build_run_argv(spec, name="x", options=SandboxOptions())  # proxy required


def test_proxy_argv_attaches_only_egress_network_and_allowlist(tmp_path: Path) -> None:
    from weave_core.sandbox.docker import DockerCli

    proxy = EgressProxy(
        cli=DockerCli(NO_DOCKER),
        sandbox="weave-payment-abcd",
        allowed_hosts=("api.example.com",),
        options=SandboxOptions(),
        log_dir=tmp_path / "egress",
        labels={"weave.managed": "true"},
    )
    argv = proxy.proxy_argv()
    assert _flag_values(argv, "--network") == ["bridge"]
    assert _flag_values(argv, "--allow") == ["api.example.com"]
    assert _flag_values(argv, "--allowed-port") == ["443"]
    assert "--read-only" in argv and _flag_values(argv, "--cap-drop") == ["ALL"]
    assert proxy.network == "weave-payment-abcd-int"


@pytest.mark.parametrize(
    ("platform", "host", "expected"),
    [
        ("linux", (1001, 127), (1001, 127)),
        ("linux", (0, 0), (1000, 1000)),  # never root
        ("darwin", (501, 20), (1000, 1000)),  # Docker Desktop translates ownership
    ],
)
def test_default_identity(
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    host: tuple[int, int],
    expected: tuple[int, int],
) -> None:
    monkeypatch.setattr("sys.platform", platform)
    monkeypatch.setattr("os.getuid", lambda: host[0])
    monkeypatch.setattr("os.getgid", lambda: host[1])
    assert default_identity() == expected
    options = SandboxOptions()
    assert (options.uid, options.gid) == expected


def test_identity_files_only_for_a_user_the_image_lacks(tmp_path: Path) -> None:
    assert identity_mounts(SandboxOptions(uid=1000, gid=1000), tmp_path / "a") == []
    assert not (tmp_path / "a").exists()
    options = SandboxOptions(uid=1234, gid=2345)
    mounts = identity_mounts(options, tmp_path / "b")
    assert [str(m.target) for m in mounts] == ["/etc/passwd", "/etc/group"]
    assert all(m.read_only for m in mounts)
    assert "agent:x:1234:2345::/home/agent:" in mounts[0].source.read_text()
    argv = build_run_argv(_spec(tmp_path), name="x", options=options, identity=mounts)
    passwd = (tmp_path / "b" / "passwd").resolve()
    assert f"type=bind,source={passwd},target=/etc/passwd,readonly" in _flag_values(argv, "--mount")


def test_container_names_are_unique(tmp_path: Path) -> None:
    spec = _spec(tmp_path)
    names = {container_name(spec) for _ in range(50)}
    assert len(names) == 50 and all(n.startswith("weave-payment-") for n in names)


def test_mount_violation_is_refused_and_audited(tmp_path: Path) -> None:
    env = tmp_path / "env"
    hidden = env / "hidden"
    hidden.mkdir(parents=True)
    runner = DockerSandboxRunner([hidden], docker=NO_DOCKER, host_env={"MODEL_API_KEY": SECRET})
    audit = tmp_path / "audit.jsonl"
    for bad in (hidden, env):
        spec = _spec(tmp_path, mounts=[Mount(bad, PurePosixPath("/workspace"), read_only=False)])
        with pytest.raises(SandboxRefused) as exc:
            runner.start(spec, audit_log=audit, stderr_log=tmp_path / "stderr.log")
        assert isinstance(exc.value.__cause__, MountViolation)
    records = read_audit(audit)
    assert [r["event"] for r in records] == ["refused", "refused"]
    assert all("mount violation" in r["reason"] for r in records)
    assert not (tmp_path / "stderr.log").exists()


def test_docker_socket_is_always_forbidden(tmp_path: Path) -> None:
    runner = DockerSandboxRunner(docker=NO_DOCKER, host_env={"MODEL_API_KEY": SECRET})
    # Mounting the socket's directory exposes the socket too (overlap in either direction).
    spec = _spec(tmp_path, mounts=[Mount(Path("/var/run"), PurePosixPath("/host-run"))])
    with pytest.raises(SandboxRefused) as exc:
        runner.start(spec, audit_log=tmp_path / "a.jsonl", stderr_log=tmp_path / "e.log")
    assert isinstance(exc.value.__cause__, MountViolation)


@pytest.mark.parametrize(
    "env_key, value, mount_rel",
    [
        ("HOME", "{home}", ".docker"),  # Docker Desktop: ~/.docker/run/docker.sock
        ("HOME", "{home}", ".docker/desktop"),
        ("XDG_RUNTIME_DIR", "{home}/xdg", "xdg"),  # rootless Docker
        ("DOCKER_HOST", "unix://{home}/custom/d.sock", "custom"),
    ],
)
def test_per_host_docker_sockets_are_forbidden(
    tmp_path: Path, env_key: str, value: str, mount_rel: str
) -> None:
    home = tmp_path / "home"
    (home / mount_rel).mkdir(parents=True)
    host_env = {env_key: value.format(home=home), "MODEL_API_KEY": SECRET}
    if env_key != "HOME":
        host_env["HOME"] = str(tmp_path / "elsewhere")
    runner = DockerSandboxRunner(docker=NO_DOCKER, host_env=host_env)
    spec = _spec(tmp_path, mounts=[Mount(home / mount_rel, PurePosixPath("/host"))])
    with pytest.raises(SandboxRefused) as exc:
        runner.start(spec, audit_log=tmp_path / "a.jsonl", stderr_log=tmp_path / "e.log")
    assert isinstance(exc.value.__cause__, MountViolation)


def test_docker_socket_paths_parse_only_unix_hosts() -> None:
    paths = docker_socket_paths({"HOME": "/h", "DOCKER_HOST": "tcp://127.0.0.1:2375"})
    assert Path("/var/run/docker.sock") in paths and Path("/h/.docker/run/docker.sock") in paths
    assert all("2375" not in str(p) for p in paths)


def test_missing_credential_is_refused(tmp_path: Path) -> None:
    runner = DockerSandboxRunner(docker=NO_DOCKER, host_env={})
    audit = tmp_path / "audit.jsonl"
    with pytest.raises(SandboxRefused, match="MODEL_API_KEY"):
        runner.start(_spec(tmp_path), audit_log=audit, stderr_log=tmp_path / "e.log")
    (rec,) = read_audit(audit)
    assert rec["event"] == "refused" and "MODEL_API_KEY" in rec["reason"]
    # An empty value counts as missing.
    runner = DockerSandboxRunner(docker=NO_DOCKER, host_env={"MODEL_API_KEY": ""})
    with pytest.raises(SandboxRefused):
        runner.start(_spec(tmp_path), audit_log=audit, stderr_log=tmp_path / "e.log")


def test_missing_docker_is_refused_without_leaking_secret(tmp_path: Path) -> None:
    runner = DockerSandboxRunner(docker=NO_DOCKER, host_env={"MODEL_API_KEY": SECRET})
    audit = tmp_path / "audit.jsonl"
    with pytest.raises(SandboxRefused, match="docker CLI unavailable"):
        runner.start(_spec(tmp_path), audit_log=audit, stderr_log=tmp_path / "e.log")
    (rec,) = read_audit(audit)
    assert rec["event"] == "refused"
    assert SECRET not in audit.read_text()


@pytest.mark.parametrize(
    ("override", "match"),
    [
        ({"name": "Bad Name"}, "invalid sandbox name"),
        ({"argv": []}, "empty argv"),
        ({"env": {"HOME": "/root"}}, "set by the runner"),
        ({"env": {"HTTPS_PROXY": "http://x"}}, "set by the runner"),
        ({"env": {"MODEL_API_KEY": "x"}}, "collides"),
        ({"network": NetworkPolicy("provider_only", [])}, "at least one allowed host"),
        ({"network": NetworkPolicy("provider_only", ["api.x.com:443"])}, "invalid allowed host"),
        ({"network": NetworkPolicy("provider_only", ["*.x.com"])}, "invalid allowed host"),
        ({"resources": Resources(memory_mb=1)}, "resources out of range"),
    ],
)
def test_invalid_specs_are_refused(tmp_path: Path, override: dict[str, object], match: str) -> None:
    with pytest.raises(SandboxRefused, match=match):
        validate_spec(_spec(tmp_path, **override))


def test_invalid_mounts_are_refused(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    cases = [
        [Mount(tmp_path / "missing", PurePosixPath("/workspace"))],
        [Mount(ws, PurePosixPath("relative"))],
        [Mount(ws, PurePosixPath("/"))],
        [Mount(ws, PurePosixPath("/a/../etc"))],
        [Mount(ws, PurePosixPath("/w")), Mount(ws, PurePosixPath("/w"))],
        [Mount(ws, PurePosixPath("/w,readonly=false"))],
    ]
    for mounts in cases:
        with pytest.raises(SandboxRefused):
            validate_spec(_spec(tmp_path, mounts=mounts))


def test_audit_log_scrubs_secrets(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "a.jsonl", secrets=[SECRET])
    log.write("launch", "s", argv=["docker", "--env", f"X={SECRET}"], note=f"value {SECRET}")
    text = (tmp_path / "a.jsonl").read_text()
    assert SECRET not in text and "[REDACTED]" in text


def test_audit_egress_records_denials_and_summary(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "a.jsonl")
    decisions: list[dict[str, Any]] = [
        {"event": "listening"},
        {"event": "decision", "allowed": True, "target": "api.x.com:443", "method": "CONNECT"},
        {"event": "decision", "allowed": True, "target": "api.x.com:443", "method": "CONNECT"},
        {
            "event": "decision",
            "allowed": False,
            "target": "evil.com:443",
            "reason": "host not in allowlist",
        },
        {"event": "closed", "target": "api.x.com:443"},
    ]
    audit_egress(log, "s", decisions)
    recs = read_audit(tmp_path / "a.jsonl")
    assert [r["event"] for r in recs] == ["egress_denied", "egress_summary"]
    assert recs[0]["target"] == "evil.com:443"
    assert recs[1]["allowed"] == {"api.x.com:443": 2} and recs[1]["denied"] == 1
