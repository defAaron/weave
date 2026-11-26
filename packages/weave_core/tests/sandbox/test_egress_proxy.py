"""Egress proxy policy and a real CONNECT round trip on localhost (no Docker)."""

from __future__ import annotations

import json
import socket
import socketserver
import threading
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest


def test_decide_allows_only_connect_to_allowlisted_host_on_443(proxy_module: ModuleType) -> None:
    decide = proxy_module.decide
    hosts = ["api.example.com"]
    ok = decide("CONNECT", "api.example.com:443", hosts)
    assert ok.allowed and ok.host == "api.example.com" and ok.port == 443
    assert decide("connect", "API.Example.COM.:443", hosts).allowed  # case, trailing dot
    denied = {
        ("CONNECT", "evil.example.com:443"): "host not in allowlist",
        ("CONNECT", "api.example.com.evil.com:443"): "host not in allowlist",
        ("CONNECT", "sub.api.example.com:443"): "host not in allowlist",
        ("CONNECT", "api.example.com:80"): "port 80 not allowed",
        ("CONNECT", "api.example.com:22"): "port 22 not allowed",
        ("CONNECT", "93.184.215.14:443"): "host not in allowlist",
        ("CONNECT", "api.example.com"): "malformed CONNECT target",
        ("CONNECT", "api.example.com:99999"): "malformed CONNECT target",
        ("CONNECT", "[::1]:443"): "host not in allowlist",
        ("GET", "http://api.example.com/"): "only CONNECT is permitted",
        ("POST", "api.example.com:443"): "only CONNECT is permitted",
    }
    for (method, target), reason in denied.items():
        d = decide(method, target, hosts)
        assert not d.allowed, (method, target)
        assert d.reason == reason, (method, target, d.reason)


def test_parse_authority(proxy_module: ModuleType) -> None:
    parse = proxy_module.parse_authority
    assert parse("a.b:443") == ("a.b", 443)
    assert parse("[::1]:8443") == ("::1", 8443)
    assert parse("::1:443") is None
    assert parse(":443") is None
    assert parse("a.b:") is None


class _Echo(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        while data := self.request.recv(4096):
            self.request.sendall(data.upper())


@pytest.fixture
def echo_server() -> Iterator[int]:
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Echo)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


def _request(proxy_port: int, raw: bytes) -> tuple[socket.socket, bytes]:
    sock = socket.create_connection(("127.0.0.1", proxy_port), timeout=5)
    sock.sendall(raw)
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = sock.recv(4096)
        if not chunk:
            break
        head += chunk
    return sock, head


def test_connect_round_trip_and_denials(
    proxy_module: ModuleType, echo_server: int, tmp_path: Path
) -> None:
    log_path = tmp_path / "decisions.jsonl"
    stream = log_path.open("a", encoding="utf-8")
    log = proxy_module.DecisionLog(stream)
    server = proxy_module.ProxyServer(("127.0.0.1", 0), ["127.0.0.1"], [echo_server], log)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        # Allowed: tunnel established, bytes relayed both ways (including bytes sent early).
        sock, head = _request(
            port, f"CONNECT 127.0.0.1:{echo_server} HTTP/1.1\r\n\r\nhello".encode()
        )
        assert head.startswith(b"HTTP/1.1 200")
        rest = head.partition(b"\r\n\r\n")[2]
        while len(rest) < 5:
            rest += sock.recv(4096)
        assert rest == b"HELLO"
        sock.sendall(b"again")
        assert sock.recv(4096) == b"AGAIN"
        sock.close()

        # Denied: host not allowlisted (same address, different name), plain HTTP, wrong port.
        for raw in (
            f"CONNECT localhost:{echo_server} HTTP/1.1\r\n\r\n".encode(),
            f"GET http://127.0.0.1:{echo_server}/ HTTP/1.1\r\nHost: x\r\n\r\n".encode(),
            b"CONNECT 127.0.0.1:443 HTTP/1.1\r\n\r\n",
        ):
            s, h = _request(port, raw)
            assert h.startswith(b"HTTP/1.1 403"), raw
            s.close()
    finally:
        server.shutdown()
        server.server_close()
        stream.close()

    records: list[dict[str, Any]] = [json.loads(x) for x in log_path.read_text().splitlines()]
    decisions = [r for r in records if r["event"] == "decision"]
    assert [d["allowed"] for d in decisions] == [True, False, False, False]
    assert decisions[1]["reason"] == "host not in allowlist"
    assert decisions[2]["reason"] == "only CONNECT is permitted"
    assert decisions[3]["reason"] == "port 443 not allowed"


def test_upstream_failure_is_502(proxy_module: ModuleType, tmp_path: Path) -> None:
    with socket.socket() as probe:  # a port with nothing listening
        probe.bind(("127.0.0.1", 0))
        dead_port = probe.getsockname()[1]
    log = proxy_module.DecisionLog(None)
    server = proxy_module.ProxyServer(("127.0.0.1", 0), ["127.0.0.1"], [dead_port], log)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        s, h = _request(
            server.server_address[1], f"CONNECT 127.0.0.1:{dead_port} HTTP/1.1\r\n\r\n".encode()
        )
        assert h.startswith(b"HTTP/1.1 502")
        s.close()
    finally:
        server.shutdown()
        server.server_close()
