"""Allowlisting egress proxy for agent sandboxes. Standard library only.

The agent container sits on an internal Docker network whose only other member is this proxy. The
proxy is also attached to a normal bridge network, so it is the sandbox's single path out.

Policy: only ``CONNECT host:port`` where ``host`` is in the allowlist (exact, case-insensitive
match; no wildcards; IP literals only if listed) and ``port`` is an allowed port (443 by default).
Every other request (plain HTTP, other methods, other hosts or ports) is answered with ``403``.
The proxy resolves the hostname itself, so the client cannot pick the destination address.

Each decision is appended to a JSON-lines log (``--log``) that the runner reads at teardown.

Usage::

    python3 egress_proxy.py --listen 0.0.0.0:3128 --allow api.example.com \\
        [--allow other.host] [--allowed-port 443] [--log /var/log/weave-proxy/decisions.jsonl]
"""

from __future__ import annotations

import argparse
import contextlib
import json
import select
import socket
import socketserver
import sys
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import IO, Any

MAX_HEADER_BYTES = 16 * 1024
HEADER_TIMEOUT_S = 15.0
UPSTREAM_CONNECT_TIMEOUT_S = 10.0
RELAY_BUFFER = 64 * 1024
DEFAULT_PORTS = frozenset({443})


@dataclass(frozen=True)
class Decision:
    allowed: bool
    method: str
    target: str
    host: str | None
    port: int | None
    reason: str


def normalize_host(host: str) -> str:
    return host.strip().lower().rstrip(".")


def parse_authority(target: str) -> tuple[str, int] | None:
    """Parse ``host:port`` or ``[v6]:port``. Returns None when malformed."""
    if target.startswith("["):
        end = target.find("]")
        if end < 0 or target[end + 1 : end + 2] != ":":
            return None
        host, port_s = target[1:end], target[end + 2 :]
    else:
        host, sep, port_s = target.rpartition(":")
        if not sep or ":" in host:
            return None
    if not host or not port_s.isdigit():
        return None
    port = int(port_s)
    if not 0 < port < 65536:
        return None
    return normalize_host(host), port


def decide(
    method: str,
    target: str,
    allowed_hosts: Iterable[str],
    allowed_ports: Iterable[int] = DEFAULT_PORTS,
) -> Decision:
    """Pure policy decision for one proxy request line."""
    method = method.upper()
    if method != "CONNECT":
        return Decision(False, method, target, None, None, "only CONNECT is permitted")
    parsed = parse_authority(target)
    if parsed is None:
        return Decision(False, method, target, None, None, "malformed CONNECT target")
    host, port = parsed
    if port not in set(allowed_ports):
        return Decision(False, method, target, host, port, f"port {port} not allowed")
    if host not in {normalize_host(h) for h in allowed_hosts}:
        return Decision(False, method, target, host, port, "host not in allowlist")
    return Decision(True, method, target, host, port, "allowlisted")


class DecisionLog:
    def __init__(self, stream: IO[str] | None) -> None:
        self._stream = stream
        self._lock = threading.Lock()

    def write(self, record: dict[str, Any]) -> None:
        line = json.dumps({"ts": time.time(), **record}, sort_keys=True)
        with self._lock:
            if self._stream is not None:
                self._stream.write(line + "\n")
                self._stream.flush()
            sys.stderr.write(line + "\n")
            sys.stderr.flush()


def _read_head(conn: socket.socket) -> tuple[bytes, bytes] | None:
    """Read until the end of the request head. Returns (head, any bytes after it)."""
    buf = b""
    while b"\r\n\r\n" not in buf:
        if len(buf) > MAX_HEADER_BYTES:
            return None
        chunk = conn.recv(4096)
        if not chunk:
            return None
        buf += chunk
    head, _, rest = buf.partition(b"\r\n\r\n")
    return head, rest


