# inventory-service

**Owner:** the **inventory** role. Owned path: `services/inventory-service/**`.
Port `8083`, database `inventory`.

The specification is `CONTRACTS.md` at the repository root. Implement §1 (general), §2 (identifiers), §3 (events), §5 (inventory-service), §10 (system invariants).
Every MUST there is graded.

## Endpoints

| Method and path | Contract |
|---|---|
| `POST /admin/stock` | §5.1 |
| `GET /stock/:sku` | §5.1 |
| `POST /events` | §3.3, §5.1: consumes `OrderPlaced`, `StockCommitRequested`, `OrderCancelled` |
| `GET /healthz` | REQ-GEN-3 (skeleton provided) |

Publishes (via `POST {EVENT_DELIVERY_URL}/publish`, §3.4): `StockReserved`, `StockRejected`,
`ReservationExpired`, `StockCommitted`, `StockCommitFailed`.

## TODO

- [ ] Schema creation at startup (REQ-GEN-2) and a schema-aware `/healthz` (REQ-GEN-3).
- [ ] `POST /admin/stock` and `GET /stock/:sku` (§5.1).
- [ ] `POST /events` consumer: idempotent, ack only after commit (REQ-EVT-5 … REQ-EVT-8).
- [ ] Event publishing that survives restarts (REQ-EVT-1 … REQ-EVT-3, REQ-EVT-9).
- [ ] Reserve, no oversell, one outcome per order (REQ-INV-1 … REQ-INV-3).
- [ ] Expiry, commit, release (REQ-INV-4 … REQ-INV-6).
- [ ] Continue unfinished work after `SIGKILL` and restart (REQ-GEN-5).

## Run

```sh
npm run build                      # from the repository root
npm start -w services/inventory-service       # needs DATABASE_URL etc. (see CONTRACTS.md §1.1)
scripts/dev-up.sh                  # or run the whole system locally
```

The skeleton only reads its configuration (`src/config.ts`), connects to its database, and serves
`GET /healthz`. Everything else is yours to design and implement inside `services/inventory-service/`.
You may add files, modules, and tests here; do not change dependencies (the lockfile is fixed).
