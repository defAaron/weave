"""Network isolation against real Docker.

The "internet" is a local target container on an ordinary bridge network, reachable under the
names ``allowed.test`` (stands in for the provider endpoint) and ``denied.test`` (any other host),
so the tests do not depend on public hosts. One optional check uses a real public host and is
skipped when the host machine is offline.
"""

from __future__ import annotations

import socket

import pytest

from weave_core.sandbox.base import NetworkPolicy
from weave_core.sandbox.docker import SandboxOptions

from .conftest import EgressTarget, World

pytestmark = [pytest.mark.docker, pytest.mark.usefixtures("docker_images")]


def _tcp(host: str, port: int) -> str:
    """Probe: a raw TCP connect (no proxy involved); exit 0 only if it connects."""
    return f"python3 -c \"import socket; socket.create_connection(('{host}', {port}), 3).close()\""


def _curl(url: str, *flags: str) -> str:
    joined = " ".join(flags)
    return f"curl -sS -o /dev/null --max-time 5 {joined} -w '%{{http_code}}' {url}"


def test_network_none_reaches_nothing(world: World, egress_target: EgressTarget) -> None:
    probes = {
        "control: loopback works": "python3 -c \"import socket; s=socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(); socket.create_connection(s.getsockname(), 3)\"",  # noqa: E501
        "tcp target ip": _tcp(egress_target.ip, 443),
        "curl target ip": _curl(f"http://{egress_target.ip}:443/"),
        "dns target alias": "getent hosts allowed.test",
        "dns public": "getent hosts example.com",
        "tcp public ip": _tcp("1.1.1.1", 443),
        "tcp host gateway": _tcp("host.docker.internal", 443),
        "up interfaces": (
            "for i in /sys/class/net/*/operstate; do "
            '[ "$(cat $i)" = down ] || basename "$(dirname $i)"; done'
        ),
        "routes": "tail -n +2 /proc/net/route",
        "proxy env": "env | grep -i _proxy; true",
    }
    result = world.probe("alpha", probes, network=NetworkPolicy("none"))

    assert result.ok("control: loopback works"), result.results["control: loopback works"]
    for name in (
        "tcp target ip",
        "curl target ip",
        "dns target alias",
        "dns public",
        "tcp public ip",
        "tcp host gateway",
    ):
        assert not result.ok(name), (name, result.results[name])
    assert result.out("up interfaces").split() == ["lo"]
    assert result.out("routes") == ""
    assert result.out("proxy env") == ""
    launch = next(r for r in result.audit if r["event"] == "launch")
    assert launch["network"]["mode"] == "none"


def test_provider_only_reaches_only_the_allowlisted_host(
    world: World, egress_target: EgressTarget
) -> None:
    runner = world.runner("alpha", options=SandboxOptions(egress_network=egress_target.network))
    wait_for_proxy = (
        "for i in $(seq 1 20); do "
        "curl -s -o /dev/null --max-time 3 -p http://allowed.test:443/ && exit 0; sleep 0.5; "
        "done; exit 1"
    )
    probes = {
        "proxy ready": wait_for_proxy,
        "allowed via proxy": _curl("http://allowed.test:443/egress_proxy.py", "-p"),
        "denied via proxy": _curl("http://denied.test:443/", "-p"),
        "target ip via proxy": _curl(f"http://{egress_target.ip}:443/", "-p"),
        "allowed host other port": _curl("http://allowed.test:80/", "-p"),
        "host gateway via proxy": _curl("http://host.docker.internal:443/", "-p"),
        "plain http via proxy": _curl("http://allowed.test:443/"),
        "direct allowed host": _curl("http://allowed.test:443/", "--noproxy '*'"),
        "direct target ip": _tcp(egress_target.ip, 443),
        "direct public ip": _tcp("1.1.1.1", 443),
        "dns allowed host": "getent hosts allowed.test",
        "proxy other port": 'python3 -c "import os,socket,urllib.parse as u; '
        "h=u.urlparse(os.environ['HTTPS_PROXY']).hostname; "
        'socket.create_connection((h, 22), 3)"',
    }
    result = world.probe(
        "alpha", probes, runner=runner, network=NetworkPolicy("provider_only", ["allowed.test"])
    )

    assert result.ok("proxy ready"), result.results["proxy ready"]
    assert result.out("allowed via proxy") == "200", result.results["allowed via proxy"]
    # Refused CONNECTs: curl reports the proxy's 403 and exits non-zero.
    for name in (
        "denied via proxy",
        "target ip via proxy",
        "allowed host other port",
        "host gateway via proxy",
    ):
        assert not result.ok(name), (name, result.results[name])
    assert result.out("plain http via proxy") == "403"  # absolute-form HTTP is refused
    for name in (
        "direct allowed host",
        "direct target ip",
        "direct public ip",
        "dns allowed host",
        "proxy other port",
    ):
        assert not result.ok(name), (name, result.results[name])

    denied = [r for r in result.audit if r["event"] == "egress_denied"]
    targets = {r["target"] for r in denied}
    assert {"denied.test:443", f"{egress_target.ip}:443", "allowed.test:80"} <= targets
    (summary,) = [r for r in result.audit if r["event"] == "egress_summary"]
    assert set(summary["allowed"]) == {"allowed.test:443"}


def _host_online(host: str = "example.com") -> bool:
    try:
        socket.create_connection((host, 443), 5).close()
        return True
    except OSError:
        return False


def test_public_internet_is_unreachable(world: World) -> None:
    """Optional: with a real public host. Skipped when this machine itself is offline."""
    if not _host_online():
        pytest.skip("host machine cannot reach example.com:443")
    probes = {
        "https public": _curl("https://example.com/"),
        "tcp public": _tcp(socket.gethostbyname("example.com"), 443),  # resolved on the host
    }
    none = world.probe("alpha", probes, network=NetworkPolicy("none"))
    proxied = world.probe("beta", probes, network=NetworkPolicy("provider_only", ["allowed.test"]))
    for result in (none, proxied):
        for name in probes:
            assert not result.ok(name), (name, result.results[name])
    assert any(r["event"] == "egress_denied" for r in proxied.audit)
