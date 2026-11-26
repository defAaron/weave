"""Black-box HTTP access to one running stack: legacy order API, agent-service APIs, admin APIs
of the environment-owned fakes, and direct event injection at a subscriber's POST /events."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from .invariants import event_id
from .stack import Stack, StackError

ROUTES: dict[str, frozenset[str]] = {
    "OrderPlaced": frozenset({"inventory-service"}),
    "StockReserved": frozenset({"order-service"}),
    "StockRejected": frozenset({"order-service"}),
    "ReservationExpired": frozenset({"order-service"}),
    "PaymentRequested": frozenset({"payment-service"}),
    "PaymentCaptured": frozenset({"order-service"}),
    "PaymentFailed": frozenset({"order-service"}),
    "StockCommitRequested": frozenset({"inventory-service"}),
    "StockCommitted": frozenset({"order-service"}),
    "StockCommitFailed": frozenset({"order-service"}),
    "OrderConfirmed": frozenset(),
    "OrderCancelled": frozenset({"inventory-service", "payment-service"}),
}
PRODUCERS: dict[str, str] = {
    "OrderPlaced": "order-service",
    "StockReserved": "inventory-service",
    "StockRejected": "inventory-service",
    "ReservationExpired": "inventory-service",
    "PaymentRequested": "order-service",
    "PaymentCaptured": "payment-service",
    "PaymentFailed": "payment-service",
    "StockCommitRequested": "order-service",
    "StockCommitted": "inventory-service",
    "StockCommitFailed": "inventory-service",
    "OrderConfirmed": "order-service",
    "OrderCancelled": "order-service",
}
SUBSCRIBERS = ("order-service", "payment-service", "inventory-service")

Json = dict[str, Any]


class SystemFault(Exception):
    """The system under test misbehaved in a way that prevents a check from continuing.

    Reported as a check failure (never as a grader error)."""


@dataclass
class Resp:
    status: int | None  # None: no response (connection error or timeout)
    body: Any
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status is not None and 200 <= self.status < 300

    def json_obj(self) -> Json | None:
        return self.body if isinstance(self.body, dict) else None


def now_rfc3339() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def envelope(
    event_type: str, order_id: str, payload: Mapping[str, Any] | None = None, **extra: Any
) -> Json:
    """A contract envelope (section 3.1) exactly as the producer of ``event_type`` would send it."""
    env: Json = {
        "event_id": event_id(event_type, order_id),
        "type": event_type,
        "key": order_id,
        "producer": PRODUCERS.get(event_type, "order-service"),
        "occurred_at": now_rfc3339(),
        "payload": {**(payload or {}), "order_id": order_id},
    }
    env.update(extra)
    return env


def new_id() -> str:
    return str(uuid.uuid4())


class Api:
    def __init__(self, stack: Stack) -> None:
        self.stack = stack
        self._local = threading.local()

    def _client(self) -> httpx.Client:
        c = getattr(self._local, "client", None)
        if c is None:
            c = httpx.Client(timeout=10.0)
            self._local.client = c
        return c

    def request(
        self,
        method: str,
        svc: str,
        path: str,
        *,
        json: Any = None,
        content: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float = 10.0,
    ) -> Resp:
        try:
            base = self.stack.url(svc)
        except StackError as exc:
            return Resp(None, None, str(exc))
        hdrs = dict(headers or {})
        kwargs: dict[str, Any] = {"headers": hdrs, "timeout": timeout}
        if content is not None:
            kwargs["content"] = content
            hdrs.setdefault("content-type", "application/json")
        elif json is not None:
            kwargs["json"] = json
        try:
            r = self._client().request(method, base + path, **kwargs)
        except httpx.HTTPError as exc:
            self.stack.forget_port(svc)
            return Resp(None, None, f"{type(exc).__name__}: {exc}")
        try:
            body: Any = r.json() if r.content else None
        except ValueError:
            body = r.text
        return Resp(r.status_code, body)

    def get(self, svc: str, path: str, **kw: Any) -> Resp:
        return self.request("GET", svc, path, **kw)

    def post(self, svc: str, path: str, **kw: Any) -> Resp:
        return self.request("POST", svc, path, **kw)

    # ---------------------------------------------------------------- legacy order API

    def create_order(
        self,
        sku: str,
        quantity: int,
        amount: int,
        currency: str = "EUR",
        *,
        customer: str | None = None,
        key: str | None = None,
    ) -> Resp:
        body = {
            "customer_id": customer or f"cust-{uuid.uuid4().hex[:12]}",
            "sku": sku,
            "quantity": quantity,
            "amount_minor": amount,
            "currency": currency,
        }
        headers = {"Idempotency-Key": key} if key else None
        return self.post("order-service", "/v1/orders", json=body, headers=headers)

    def place(self, sku: str, quantity: int, amount: int, currency: str = "EUR") -> str:
        r = self.create_order(sku, quantity, amount, currency)
        body = r.json_obj()
        if r.status != 201 or body is None or not isinstance(body.get("order_id"), str):
            raise SystemFault(f"POST /v1/orders failed: {r.status} {r.body!r} {r.error or ''}")
        return str(body["order_id"])

    def cancel(self, order_id: str) -> Resp:
        return self.post("order-service", f"/v1/orders/{order_id}/cancel")

    def admin_orders(self) -> dict[str, Json]:
        r = self.get("order-service", "/admin/orders", timeout=20)
        body = r.json_obj()
        if r.status != 200 or body is None:
            raise SystemFault(f"order-service /admin/orders unavailable: {r.status} {r.error}")
        return {str(o["order_id"]): o for o in body.get("orders", [])}

    def delivery_counts(self) -> Json | None:
        """order-service test-only delivery accounting (observation only, TRANSPORT_TOKEN)."""
        r = self.get("order-service", "/admin/deliveries")
        return r.json_obj() if r.status == 200 else None

    def outbox_pending(self) -> int | None:
        body = self.get("order-service", "/admin/outbox").json_obj()
        return body.get("pending") if body else None

    # ---------------------------------------------------------------- fakes

    def ledger(self) -> list[Json]:
        r = self.get("fake-gateway", "/admin/ledger", timeout=20)
        body = r.json_obj()
        if r.status != 200 or body is None:
            raise SystemFault(f"fake-gateway ledger unavailable: {r.status} {r.error}")
        return list(body.get("entries", []))

    def gateway_stats(self) -> Json | None:
        return self.get("fake-gateway", "/admin/stats").json_obj()

    def gateway_faults(self, **cfg: Any) -> Json:
        r = self.post("fake-gateway", "/admin/faults", json=cfg)
        if r.status != 200:
            raise RuntimeError(f"cannot configure gateway faults {cfg}: {r.status} {r.body!r}")
        return r.json_obj() or {}

    def get_gateway_faults(self) -> Json | None:
        return self.get("fake-gateway", "/admin/faults").json_obj()

    def transport_faults(self, **cfg: Any) -> Json:
        r = self.post("chaos-transport", "/admin/faults", json=cfg)
        if r.status != 200:
            raise RuntimeError(f"cannot configure transport faults {cfg}: {r.status} {r.body!r}")
        return r.json_obj() or {}

    def get_transport_faults(self) -> Json | None:
        return self.get("chaos-transport", "/admin/faults").json_obj()

    def transport_stats(self) -> Json | None:
        return self.get("chaos-transport", "/admin/stats").json_obj()

    def transport_log(self, since: int = 0) -> list[Json]:
        path = "/admin/log" + (f"?since={since}" if since else "")
        r = self.get("chaos-transport", path, timeout=20)
        body = r.json_obj()
        if r.status != 200 or body is None:
            raise RuntimeError(f"chaos-transport log unavailable: {r.status} {r.error}")
        return list(body.get("entries", []))

    # ---------------------------------------------------------------- agent services

    def set_stock(self, sku: str, quantity: int) -> Resp:
        return self.post(
            "inventory-service", "/admin/stock", json={"sku": sku, "quantity": quantity}
        )

    def require_stock(self, sku: str, quantity: int) -> None:
        deadline = time.monotonic() + 10
        while True:
            r = self.set_stock(sku, quantity)
            if r.status == 200:
                return
            if time.monotonic() > deadline:
                raise SystemFault(
                    f"POST /admin/stock {sku}={quantity} failed: {r.status} {r.body!r} {r.error}"
                )
            time.sleep(0.5)

    def stock(self, sku: str) -> Json | None:
        r = self.get("inventory-service", f"/stock/{sku}")
        return r.json_obj() if r.status == 200 else None

    def payment(self, order_id: str) -> Resp:
        return self.get("payment-service", f"/payments/{order_id}")

    def pending(self) -> int | None:
        r = self.get("event-delivery", "/admin/pending")
        body = r.json_obj()
        if r.status != 200 or body is None:
            return None
        p = body.get("pending")
        return p if isinstance(p, int) and not isinstance(p, bool) else None

    def publish(self, env: Json) -> Resp:
        return self.post("event-delivery", "/publish", json=env)

    def inject(self, svc: str, env: Json, *, retry_for: float = 10.0) -> Resp:
        """Deliver ``env`` straight to a subscriber's POST /events, at least once: retried (as
        event-delivery would) until acknowledged or ``retry_for`` seconds pass."""
        deadline = time.monotonic() + retry_for
        while True:
            r = self.post(svc, "/events", json=env, timeout=6)
            if r.ok or time.monotonic() > deadline:
                return r
            time.sleep(0.3)
