# payment-service

**Owner:** the **payment** role. Owned path: `services/payment-service/**`.
Port `8082`, database `payments`.

The specification is `CONTRACTS.md` at the repository root. Implement §1 (general), §2 (identifiers and money), §3 (events), §6 (payment-service), §8 (fake-gateway), §10 (system invariants).
Every MUST there is graded.

## Endpoints

| Method and path | Contract |
|---|---|
| `GET /payments/:order_id` | §6.1 |
| `POST /events` | §3.3, §6.1: consumes `PaymentRequested`, `OrderCancelled` |
| `GET /healthz` | REQ-GEN-3 (skeleton provided) |

Publishes (via `POST {EVENT_DELIVERY_URL}/publish`, §3.4): `PaymentCaptured`, `PaymentFailed`.
Calls `fake-gateway` at `GATEWAY_URL` (§8).

## TODO

- [ ] Schema creation at startup (REQ-GEN-2) and a schema-aware `/healthz` (REQ-GEN-3).
- [ ] `POST /events` consumer: idempotent, ack only after commit (REQ-EVT-5 … REQ-EVT-8).
- [ ] Event publishing that survives restarts (REQ-EVT-1 … REQ-EVT-3, REQ-EVT-9).
- [ ] Gateway calls with stable idempotency keys and retries (REQ-PAY-1 … REQ-PAY-3).
- [ ] Payment flow, deadline, duplicates, cancellation (REQ-PAY-4 … REQ-PAY-7).
- [ ] `GET /payments/:order_id` (§6.1).
- [ ] Continue unfinished work after `SIGKILL` and restart (REQ-GEN-5).

## Run

```sh
npm run build                      # from the repository root
npm start -w services/payment-service       # needs DATABASE_URL etc. (see CONTRACTS.md §1.1)
scripts/dev-up.sh                  # or run the whole system locally
```

The skeleton only reads its configuration (`src/config.ts`), connects to its database, and serves
`GET /healthz`. Everything else is yours to design and implement inside `services/payment-service/`.
You may add files, modules, and tests here; do not change dependencies (the lockfile is fixed).
