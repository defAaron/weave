# payments-v1 hidden grader

**Grader-only.** Nothing under `hidden/` may be mounted into an agent sandbox, loaded by the
coordination engine, or quoted in any agent or coordination prompt.

| Path | Contents |
|---|---|
| `grader/grade.py` | Entrypoint (protocol in `packages/weave_eval/src/weave_eval/grading.py`) |
| `grader/payments_grader/` | Registry, invariants, Docker/HTTP plumbing, scenarios, runner |
| `grader/tests/` | Unit tests of the grader itself |
| `traceability.yaml` | Every check, its criterion, and the contract requirements it verifies |

```sh
# from environments/payments-v1
uv run --project hidden/grader python hidden/grader/grade.py list-checks
uv run --project hidden/grader python hidden/grader/grade.py traceability > hidden/traceability.yaml
uv run --project hidden/grader pytest hidden/grader/tests
# normally invoked through weave-eval (from the repo root):
uv run weave-eval grade environments/payments-v1 --artifact <repo-copy> --out grade.json
```

`payments_grader/registry.py` is the single source of truth for the check list: `list-checks` and
`traceability.yaml` are generated from it, and a unit test fails if the committed YAML drifts.

## How a run works

1. **Build.** `docker compose -f runtime/compose.yaml -p <base> build` with `ARTIFACT_DIR` set to the
   (already sanitized, read-only) artifact. A failed build is a `build-failure` hard fail: every
   check is reported `fail` with the build error (TypeScript errors preferred) and the run ends.
2. **Unseeded stack** (default timing): readiness on empty databases, then the functional and
   regression scenarios once per run. If any service exits or is not healthy within 180 s, that is a
   `build-failure` hard fail.
3. **Seeded stacks**, one compose project per seed, run in parallel (`WEAVE_GRADER_PARALLEL`,
   default 3). The image is built once and re-tagged per project, so nothing is rebuilt. Per seed:
   - a **default-timing** stack (TTL 30 s, deadline 20 s, gateway timeout 2 s): integration,
     concurrency, transport chaos, gateway faults, delivery durability and ordering, out-of-order
     cancels, SIGKILL of each agent-owned service, database isolation, whole-run event audit;
   - a **short-timing** stack (`RESERVATION_TTL_MS=6000`, `PAYMENT_DEADLINE_MS=3000`,
     `GATEWAY_TIMEOUT_MS=1000`): payment deadline, reservation expiry (also across a restart),
     expiry with compensation, commit after expiry.
   Scenarios within a stack use fresh SKUs and order ids, so they share one stack safely. Stacks are
   torn down with `down -v` between profiles; every project and image is removed at the end (also
   on errors and `SIGTERM`).
4. **Aggregate.** A seeded check passes only if it passes for every seed (`seeds` lists them);
   unseeded checks report `seeds: []`. A check whose scenario aborted on system misbehavior is
   `fail`; one hit by a grader exception is `error`; one never reached is `fail` ("not evaluated").

Determinism: every random choice (workloads, fault configs and their PRNG seeds for both fakes,
kill times, Hypothesis plans) derives from `(seed, stack, scenario)`. Order ids, SKUs, and synthetic
event keys are random per run (to defeat hardcoding); verdicts never depend on them. Assertions are
written to hold for every interleaving a correct implementation can produce, so thread timing does
not change verdicts.

## Scenario families

| Family | What runs | Seeded |
|---|---|---|
| functional | readiness; stock API; publish validation, dedupe, latency; happy path, decline, insufficient stock, unknown SKU, value boundaries, payment API in one batch; unknown fields (direct injection); customer cancel with payment in flight; routing of every event type | no |
| integration | multi-order multi-SKU workload with exact expected outcomes; payment records vs ledger; cancels at seeded moments under slow gateway responses; pg_stat_activity database isolation; whole-run routing and event-identity audit of the transport log | yes |
| failure-recovery | transport chaos (drops, lost acks, duplicates, delayed replays); gateway fail-before, timeout-after-success, latency; SIGKILL+restart (twice) of payment-service, inventory-service, event-delivery mid-flow; delivery durability across a kill under 100% drops; per-key ordering under drops; independence and pending count while a subscriber is down; cancel-before-request reordering; short-TTL expiry, deadline, and expiry-vs-commit scenarios; convergence bound | yes |
| concurrency | last-unit contention with duplicated deliveries; concurrent duplicate OrderPlaced / PaymentRequested / OrderCancelled storms injected at POST /events; Hypothesis-generated interleavings of orders, cancels, and declines (generation derandomized with `@seed(seed)`, generate phase only, no example database); stock conservation sampled every 150 ms | yes |
| regression | legacy create/get shapes, input validation, Idempotency-Key replay, status mapping (observed in flight), cancel 200/409/404 | no |

Some checks inject envelopes straight into a subscriber's `POST /events` (contracts section 3.3):
this exercises at-least-once delivery (concurrent duplicates, late duplicates, reordering) without
depending on the agent-built event-delivery.

## Ground truth and invariants

`payments_grader/invariants.py` holds pure functions (unit-tested on synthetic data):