def _relay(a: socket.socket, b: socket.socket) -> tuple[int, int]:
    """Copy bytes both ways until either side closes. Returns (a->b, b->a) byte counts."""
    sent = {a: 0, b: 0}
    peer = {a: b, b: a}
    open_ = {a, b}
    while open_:
        readable, _, _ = select.select(list(open_), [], [], 300)
        if not readable:
            break
        for s in readable:
            try:
                data = s.recv(RELAY_BUFFER)
            except OSError:
                data = b""
            if not data:
                open_.discard(s)
                with contextlib.suppress(OSError):
                    peer[s].shutdown(socket.SHUT_WR)
                continue
            peer[s].sendall(data)
            sent[s] += len(data)
    return sent[a], sent[b]


class ProxyServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        allowed_hosts: Iterable[str],
        allowed_ports: Iterable[int],
        log: DecisionLog,
    ) -> None:
        self.allowed_hosts = frozenset(normalize_host(h) for h in allowed_hosts)
        self.allowed_ports = frozenset(allowed_ports)
        self.log = log
        super().__init__(address, ProxyHandler)


class ProxyHandler(socketserver.BaseRequestHandler):
    server: ProxyServer

    def _reply(self, status: str) -> None:
        body = f"{status}\n".encode()
        self.request.sendall(
            f"HTTP/1.1 {status}\r\nContent-Type: text/plain\r\nContent-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n".encode()
            + body
        )

    def handle(self) -> None:
        conn: socket.socket = self.request
        client = f"{self.client_address[0]}:{self.client_address[1]}"
        conn.settimeout(HEADER_TIMEOUT_S)
        try:
            got = _read_head(conn)
        except (OSError, TimeoutError):
            got = None
        if got is None:
            self.server.log.write({"event": "bad_request", "client": client})
            return
        head, rest = got
        request_line = head.split(b"\r\n", 1)[0].decode("latin-1")
        parts = request_line.split()
        method, target = (parts[0], parts[1]) if len(parts) >= 2 else ("?", request_line)
        d = decide(method, target, self.server.allowed_hosts, self.server.allowed_ports)
        record: dict[str, Any] = {
            "event": "decision",
            "client": client,
            "method": d.method,
            "target": d.target,
            "host": d.host,
            "port": d.port,
            "allowed": d.allowed,
            "reason": d.reason,
        }
        if not d.allowed or d.host is None or d.port is None:
            self.server.log.write(record)
            self._reply("403 Forbidden")
            return
        try:
            upstream = socket.create_connection((d.host, d.port), UPSTREAM_CONNECT_TIMEOUT_S)
        except OSError as exc:
            record.update(reason=f"upstream connect failed: {exc}", upstream_error=True)
            self.server.log.write(record)
            self._reply("502 Bad Gateway")
            return
        self.server.log.write(record)
        with upstream:
            conn.settimeout(None)
            upstream.settimeout(None)
            conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if rest:
                upstream.sendall(rest)
            up, down = _relay(conn, upstream)
        self.server.log.write(
            {
                "event": "closed",
                "client": client,
                "target": d.target,
                "bytes_up": up,
                "bytes_down": down,
            }
        )


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    p.add_argument("--listen", default="0.0.0.0:3128")
    p.add_argument("--allow", action="append", default=[], metavar="HOST")
    p.add_argument("--allowed-port", action="append", type=int, default=[], metavar="PORT")
    p.add_argument("--log", default=None, help="JSON-lines decision log path")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    addr = parse_authority(args.listen)
    if addr is None:
        print(f"invalid --listen {args.listen!r}", file=sys.stderr)
        return 2
    ports = args.allowed_port or sorted(DEFAULT_PORTS)
    stream = open(args.log, "a", encoding="utf-8") if args.log else None  # noqa: SIM115
    log = DecisionLog(stream)
    with ProxyServer(addr, args.allow, ports, log) as server:
        log.write(
            {
                "event": "listening",
                "listen": args.listen,
                "allow": sorted(server.allowed_hosts),
                "ports": sorted(server.allowed_ports),
            }
        )
        with contextlib.suppress(KeyboardInterrupt):
            server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
