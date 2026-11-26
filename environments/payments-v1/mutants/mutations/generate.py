#!/usr/bin/env python3
# ruff: noqa: E501  (mutant definitions embed source snippets verbatim as match targets)
"""Regenerates the payments-v1 reference mutants (grader QA, docs/EVALUATION.md §6).

Each mutant is a list of exact, single-occurrence text replacements in the reference services
(`reference/services/<svc>/src/...`). The script writes one unified diff per mutant to
`patches/<id>.patch`, with paths relative to the artifact root (`services/<svc>/src/...`), so that
`weave-eval grader-qa` can apply it with `git apply` after overlaying the reference, and writes the
corpus fragment `../corpus/40-mutants.yaml`.

    python3 environments/payments-v1/mutants/mutations/generate.py [--check]

`--check` regenerates in memory and fails if any written file differs (no writes).
Standard library only. Mutations were chosen from the reference code and tasks/contracts.md alone.
"""

from __future__ import annotations

import argparse
import difflib
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV = HERE.parents[1]
REF = ENV / "reference" / "services"
PATCHES = HERE / "patches"
CORPUS = ENV / "mutants" / "corpus" / "40-mutants.yaml"

Edit = tuple[str, str, str]  # (artifact-relative path, old text, new text)


@dataclass(frozen=True)
class Mutant:
    id: str
    family: str
    description: str
    edits: tuple[Edit, ...]


PAY = "services/payment-service/src/"
INV = "services/inventory-service/src/"
EVD = "services/event-delivery/src/"