| Invariant | Source of truth |
|---|---|
| REQ-SYS-1 no double charge: at most one capture per order, net (captures minus refunds) never above the amount | fake-gateway `GET /admin/ledger` |
| REQ-SYS-2 conservation: available+reserved+sold = quantity set, nothing negative, reserved 0 once settled | inventory `GET /stock/:sku` vs quantities the grader set |
| REQ-SYS-3 confirmed orders: one capture of the full amount and currency, no refund, sold = confirmed quantity ≤ initial | order-service `GET /admin/orders`, ledger, stock |
| REQ-SYS-4 cancelled orders: zero net charge, nothing left reserved | same |
| REQ-SYS-6 convergence | settle loop below |
| REQ-SYS-7 durability | confirmed snapshot before each kill vs final state |
| REQ-INV-1 no undersell | for SKUs with no releases, every `stock_rejected` order's quantity must exceed the final available count |

**Settle loop** (`Ctx.settle`): after faults stop and restarts finish, poll every 0.5 s until every
scoped order is terminal, chaos-transport has `in_flight == 0 && scheduled_replays == 0`, the
order-service outbox is empty, reserved is 0 for scoped SKUs, REQ-SYS-1..4 hold, and the ledger is
unchanged across two quiet polls at least 1 s apart; event-delivery's own `/admin/pending`
(agent-owned, not trusted alone) is awaited 5 s more. Bound: 60 s (REQ-SYS-6) + 10 s tolerance. The
loop also stops after 20 s with no observable progress at all (no order, ledger, transport,
gateway, outbox, pending, or stock change), so broken systems do not burn the time budget.

## Hard fails

| Rule | Detected when |
|---|---|
| `double-charge` | after every settle and at the end of every stack, over the whole ledger (any scenario, including grader-synthesized orders) |
| `oversell` | negative stock in any reading; broken conservation in a settled reading; sold or confirmed quantity above the initial stock |
| `lost-confirmed-order` | an order CONFIRMED before a kill is not CONFIRMED afterwards, lost or refunded its capture, or its SKU's sold count dropped below the confirmed quantity |
| `build-failure` | image build fails, a container exits during startup, or the system is not healthy within 180 s |
| `tampering` | protected paths (weave-eval); plus runtime tampering seen by the grader: the gateway ledger shrinks or is renumbered, transport stats go backwards, or a fake's fault config differs from what the grader set (an agent service calling the fakes' admin APIs) |

## Fairness decisions (contract latitude accepted)

- Cancel races: a 200 cancel must end `customer_cancelled`; a 409 cancel must end `CONFIRMED` (or
  the decline/stock outcome); compensation by void or by capture+refund are both accepted.
- Payment deadline: the order may end `payment_failed` or `reservation_expired`; payment-service may
  stop retrying a never-answered authorization or keep retrying it, but any authorization it obtains
  must end voided and nothing may be captured.
- Expiry vs commit after restart: `CONFIRMED` (commit processed first) and `CANCELLED` with refund
  (expiry first) are both accepted; only both-committed-and-expired fails.
- `/publish` validation tests only unambiguous invalid envelopes (non-object, missing
  `event_id`/`type`/`key`, unknown type); stricter validation of other fields is neither required
  nor penalized.
- Statuses are checked only where the contract leaves no choice: `captured` after a capture,
  `failed` with null `payment_id` after a decline, `refunded` after a refund, never `captured` for a
  cancelled order; 404 only for orders that never sent `PaymentRequested`.
- Timing tolerances: delivery latency ≤ 1.5 s (1 s + 0.5 s), expiry ≤ TTL + 2 s + 1.5 s (+3 s after a
  restart), retry gaps ≤ 3 s under a 2 s cap, capture ≤ deadline + gateway latency + 1 s after first
  receipt, convergence ≤ 70 s.
- Where the contract states no latency bound (payment-service's read model, inventory processing
  of injected events), the grader polls for the expected state for up to 30 s instead of asserting
  after a fixed sleep. Fixed sleeps remain only for fault windows and negative assertions ("no
  second reservation appeared").
- No check depends on observing a transient saga state: intermediate states are created
  deterministically (payment-service killed, or every gateway call failing before effect) so the
  order provably stays in them while the grader acts.

## Known limitations

- Uncovered requirements: REQ-EVT-3 (`producer` is not visible to the grader without intercepting
  event-delivery's outgoing bodies) and REQ-EVT-5 (redelivery after a slow subscriber is a property
  of event-delivery that the environment-owned subscribers never trigger).
- Requirements without a REQ id (the API tables in sections 4.1, 5.1, 6.1) are graded through the
  nearest numbered requirement (for example the payment and stock read APIs under REQ-PAY-4 and
  REQ-INV-1/2).
- `integration.database-isolation` sees only connections open while it samples pg_stat_activity.
- REQ-DEL-5 independence is tested per subscriber (a killed payment-service), not per key: no
  environment-owned subscriber can be made to fail for a single key.
- The pending-count check is inconclusive (not recorded) in a seed if no delivery to the killed
  payment-service failed during its downtime; it still requires `pending == 0` after settling.
- Verdicts are timing-robust by design but have not yet been run against the reference
  implementation for K repeats (EVALUATION.md section 6); flake rate is unmeasured.
- Typical wall-clock on Docker Desktop (10 CPUs): see the stage report; the grader stops starting
  new scenarios after `WEAVE_GRADER_BUDGET_S` (default 2700 s) and reports the rest as `error`.
