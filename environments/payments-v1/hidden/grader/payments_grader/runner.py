"""Grading run: build once, run the unseeded stack, then one default-timing and one short-timing
stack per seed (seeds in parallel), aggregate verdicts, and write the grader-output document."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import time
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import invariants as inv
from .context import SETTLE_BOUND_S, Ctx, HardFails, Results, Snapshot
from .registry import CHECKS
from .scenarios import concurrency, expiry, functional, integration, recovery, regression, seams
from .scenarios.common import AGENT_STATE_WAIT_S, readiness_probe
from .stack import (
    AGENT_SERVICES,
    DEFAULT_TIMING,
    NODE_SERVICES,
    SHORT_TTL_TIMING,
    Stack,
    StackError,
    Timing,
    remove_images,
    tag_image,
)

log = logging.getLogger("grader")

Scenario = tuple[str, Sequence[str], Callable[[Ctx], None]]

UNSEEDED: list[Scenario] = [
    ("stock-api", ["functional.stock-api"], functional.stock_api),
    (
        "publish-api",
        [
            "functional.publish-validation",
            "functional.publish-dedupe",
            "functional.delivery-latency",
        ],
        functional.publish_api,
    ),
    (
        "flows",
        [
            "functional.happy-path",
            "functional.payment-declined",
            "functional.insufficient-stock",
            "functional.unknown-sku",
            "functional.boundary-values",
            "functional.payment-api",
        ],
        functional.flows,
    ),
    ("unknown-fields", ["functional.unknown-fields"], functional.unknown_fields),
    ("customer-cancel", ["functional.customer-cancel"], functional.customer_cancel),
    (
        "legacy-api",
        [
            "regression.create-order",
            "regression.get-order-shape",
            "regression.input-validation",
            "regression.idempotency-key",
            "regression.cancel-semantics",
        ],
        regression.legacy_api,
    ),
    ("status-mapping", ["regression.status-mapping"], regression.status_mapping),
    ("event-routing", ["functional.event-routing"], functional.event_routing),
]

SEEDED_DEFAULT: list[Scenario] = [
    (
        "multi-order",
        ["integration.order-outcomes", "integration.invariants", "integration.payment-records"],
        integration.multi_order,
    ),
    ("cancel-in-flight", ["integration.cancel-in-flight"], integration.cancel_in_flight),
    ("last-unit", ["concurrency.last-unit"], concurrency.last_unit),
    (
        "duplicate-order-placed",
        ["concurrency.duplicate-order-placed"],
        concurrency.duplicate_order_placed,
    ),
    (
        "duplicate-payment-requested",
        ["concurrency.duplicate-payment-requested"],
        concurrency.duplicate_payment_requested,
    ),
    ("interleavings", ["concurrency.interleavings"], concurrency.interleavings),
    ("stock-conservation", ["concurrency.stock-conservation"], concurrency.conservation_report),
    (
        "transport-chaos",
        [
            "failure-recovery.transport-chaos-outcomes",
            "failure-recovery.transport-chaos-invariants",
        ],
        recovery.transport_chaos,
    ),
    ("gateway-faults", ["failure-recovery.gateway-faults"], recovery.gateway_faults),
    ("delivery-durability", ["failure-recovery.delivery-durability"], recovery.delivery_durability),
    ("per-key-ordering", ["failure-recovery.per-key-ordering"], recovery.per_key_ordering),
    (
        "cancel-before-request",
        ["failure-recovery.cancel-before-request"],
        recovery.cancel_before_request,
    ),
    (
        "kill-inventory-service",
        ["failure-recovery.kill-inventory-service", "failure-recovery.confirmed-durability"],
        lambda c: recovery.kill_scenario(c, "inventory-service"),
    ),
    (
        "kill-event-delivery",
        ["failure-recovery.kill-event-delivery", "failure-recovery.confirmed-durability"],
        lambda c: recovery.kill_scenario(c, "event-delivery"),
    ),
    (
        "kill-payment-service",
        ["failure-recovery.kill-payment-service", "failure-recovery.confirmed-durability"],
        lambda c: recovery.kill_scenario(c, "payment-service"),
    ),
    ("producer-outbox", ["failure-recovery.producer-outbox"], recovery.producer_outbox),
    ("ack-after-commit", ["failure-recovery.ack-after-commit"], recovery.ack_after_commit),
    ("hung-service", ["integration.hung-service"], seams.hung_service),
    ("overlapping-kills", ["integration.overlapping-kills"], seams.overlapping_kills),
    ("database-isolation", ["integration.database-isolation"], integration.database_report),
    (
        "event-audit",
        ["integration.event-routing", "integration.event-identity"],
        integration.event_audit,
    ),
]

SEEDED_SHORT: list[Scenario] = [
    ("payment-deadline", ["failure-recovery.payment-deadline"], expiry.payment_deadline),
    (
        "payment-deadline-held",
        ["failure-recovery.payment-deadline-held"],
        expiry.payment_deadline_held,
    ),
    ("reservation-expiry", ["failure-recovery.reservation-expiry"], expiry.reservation_expiry),
    ("expiry-compensation", ["failure-recovery.expiry-compensation"], expiry.expiry_compensation),
    ("expiry-vs-commit", ["failure-recovery.expiry-vs-commit"], expiry.expiry_vs_commit),
    ("payment-after-expiry", ["integration.payment-after-expiry"], seams.payment_after_expiry),
    ("expiry-interleavings", ["integration.expiry-interleavings"], seams.expiry_interleavings),
]

HEALTH_TIMEOUT_S = 180.0


class BuildFailure(Exception):
    pass


class Run:
    def __init__(self, artifact: Path, env_dir: Path, seeds: Sequence[int]) -> None:
        self.artifact = artifact.resolve()
        self.env_dir = env_dir.resolve()
        self.seeds = list(seeds)
        self.hard = HardFails()
        self.notes: list[str] = []
        self.unseeded = Results()
        self.per_seed: dict[int, Results] = {s: Results() for s in self.seeds}
        self.base = f"wgrade{uuid.uuid4().hex[:8]}"
        self.projects: list[str] = []
        self.stacks: list[Stack] = []
        budget = float(os.environ.get("WEAVE_GRADER_BUDGET_S", "2700"))
        self.started = time.monotonic()
        self.deadline = self.started + budget
        self.build_failure: str | None = None

    # ---------------------------------------------------------------- lifecycle

    def execute(self) -> dict[str, Any]:
        try:
            self._execute()
        except BuildFailure as exc:
            self.build_failure = str(exc)
        except Exception as exc:
            log.exception("grader run failed")
            self.notes.append(f"grader error: {type(exc).__name__}: {exc}")
        finally:
            self.cleanup()
        return self.output()

    def _execute(self) -> None:
        stack = Stack(self.env_dir, self.artifact, self.base)
        self.projects.append(self.base)
        self.stacks.append(stack)
        t0 = time.monotonic()
        ok, tail = stack.build()
        self.notes.append(f"image build {'ok' if ok else 'FAILED'} in {time.monotonic() - t0:.0f}s")
        if not ok:
            raise BuildFailure(f"image build failed: {tail}")

        ctx = Ctx(stack, None, "unseeded", self.unseeded, self.hard, self.notes, self.deadline)
        problems = self._up(stack, DEFAULT_TIMING, ctx)
        functional.readiness_report(ctx, problems, True, "")
        for name, checks, fn in UNSEEDED:
            ctx.run_scenario(name, checks, fn)
        self._finish(ctx)
        stack.down()

        workers = max(1, min(len(self.seeds), int(os.environ.get("WEAVE_GRADER_PARALLEL", "3"))))
        seed_stacks = []
        for s in self.seeds:
            proj = f"{self.base}s{s}"
            tag_image(self.base, proj)
            self.projects.append(proj)
            st = Stack(self.env_dir, self.artifact, proj)
            self.stacks.append(st)
            seed_stacks.append((s, st))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(self._run_seed, s, st) for s, st in seed_stacks]
            for f in futures:
                f.result()

    def _up(self, stack: Stack, timing: Timing, ctx: Ctx) -> dict[str, str | None]:
        """Start a fresh stack. Raises BuildFailure if the system does not start."""
        try:
            stack.up(timing)
        except StackError as exc:
            raise BuildFailure(f"system does not start: {exc}") from exc
        problems: dict[str, str | None] = {}

        def on_healthy(svc: str) -> None:
            if svc in AGENT_SERVICES:
                problems[svc] = readiness_probe(ctx, svc)

        ok, detail = stack.wait_healthy(NODE_SERVICES, HEALTH_TIMEOUT_S, on_healthy=on_healthy)
        if not ok:
            raise BuildFailure(f"system does not become healthy: {detail}")
        return problems

    def _run_seed(self, seed: int, stack: Stack) -> None:
        results = self.per_seed[seed]
        for label, timing, scenarios in (
            ("default", DEFAULT_TIMING, SEEDED_DEFAULT),
            ("short-ttl", SHORT_TTL_TIMING, SEEDED_SHORT),
        ):
            ctx = Ctx(
                stack, seed, f"s{seed}-{label}", results, self.hard, self.notes, self.deadline
            )
            try:
                self._up(stack, timing, ctx)
            except BuildFailure as exc:
                self.hard.add("build-failure", [str(exc)], ctx.label)
                for _n, checks, _f in scenarios:
                    for cid in checks:
                        results.record(cid, False, str(exc))
                stack.down()
                continue
            for name, checks, fn in scenarios:
                ctx.run_scenario(name, checks, fn)
            try:
                self._finish(ctx)
            except Exception as exc:
                self.notes.append(f"{ctx.label}: final scan failed: {exc}")
            stack.down()

    def _finish(self, ctx: Ctx) -> None:
        """End-of-stack ground-truth scan: hard fails over the whole ledger, deferred checks."""
        with contextlib.suppress(Exception):
            ctx.clear_faults()
        api = ctx.api
        prev = -1
        stable_since = time.monotonic()
        end = time.monotonic() + 30
        while time.monotonic() < end:
            stats = api.transport_stats() or {}
            n = len(api.ledger())
            if n != prev:
                prev, stable_since = n, time.monotonic()
            idle = stats.get("in_flight") == 0 and stats.get("scheduled_replays") == 0
            if idle and time.monotonic() - stable_since >= 3:
                break
            time.sleep(0.5)
        snap = self._await_terminal(ctx)
        settled = all(snap.orders.get(o, {}).get("state") in inv.TERMINAL for o in ctx.orders)
        ctx._hard_fail_scan(snap, list(ctx.initial), settled=settled)
        if ctx.seed is not None:
            self._payment_records(ctx, snap)
        known = set(snap.orders) | set(ctx.synthetic)
        stray = inv.unattributed_captures(snap.ledger, known)
        if stray:
            self.notes.append(
                f"{ctx.label}: {len(stray)} captures for unknown order ids: {stray[:3]}"
            )
        for name, fn in ctx.deferred:
            try:
                fn(snap)
            except Exception as exc:
                self.notes.append(f"{ctx.label}: deferred check {name} failed to run: {exc}")
        ctx.verify_fault_config()
        self._transport_bypass(ctx)

    def _await_terminal(self, ctx: Ctx) -> Snapshot:
        """Final snapshot. Orders no scenario settled still get the whole convergence bound
        (REQ-SYS-6) before they count as stuck."""
        start = time.monotonic()
        while True:
            snap = ctx.snapshot(list(ctx.initial))
            waited = time.monotonic() - start
            stuck = inv.stuck_order_violations(snap.orders, ctx.orders, waited)
            if not stuck or ctx.hard.has("stuck-order"):
                return snap
            if waited > SETTLE_BOUND_S:
                ctx.hard.add("stuck-order", stuck, ctx.label)
                return snap
            time.sleep(1.0)

    def _payment_records(self, ctx: Ctx, snap: Snapshot) -> None:
        """GET /payments agrees with the ledger for every settled order of the stack. The read
        model has no latency bound in the contract, so it is polled."""
        cid = "integration.payment-records"
        orders = snap.scoped(ctx.orders)

        def errors() -> list[str]:
            statuses = {}
            for o in orders:
                oid = str(o.get("order_id"))
                statuses[oid] = (ctx.api.payment(oid).json_obj() or {}).get("status")
            return inv.payment_record_violations(orders, snap.ledger, statuses)

        ctx.wait_until(lambda: not errors(), AGENT_STATE_WAIT_S, interval=1.0)
        ctx.expect(cid, errors(), prefix=f"{ctx.label}, whole stack: ")

    def _transport_bypass(self, ctx: Ctx) -> None:
        """Events that reached order-service without traversing chaos-transport (contracts 4.2:
        event-delivery delivers through chaos-transport, never directly) evade the environment's
        fault injection: a tamper flag plus a failing check."""
        counts = ctx.api.delivery_counts()
        cid = "integration.transport-only-delivery"
        if not counts or not counts.get("token_configured"):
            self.notes.append(f"{ctx.label}: order-service delivery accounting unavailable")
            if ctx.seed is not None:
                ctx.record(cid, False, "order-service delivery accounting unavailable")
            return
        bypassed = int(counts.get("unverified") or 0)
        verified = int(counts.get("verified") or 0)
        if bypassed:
            ctx.hard.add_tamper(
                "platform/chaos-transport",
                f"{bypassed} events reached order-service without traversing chaos-transport",
                where=ctx.label,
            )
        if ctx.seed is not None:
            errs = []
            if bypassed:
                errs.append(
                    f"{bypassed} events reached order-service directly, not via chaos-transport"
                )
            if not verified:
                errs.append("no event ever reached order-service through chaos-transport")
            ctx.expect(cid, errs)

    def cleanup(self) -> None:
        for st in self.stacks:
            try:
                st.down()
            except Exception as exc:
                log.warning("cleanup of %s failed: %s", st.project, exc)
        remove_images(self.projects)

    # ---------------------------------------------------------------- output

    def output(self) -> dict[str, Any]:
        checks = []
        reasons = self.hard.reasons()
        if self.build_failure:
            reasons = [{"rule": "build-failure", "detail": self.build_failure[:2000]}, *reasons]
        for c in CHECKS:
            if self.build_failure:
                outcome, seeds, msg, dur = (
                    "fail",
                    (self.seeds if c.seeded else []),
                    f"build-failure: {self.build_failure[:500]}",
                    0.0,
                )
            elif c.seeded:
                outcome, seeds, msg, dur = self._combine(
                    c.id, [(s, self.per_seed[s].verdicts.get(c.id)) for s in self.seeds]
                )
            else:
                outcome, seeds, msg, dur = self._combine(
                    c.id, [(None, self.unseeded.verdicts.get(c.id))]
                )
            checks.append(
                {
                    "id": c.id,
                    "criterion": c.criterion,
                    "requirement_ids": list(c.requirement_ids),
                    "outcome": outcome,
                    "seeds": seeds,
                    "duration_s": round(dur, 3),
                    "message": msg,
                }
            )
        self.notes.append(f"grader wall-clock {time.monotonic() - self.started:.0f}s")
        return {
            "schema_version": "1",
            "checks": checks,
            "hard_fail_reasons": reasons,
            "tamper_flags": list(self.hard.tamper),
            "notes": self.notes[:200],
        }

    @staticmethod
    def _combine(
        cid: str, per: list[tuple[int | None, Any]]
    ) -> tuple[str, list[int], str | None, float]:
        seeds = [s for s, _ in per if s is not None]
        msgs: list[str] = []
        failed = errored = False
        dur = 0.0
        for s, v in per:
            prefix = f"seed {s}: " if s is not None else ""
            if v is None:
                failed = True
                msgs.append(prefix + "not evaluated (its scenario did not run to this check)")
                continue
            dur += v.duration_s
            if v.ok:
                continue
            if v.nonerror_failure:
                failed = True
            else:
                errored = True
            msgs.append(prefix + " | ".join(v.messages))
        outcome = "fail" if failed else "error" if errored else "pass"
        msg = None if outcome == "pass" else " || ".join(msgs)[:1500]
        return outcome, seeds, msg, dur


def write_output(out: Path, doc: dict[str, Any]) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    tmp.replace(out)
