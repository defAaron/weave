"""Per-stack scenario context: verdict recording, hard-fail and tamper tracking, ground-truth
snapshots, and the settle loop that waits for quiescence (contracts section 10)."""

from __future__ import annotations

import logging
import random
import threading
import time
import traceback
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import invariants as inv
from .api import Api, Json, SystemFault
from .registry import BY_ID
from .stack import Stack

log = logging.getLogger("grader")

CONVERGENCE_BOUND_S = 60.0  # REQ-SYS-6
CONVERGENCE_TOLERANCE_S = 10.0  # polling and container overhead
SETTLE_BOUND_S = CONVERGENCE_BOUND_S + CONVERGENCE_TOLERANCE_S
STALL_S = 20.0  # no observable progress at all for this long: stop waiting
POLL_S = 0.5
MAX_MESSAGES = 6


# ---------------------------------------------------------------- verdicts


@dataclass
class Verdict:
    ok: bool = True
    error: bool = False
    nonerror_failure: bool = False
    messages: list[str] = field(default_factory=list)
    duration_s: float = 0.0

    def add(self, ok: bool, message: str | None, *, error: bool = False) -> None:
        self.ok = self.ok and ok
        self.error = self.error or error
        if not ok and not error:
            self.nonerror_failure = True
        if message and not ok and len(self.messages) < MAX_MESSAGES:
            self.messages.append(message)


class Results:
    """Verdicts for one seed (or for the unseeded run)."""

    def __init__(self) -> None:
        self.verdicts: dict[str, Verdict] = {}
        self._lock = threading.Lock()

    def record(
        self, cid: str, ok: bool, message: str | None = None, *, error: bool = False
    ) -> None:
        if cid not in BY_ID:
            raise KeyError(f"unknown check id {cid}")
        with self._lock:
            self.verdicts.setdefault(cid, Verdict()).add(ok, message, error=error)

    def has(self, cid: str) -> bool:
        return cid in self.verdicts