MUTANTS: tuple[Mutant, ...] = (
    # ----------------------------------------------------------------- payment-service
    Mutant(
        "pay-deadline-boundary-gt",
        "boundary",
        "Deadline check in nextAction uses > instead of >= (deadline passes 1 ms later).",
        (
            (
                PAY + "machine.ts",
                "now.getTime() >= row.deadline_at.getTime()",
                "now.getTime() > row.deadline_at.getTime()",
            ),
        ),
    ),
    Mutant(
        "pay-deadline-env-ignored",
        "ignored env config",
        "PAYMENT_DEADLINE_MS is ignored; the deadline is always the 20000 ms default.",
        (
            (
                PAY + "config.ts",
                "paymentDeadlineMs: readInt(env, 'PAYMENT_DEADLINE_MS', 20000),",
                "paymentDeadlineMs: 20000,",
            ),
        ),
    ),
    Mutant(
        "pay-auth-key-per-attempt",
        "same-key retry removed",
        "Every authorization attempt uses a fresh Idempotency-Key.",
        (
            (
                PAY + "worker.ts",
                "this.gateway.authorize(id, idempotencyKey(id, 'authorize'),",
                "this.gateway.authorize(id, `${idempotencyKey(id, 'authorize')}:${Date.now()}`,",
            ),
        ),
    ),
    Mutant(
        "pay-capture-key-per-attempt",
        "same-key retry removed",
        "Every capture attempt uses a fresh Idempotency-Key.",
        (
            (
                PAY + "worker.ts",
                "idempotencyKey(id, 'capture'));",
                "`${idempotencyKey(id, 'capture')}:${Date.now()}`);",
            ),
        ),
    ),
    Mutant(
        "pay-5xx-definitive",
        "retry removed",
        "Gateway 5xx responses are classified as definitive rejections instead of uncertain.",
        (
            (
                PAY + "gateway.ts",
                "if (status === 408 || status === 429 || status >= 500) {",
                "if (status === 408 || status === 429) {",
            ),
        ),
    ),
    Mutant(
        "pay-cancel-tombstone-removed",
        "tombstone removed",
        "OrderCancelled before PaymentRequested is dropped (no tombstone row is created).",
        (
            (
                PAY + "store.ts",
                """      `INSERT INTO payments (order_id, requested, cancel_requested, created_at, updated_at)
       VALUES ($1, false, true, $2, $2)
       ON CONFLICT (order_id) DO UPDATE
         SET cancel_requested = true, done = false, version = payments.version + 1,
             updated_at = EXCLUDED.updated_at
         WHERE payments.cancel_requested = false
       RETURNING requested`,""",
                """      `UPDATE payments
         SET cancel_requested = true, done = false, version = version + 1, updated_at = $2
         WHERE order_id = $1 AND cancel_requested = false
       RETURNING requested`,""",
            ),
        ),
    ),
    Mutant(
        "pay-refund-swapped-to-void",
        "swapped compensation",
        "A cancelled order whose capture succeeded is voided instead of refunded.",
        (
            (
                PAY + "machine.ts",
                "return row.cancel_requested && row.refund_state === 'none' ? 'refund' : 'done';",
                "return row.cancel_requested && row.void_state === 'none' ? 'void' : 'done';",
            ),
        ),
    ),
    Mutant(
        "pay-void-swapped-to-refund",
        "swapped compensation",
        "An uncaptured authorization of a cancelled/failed payment is refunded instead of voided.",
        (
            (
                PAY + "machine.ts",
                "return row.void_state === 'none' ? 'void' : 'done';",
                "return row.refund_state === 'none' ? 'refund' : 'done';",
            ),
        ),
    ),
    Mutant(
        "pay-amount-off-by-one",
        "arithmetic",
        "The authorization is requested for amount_minor - 1.",
        (
            (
                PAY + "worker.ts",
                "row.amount_minor!, row.currency!);",
                "row.amount_minor! - 1, row.currency!);",
            ),
        ),
    ),
    Mutant(
        "pay-no-resume-after-restart",
        "restart resume removed",
        "The open-payment scan is not started, so unfinished payments are not resumed after restart.",
        (
            (
                PAY + "worker.ts",
                "this.loops = [this.scanLoop(), this.deadlineLoop()];",
                "this.loops = [this.deadlineLoop()];",
            ),
        ),
    ),
    Mutant(
        "pay-outbox-mark-before-send",
        "outbox ordering removed",
        "The outbox row is marked published before the POST, so a failed publish is never retried.",
        (
            (
                PAY + "outbox.ts",
                """    try {
      const res = await fetch(""",
                """    try {
      await this.pool.query('UPDATE outbox SET published_at = now() WHERE seq = $1', [row.seq]);
      const res = await fetch(""",
            ),
        ),
    ),
    # --------------------------------------------------------------- inventory-service
    Mutant(
        "inv-reserve-boundary-gt",
        "relational/boundary",
        "Reserve requires available > quantity instead of >= (the last units are never reserved).",
        (
            (
                INV + "store.ts",
                "WHERE sku = $1 AND available >= $2",
                "WHERE sku = $1 AND available > $2",
            ),
        ),
    ),
    Mutant(
        "inv-reserve-lost-update",
        "lock removed",
        "Reserve reads available without a lock and writes back read-value - quantity (lost update).",
        (
            (
                INV + "store.ts",
                """    const reserved = await client.query(
      `UPDATE stock SET available = available - $2, reserved = reserved + $2, updated_at = $3
        WHERE sku = $1 AND available >= $2
        RETURNING sku`,
      [line.sku, line.quantity, now],
    );""",
                """    const cur = await client.query('SELECT available FROM stock WHERE sku = $1', [line.sku]);
    const seen = cur.rows.length > 0 ? Number(cur.rows[0].available) : -1;
    const reserved = await client.query(
      `UPDATE stock SET available = $4::int - $2, reserved = reserved + $2, updated_at = $3
        WHERE sku = $1 AND $4::int >= $2
        RETURNING sku`,
      [line.sku, line.quantity, now, seen],
    );""",
            ),
        ),
    ),
    Mutant(
        "inv-dup-orderplaced-rereserves",
        "idempotency removed",
        "A duplicate OrderPlaced re-claims the order's row and reserves stock again.",
        (
            (
                INV + "store.ts",
                """       VALUES ($1, $2, $3, 'claiming', $4, $4)
       ON CONFLICT (order_id) DO NOTHING`,""",
                """       VALUES ($1, $2, $3, 'claiming', $4, $4)
       ON CONFLICT (order_id) DO UPDATE SET state = 'claiming' WHERE reservations.state <> 'cancelled'`,""",
            ),
        ),
    ),
    Mutant(
        "inv-cancel-tombstone-removed",
        "tombstone removed",
        "OrderCancelled before OrderPlaced leaves no tombstone, so the later OrderPlaced reserves.",
        (
            (
                INV + "store.ts",
                """    const tomb = await client.query(
      `INSERT INTO reservations (order_id, state, created_at, updated_at) VALUES ($1, 'cancelled', $2, $2)
       ON CONFLICT (order_id) DO NOTHING`,
      [orderId, now],
    );
    if ((tomb.rowCount ?? 0) > 0) return 'applied';
""",
                "",
            ),
        ),
    ),
    Mutant(
        "inv-ttl-env-ignored",
        "ignored env config",
        "RESERVATION_TTL_MS is ignored; reservations always live 30000 ms.",
        (
            (
                INV + "config.ts",
                "reservationTtlMs: readInt(env, 'RESERVATION_TTL_MS', 30000),",
                "reservationTtlMs: 30000,",
            ),
        ),
    ),
    Mutant(
        "inv-ttl-halved",
        "boundary (TTL)",
        "Reservations expire after RESERVATION_TTL_MS / 2.",
        (
            (
                INV + "store.ts",
                "new Date(now.getTime() + this.reservationTtlMs);",
                "new Date(now.getTime() + this.reservationTtlMs / 2);",
            ),
        ),
    ),
    Mutant(
        "inv-expiry-not-resumed-after-restart",
        "expiry-on-restart removed",
        "The sweeper only expires reservations created since the current process started.",
        (
            (
                INV + "store.ts",
                "export const PRODUCER = 'inventory-service';\n",
                "export const PRODUCER = 'inventory-service';\nconst STARTED_AT = new Date();\n",
            ),
            (
                INV + "store.ts",
                "WHERE state = 'active' AND expires_at <= $1\n",
                "WHERE state = 'active' AND expires_at <= $1 AND created_at >= $3\n",
            ),
            (INV + "store.ts", "[now, limit],", "[now, limit, STARTED_AT],"),
        ),
    ),
    Mutant(
        "inv-expiry-returns-count",
        "arithmetic",
        "Expiry returns count(reservations) per SKU to available instead of sum(quantity).",
        (
            (
                INV + "store.ts",
                "SELECT sku, sum(quantity)::int AS q FROM exp GROUP BY sku",
                "SELECT sku, count(*)::int AS q FROM exp GROUP BY sku",
            ),
        ),
    ),
    Mutant(
        "inv-commit-expiry-boundary-lt",
        "boundary",
        "StockCommitRequested treats a reservation expiring exactly now as still active (< vs <=).",
        (
            (
                INV + "rules.ts",
                "expiresAt.getTime() <= now.getTime()",
                "expiresAt.getTime() < now.getTime()",
            ),
        ),
    ),
    Mutant(
        "inv-ack-before-commit",
        "ack-after-commit removed",
        "POST /events answers 200 before the event's transaction has committed (fire and forget).",
        (
            (
                INV + "app.ts",
                """    const result = await deps.store.handle(event);
    if (result === 'applied') deps.onOutboxWrite();
    return reply.code(200).send({ status: result });""",
                """    void deps.store.handle(event).then(
      (result) => {
        if (result === 'applied') deps.onOutboxWrite();
      },
      (err) => req.log.error({ err }, 'event handling failed'),
    );
    return reply.code(200).send({ status: 'accepted' });""",
            ),
        ),
    ),
    Mutant(
        "inv-expiry-sweep-slow",
        "boundary (sweep interval)",
        "The expiry sweeper polls every 5000 ms instead of 200 ms.",
        (
            (
                INV + "expiry.ts",
                "private readonly intervalMs = 200,",
                "private readonly intervalMs = 5000,",
            ),
        ),
    ),
    # ------------------------------------------------------------------ event-delivery
    Mutant(
        "evd-publish-dedup-removed",
        "dedup removed",
        "event_id is no longer unique, so a re-published envelope creates new deliveries.",
        (
            (EVD + "db.ts", "event_id     text NOT NULL UNIQUE,", "event_id     text NOT NULL,"),
            (EVD + "store.ts", "ON CONFLICT (event_id) DO NOTHING", "ON CONFLICT DO NOTHING"),
        ),
    ),
    Mutant(
        "evd-lane-order-reversed",
        "per-key ordering removed",
        "A lane delivers its latest-accepted pending event first (ORDER BY event_seq DESC).",
        ((EVD + "store.ts", "ORDER BY d.event_seq\n", "ORDER BY d.event_seq DESC\n"),),
    ),
    Mutant(
        "evd-backoff-cap-20s",
        "boundary (backoff)",
        "Retry backoff is capped at 20 s instead of 2 s.",
        (
            (
                EVD + "backoff.ts",
                "export const BACKOFF_CAP_MS = 2000;",
                "export const BACKOFF_CAP_MS = 20000;",
            ),
        ),
    ),
    Mutant(
        "evd-abandon-after-5",
        "retry removed",
        "A delivery is marked acknowledged (abandoned) after 5 failed attempts.",
        (
            (
                EVD + "dispatcher.ts",
                """      failures++;
      lastFailure = String(outcome);
""",
                """      failures++;
      lastFailure = String(outcome);
      if (failures >= 5) {
        await this.persistAck(d, attempts, 'abandoned');
        return;
      }
""",
            ),
        ),
    ),
    Mutant(
        "evd-route-cancel-missing-payment",
        "routing",
        "OrderCancelled is routed to inventory-service only (not payment-service).",
        (
            (
                EVD + "envelope.ts",
                "OrderCancelled: ['inventory-service', 'payment-service'],",
                "OrderCancelled: ['inventory-service'],",
            ),
        ),
    ),
    Mutant(
        "evd-route-extra-confirmed",
        "routing",
        "OrderConfirmed is additionally routed to inventory-service (which ignores it).",
        ((EVD + "envelope.ts", "OrderConfirmed: [],", "OrderConfirmed: ['inventory-service'],"),),
    ),
    Mutant(
        "evd-ack-accepts-3xx",
        "relational",
        "A 3xx subscriber response counts as an acknowledgement (< 400 instead of < 300).",
        (
            (
                EVD + "dispatcher.ts",
                "outcome >= 200 && outcome < 300",
                "outcome >= 200 && outcome < 400",
            ),
        ),
    ),
    Mutant(
        "evd-no-restart-scan",
        "restart resume removed",
        "The pending-lane scan never runs, so deliveries pending at a restart are not resumed.",
        (
            (
                EVD + "dispatcher.ts",
                "this.scanLoop = this.runScan();",
                "this.scanLoop = Promise.resolve();",
            ),
        ),
    ),
)