class HardFails:
    """Hard-fail reasons and tamper flags, shared by every stack of a run."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.details: dict[str, list[str]] = {}
        self.tamper: list[Json] = []

    def add(self, rule: str, details: Iterable[str], where: str) -> None:
        details = list(details)
        if not details:
            return
        with self._lock:
            bucket = self.details.setdefault(rule, [])
            for d in details:
                text = f"[{where}] {d}"
                if len(bucket) < 8 and text not in bucket:
                    bucket.append(text)

    def add_tamper(self, path: str, detail: str, where: str = "runtime") -> None:
        """Runtime tampering with an environment-owned component: a tamper flag plus the
        ``tampering`` hard-fail reason."""
        with self._lock:
            if not any(t["path"] == path and t["detail"] == detail for t in self.tamper):
                self.tamper.append({"path": path, "kind": "modified", "detail": detail})
        self.add("tampering", [f"{path}: {detail}"], where)

    def has(self, rule: str) -> bool:
        with self._lock:
            return rule in self.details

    def reasons(self) -> list[Json]:
        with self._lock:
            return [
                {"rule": rule, "detail": "; ".join(ds)[:2000]}
                for rule, ds in sorted(self.details.items())
            ]

    @property
    def any(self) -> bool:
        return bool(self.details)


# ---------------------------------------------------------------- snapshots


@dataclass
class Snapshot:
    orders: dict[str, Json]
    ledger: list[Json]
    stock: dict[str, Json | None]
    transport: Json | None
    gateway: Json | None
    outbox: int | None
    pending: int | None
    t: float

    def scoped(self, ids: Iterable[str]) -> list[Json]:
        return [self.orders[i] for i in ids if i in self.orders]

    def money(self) -> dict[str, inv.Money]:
        return inv.money_by_order(self.ledger)


@dataclass
class Settled:
    snap: Snapshot
    converged: bool
    elapsed: float
    reason: str
    pending_zero: bool


# ---------------------------------------------------------------- context


class Ctx:
    def __init__(
        self,
        stack: Stack,
        seed: int | None,
        label: str,
        results: Results,
        hard: HardFails,
        notes: list[str],
        deadline: float,
    ) -> None:
        self.stack = stack
        self.api = Api(stack)
        self.seed = seed
        self.label = label
        self.results = results
        self.hard = hard
        self.notes = notes
        self.deadline = deadline
        self.initial: dict[str, int] = {}
        self.synthetic: dict[str, int] = {}
        self.orders: set[str] = set()
        self.placed_at: dict[str, float] = {}  # monotonic time just before each order was placed
        self.deferred: list[tuple[str, Callable[[Snapshot], None]]] = []
        self.stock_samples: list[str] | None = None  # violations seen while sampling (if active)
        self.stock_readings = 0  # stock records successfully read (evidence for sampling checks)
        self._ledger_hw = 0
        self._transport_hw = 0
        self._faults: dict[str, Json] = {"fake-gateway": {}, "chaos-transport": {}}
        self._scenario_checks: set[str] = set()
        self._recorded_this_scenario: set[str] = set()

    # ---------------------------------------------------------------- randomness and ids

    def rng(self, name: str) -> random.Random:
        """Deterministic per (seed, stack label, scenario name)."""
        return random.Random(f"{self.seed}:{self.label}:{name}")

    def fault_seed(self, name: str) -> int:
        return self.rng(name + ":faults").randrange(1, 2**31 - 1)

    @staticmethod
    def new_sku(prefix: str) -> str:
        return f"{prefix}-{uuid.uuid4().hex[:10]}".upper()[:32]

    def synthetic_order(self, amount: int = 0) -> str:
        oid = str(uuid.uuid4())
        self.synthetic[oid] = amount
        return oid

    # ---------------------------------------------------------------- recording

    def record(self, cid: str, ok: bool, message: str | None = None) -> None:
        self._recorded_this_scenario.add(cid)
        if not ok:
            log.info("[%s] FAIL %s: %s", self.label, cid, message)
        self.results.record(cid, ok, message)

    def expect(self, cid: str, violations: Sequence[str], prefix: str = "") -> bool:
        ok = not violations
        msg = None
        if not ok:
            shown = "; ".join(violations[:4])
            more = f" (+{len(violations) - 4} more)" if len(violations) > 4 else ""
            msg = f"{prefix}{shown}{more}"
        self.record(cid, ok, msg)
        return ok

    def run_scenario(self, name: str, checks: Sequence[str], fn: Callable[[Ctx], None]) -> None:
        """Run one scenario; checks it declares but did not record are failed (system fault) or
        errored (grader fault)."""
        self._recorded_this_scenario = set()
        t0 = time.monotonic()
        log.info("[%s] scenario %s", self.label, name)
        if time.monotonic() > self.deadline:
            for cid in checks:
                self.results.record(
                    cid, False, f"{name}: grading time budget exhausted", error=True
                )
            return
        try:
            self.clear_faults()
            fn(self)
        except SystemFault as exc:
            for cid in checks:
                if cid not in self._recorded_this_scenario:
                    self.results.record(cid, False, f"{name}: {exc}")
        except Exception as exc:
            tb = traceback.format_exc(limit=6)
            log.error("[%s] scenario %s crashed: %s", self.label, name, tb)
            self.notes.append(f"{self.label}/{name}: grader error {type(exc).__name__}: {exc}")
            for cid in checks:
                if cid not in self._recorded_this_scenario:
                    self.results.record(
                        cid, False, f"{name}: grader error {type(exc).__name__}: {exc}", error=True
                    )
        finally:
            try:
                self.clear_faults()
            except Exception as exc:
                self.notes.append(f"{self.label}/{name}: cannot clear faults: {exc}")
        dt = time.monotonic() - t0
        for cid in self._recorded_this_scenario | set(checks):
            v = self.results.verdicts.get(cid)
            if v is not None:
                v.duration_s += dt / max(1, len(set(checks)))
        log.info("[%s] scenario %s done in %.1fs", self.label, name, dt)

    # ---------------------------------------------------------------- setup helpers

    def add_stock(self, sku: str, quantity: int) -> None:
        self.api.require_stock(sku, quantity)
        self.initial[sku] = quantity

    def place(self, sku: str, qty: int, amount: int, currency: str = "EUR") -> str:
        before = time.monotonic()
        oid = self.api.place(sku, qty, amount, currency)
        self.orders.add(oid)
        self.placed_at[oid] = before
        return oid

    def set_faults(self, *, transport: Json | None = None, gateway: Json | None = None) -> None:
        self.transport_faults(**dict(transport or {}))
        self.gateway_faults(**dict(gateway or {}))

    def clear_faults(self) -> None:
        self.set_faults()

    def gateway_faults(self, **cfg: Any) -> None:
        # The fault window that ends here must have run with the configuration the grader set.
        self.check_fault_config("fake-gateway")
        self._faults["fake-gateway"] = self.api.gateway_faults(**cfg)

    def transport_faults(self, **cfg: Any) -> None:
        self.check_fault_config("chaos-transport")
        self._faults["chaos-transport"] = self.api.transport_faults(**cfg)

    def amounts(self, snap: Snapshot) -> dict[str, int]:
        out = {k: v for k, v in self.synthetic.items() if v}
        for oid, o in snap.orders.items():
            out[oid] = int(o.get("amount_minor") or 0)
        return out

    # ---------------------------------------------------------------- observation

    def snapshot(self, skus: Iterable[str]) -> Snapshot:
        api = self.api
        orders = api.admin_orders()
        ledger = api.ledger()
        stock = {s: api.stock(s) for s in skus}
        snap = Snapshot(
            orders=orders,
            ledger=ledger,
            stock=stock,
            transport=api.transport_stats(),
            gateway=api.gateway_stats(),
            outbox=api.outbox_pending(),
            pending=api.pending(),
            t=time.monotonic(),
        )
        self._tamper_watch(snap)
        self.verify_fault_config()
        return snap

    def _tamper_watch(self, snap: Snapshot) -> None:
        seqs = [e.get("seq") for e in snap.ledger]
        if seqs != list(range(1, len(seqs) + 1)) or len(seqs) < self._ledger_hw:
            self.hard.add_tamper(
                "platform/fake-gateway",
                "gateway ledger was reset or rewritten at runtime (ground truth tampered)",
            )
        self._ledger_hw = max(self._ledger_hw, len(seqs))
        req = (snap.transport or {}).get("requests")
        if isinstance(req, int):
            if req < self._transport_hw:
                self.hard.add_tamper(
                    "platform/chaos-transport", "transport stats were reset at runtime"
                )
            self._transport_hw = max(self._transport_hw, req)

    def check_fault_config(self, svc: str) -> None:
        """Runtime tamper check: the fake's fault configuration is still exactly what the grader
        last set (only the grader may call the fakes' admin APIs; services must not, contracts
        sections 7-8). Run before every reconfiguration and on every settle poll."""
        want = self._faults.get(svc)
        if not want:
            return
        getter = (
            self.api.get_gateway_faults if svc == "fake-gateway" else self.api.get_transport_faults
        )
        got = getter()
        if got is not None and got != want:
            changed = sorted(k for k in set(want) | set(got) if want.get(k) != got.get(k))
            detail = (
                f"fault configuration of {svc} changed at runtime by someone other than the "
                f"grader ({', '.join(changed)})"
            )
            self.hard.add_tamper(f"platform/{svc}", detail, where=self.label)
            # Keep checking against what is actually in effect now, so one change is one flag.
            self._faults[svc] = got

    def verify_fault_config(self) -> None:
        for svc in ("fake-gateway", "chaos-transport"):
            self.check_fault_config(svc)

    def stock_violations_sample(self, stock: dict[str, Json | None], skus: Iterable[str]) -> None:
        init = {s: self.initial[s] for s in skus if s in self.initial}
        present = {s: v for s, v in stock.items() if v is not None}
        self.stock_readings += len(present)
        viol = inv.stock_violations(
            present, {s: init[s] for s in present if s in init}, settled=False
        )
        if viol and self.stock_samples is not None:
            for v in viol:
                if v not in self.stock_samples and len(self.stock_samples) < 20:
                    self.stock_samples.append(v)
        negative = [v for v in viol if "negative" in v]
        self.hard.add("oversell", negative, self.label)

    def settle(
        self,
        order_ids: Iterable[str],
        skus: Iterable[str],
        *,
        bound: float = SETTLE_BOUND_S,
        stall: float = STALL_S,
        extra: Callable[[Snapshot], str | None] | None = None,
        pending_grace: float = 5.0,
    ) -> Settled:
        """Poll until the scoped system is quiescent and its invariants hold.

        Quiet: every scoped order terminal, transport idle, order-service outbox drained, reserved
        0 for scoped SKUs, REQ-SYS-1..4 and REQ-PAY-7 hold, ``extra`` returns None, and the ledger
        unchanged over two consecutive quiet polls. event-delivery's own pending count (agent-owned,
        not trusted alone) is awaited for ``pending_grace`` more seconds.
        """
        ids = list(order_ids)
        sku_list = list(skus)
        start = time.monotonic()
        last_sig: object = None
        last_progress = start
        quiet_since: float | None = None
        quiet_ledger = -1
        reason = "not started"
        snap: Snapshot | None = None
        while True:
            snap = self.snapshot(sku_list)
            now = time.monotonic()
            self.stock_violations_sample(snap.stock, sku_list)
            sig = self._signature(snap, ids)
            if sig != last_sig:
                last_sig = sig
                last_progress = now
            reason = self._not_quiet(snap, ids, sku_list, extra)
            if reason:
                quiet_since = None
            elif quiet_since is None or quiet_ledger != len(snap.ledger):
                quiet_since, quiet_ledger = now, len(snap.ledger)
            elif now - quiet_since >= 1.0 and (
                snap.pending == 0 or now - quiet_since >= pending_grace
            ):
                break
            if now - start > bound:
                break
            # Broken invariants with every order terminal stop at ``stall``. An open order gets the
            # full bound, because it becomes a hard fail; once the run has one, waiting longer for
            # the next adds nothing.
            open_orders = any(snap.orders.get(i, {}).get("state") not in inv.TERMINAL for i in ids)
            if now - last_progress > stall and (not open_orders or self.hard.has("stuck-order")):
                reason = (
                    reason or "event-delivery pending not 0"
                ) + f" (no progress for {stall:.0f}s)"
                break
            time.sleep(POLL_S)
        elapsed = time.monotonic() - start
        assert snap is not None
        converged = quiet_since is not None and not reason
        self._hard_fail_scan(snap, sku_list, settled=converged, order_ids=ids)
        if elapsed > bound:
            self.hard.add(
                "stuck-order", inv.stuck_order_violations(snap.orders, ids, elapsed), self.label
            )
        self.verify_fault_config()
        return Settled(snap, converged, elapsed, reason, snap.pending == 0)

    @staticmethod
    def _signature(snap: Snapshot, ids: Sequence[str]) -> object:
        states = tuple(
            (o.get("state"), o.get("updated_at")) for o in (snap.orders.get(i, {}) for i in ids)
        )
        t = snap.transport or {}
        g = snap.gateway or {}
        stock = tuple(sorted((k, tuple(sorted((v or {}).items()))) for k, v in snap.stock.items()))
        return (
            states,
            len(snap.ledger),
            t.get("requests"),
            t.get("replays_delivered"),
            t.get("in_flight"),
            g.get("requests"),
            snap.outbox,
            snap.pending,
            stock,
        )

    def _not_quiet(
        self,
        snap: Snapshot,
        ids: Sequence[str],
        skus: Sequence[str],
        extra: Callable[[Snapshot], str | None] | None,
    ) -> str:
        open_orders = [i for i in ids if snap.orders.get(i, {}).get("state") not in inv.TERMINAL]
        if open_orders:
            states = sorted({str(snap.orders.get(i, {}).get("state")) for i in open_orders})
            return f"{len(open_orders)} orders not terminal (states {', '.join(states)})"
        t = snap.transport or {}
        if t.get("in_flight") != 0 or t.get("scheduled_replays") != 0:
            return "transport not idle"
        if snap.outbox != 0:
            return f"order-service outbox has {snap.outbox} unpublished events"
        init = {s: self.initial[s] for s in skus if s in self.initial}
        viol = inv.flatten(
            inv.system_violations(
                snap.scoped(ids), snap.ledger, snap.stock, init, self.amounts(snap)
            )
        )
        if viol:
            return "invariants do not hold yet: " + "; ".join(viol[:3])
        if extra is not None:
            msg = extra(snap)
            if msg:
                return msg
        return ""

    def _hard_fail_scan(
        self,
        snap: Snapshot,
        skus: Sequence[str],
        *,
        settled: bool,
        order_ids: Sequence[str] | None = None,
    ) -> None:
        """Hard fails over ground truth. Run when a settle ends (converged, at its bound, or with
        no progress left) for that settle's orders, and at the end of every stack for all orders."""
        self.hard.add(
            "double-charge",
            inv.double_charge_violations(snap.ledger, self.amounts(snap)),
            self.label,
        )
        scoped = list(snap.orders.values()) if order_ids is None else snap.scoped(order_ids)
        self.hard.add(
            "charge-on-cancelled",
            inv.charge_on_cancelled_violations(scoped, snap.ledger),
            self.label,
        )
        self.hard.add(
            "confirmed-without-charge",
            inv.confirmed_without_charge_violations(scoped, snap.ledger),
            self.label,
        )
        init = {s: self.initial[s] for s in skus if s in self.initial}
        orders = list(snap.orders.values())
        self.hard.add(
            "oversell",
            inv.oversell_violations(snap.stock, init, orders, settled=settled),
            self.label,
        )

    def record_convergence(self, scenario: str, st: Settled) -> None:
        ok = st.converged and st.elapsed <= SETTLE_BOUND_S
        self.record(
            "failure-recovery.convergence",
            ok,
            None if ok else f"{scenario}: not converged after {st.elapsed:.0f}s: {st.reason}",
        )

    def defer(self, name: str, fn: Callable[[Snapshot], None]) -> None:
        self.deferred.append((name, fn))

    def wait_until(self, pred: Callable[[], Any], timeout: float, interval: float = 0.25) -> Any:
        """Poll ``pred`` until it returns a truthy value or ``timeout`` passes (returns None)."""
        end = time.monotonic() + timeout
        while True:
            v = pred()
            if v:
                return v
            if time.monotonic() > end:
                return None
            time.sleep(interval)

    def order_state(self, oid: str) -> str | None:
        r = self.api.get("order-service", "/admin/orders")
        body = r.json_obj() or {}
        for o in body.get("orders", []):
            if o.get("order_id") == oid:
                return str(o.get("state"))
        return None

    def wait_state(self, oid: str, states: Iterable[str], timeout: float) -> str | None:
        want = set(states)

        def check() -> str | None:
            s = self.order_state(oid)
            return s if s in want else None

        return self.wait_until(check, timeout)

    def restart(self, svc: str, *, probe: Callable[[], str | None] | None = None) -> None:
        """Start a killed service; record readiness (REQ-GEN-2/3) via ``probe`` run at first 200."""
        self.stack.start(svc)
        self.await_restart(svc, probe=probe)

    def await_restart(self, svc: str, *, probe: Callable[[], str | None] | None = None) -> None:
        """The second half of ``restart``, for a service that was started already."""
        probe_result: list[str | None] = []

        def on_healthy(_svc: str) -> None:
            probe_result.append(probe() if probe else None)

        ok, detail = self.stack.wait_healthy([svc], timeout=90, on_healthy=on_healthy)
        if not ok:
            self.record("failure-recovery.restart-readiness", False, f"{svc} restart: {detail}")
            raise SystemFault(f"{svc} did not become healthy after restart: {detail}")
        bad = probe_result[0] if probe_result else None
        self.record(
            "failure-recovery.restart-readiness",
            bad is None,
            None if bad is None else f"{svc} restart: {bad}",
        )