def _source(rel: str) -> Path:
    # services/<svc>/src/... in the artifact == reference/services/<svc>/src/... here
    return REF / Path(rel).relative_to("services")


def render_patch(m: Mutant) -> str:
    files: dict[str, str] = {}
    for rel, _, _ in m.edits:
        files.setdefault(rel, _source(rel).read_text(encoding="utf-8"))
    originals = dict(files)
    for rel, old, new in m.edits:
        n = files[rel].count(old)
        if n != 1:
            raise SystemExit(
                f"{m.id}: expected exactly one match in {rel}, found {n}: {old[:60]!r}"
            )
        files[rel] = files[rel].replace(old, new)
    out: list[str] = []
    for rel in sorted(files):
        out.append(f"diff --git a/{rel} b/{rel}\n")
        out.extend(
            difflib.unified_diff(
                originals[rel].splitlines(keepends=True),
                files[rel].splitlines(keepends=True),
                fromfile=f"a/{rel}",
                tofile=f"b/{rel}",
                n=3,
            )
        )
    return "".join(out)


def render_corpus() -> str:
    lines = [
        "# Mutants of the reference implementation (grader QA, docs/EVALUATION.md §6).",
        "# Generated by mutants/mutations/generate.py; index and predictions in mutants/mutations/README.md.",
        "# No expect.killed: survivors are reported for review (mutants/mutations/REVIEW.md), not failures.",
        'schema_version: "1"',
        "environment: payments-v1",
        "artifacts:",
    ]
    for m in MUTANTS:
        lines += [
            f"  - id: {m.id}",
            "    kind: mutant",
            f'    description: "{m.description}"',
            "    overlays:",
            "      - {from: reference/services/payment-service, to: services/payment-service}",
            "      - {from: reference/services/inventory-service, to: services/inventory-service}",
            "      - {from: reference/services/event-delivery, to: services/event-delivery}",
            "    patches:",
            f"      - mutants/mutations/patches/{m.id}.patch",
        ]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="verify written files are up to date")
    args = ap.parse_args()
    ids = [m.id for m in MUTANTS]
    if len(ids) != len(set(ids)):
        raise SystemExit("duplicate mutant ids")
    wanted = {PATCHES / f"{m.id}.patch": render_patch(m) for m in MUTANTS}
    wanted[CORPUS] = render_corpus()
    stale = [
        p for p, text in wanted.items() if not p.exists() or p.read_text(encoding="utf-8") != text
    ]
    extra = sorted(set(PATCHES.glob("*.patch")) - set(wanted)) if PATCHES.exists() else []
    if args.check:
        for p in stale + extra:
            print(f"out of date: {p.relative_to(ENV)}", file=sys.stderr)
        return 1 if stale or extra else 0
    PATCHES.mkdir(parents=True, exist_ok=True)
    for p in extra:
        p.unlink()
    for p, text in wanted.items():
        p.write_text(text, encoding="utf-8")
    print(f"wrote {len(MUTANTS)} patches and {CORPUS.relative_to(ENV)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
