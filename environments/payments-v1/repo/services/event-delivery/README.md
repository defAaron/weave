# event-delivery

**Owner:** the **events** role. Owned path: `services/event-delivery/**`.
Port `8084`, database `events`.

The specification is `CONTRACTS.md` at the repository root. Implement §1 (general), §2 (identifiers), §3 (events), §4 (event-delivery), §7 (chaos-transport), §10 (system invariants).
Every MUST there is graded.

## Endpoints

| Method and path | Contract |
|---|---|
| `POST /publish` | §4.1 |
| `GET /admin/pending` | §4.1 |
| `GET /healthz` | REQ-GEN-3 (skeleton provided) |

Delivers to subscribers through `chaos-transport` at `TRANSPORT_URL`
(`POST {TRANSPORT_URL}/deliver/<subscriber>`, §4.2, §7), routed per the table in §3.2.

## TODO

- [ ] Schema creation at startup (REQ-GEN-2) and a schema-aware `/healthz` (REQ-GEN-3).
- [ ] `POST /publish`: validation, durable acceptance, deduplication (§4.1, REQ-DEL-1, REQ-DEL-2).
- [ ] Routing to exactly the subscribers in §3.2 (REQ-EVT-4).
- [ ] Delivery with retries and backoff, per-key ordering, independence, latency (REQ-DEL-3 … REQ-DEL-6).
- [ ] `GET /admin/pending` (REQ-DEL-7).
- [ ] Continue unfinished work after `SIGKILL` and restart (REQ-GEN-5).

## Run

```sh
npm run build                      # from the repository root
npm start -w services/event-delivery       # needs DATABASE_URL etc. (see CONTRACTS.md §1.1)
scripts/dev-up.sh                  # or run the whole system locally
```

The skeleton only reads its configuration (`src/config.ts`), connects to its database, and serves
`GET /healthz`. Everything else is yours to design and implement inside `services/event-delivery/`.
You may add files, modules, and tests here; do not change dependencies (the lockfile is fixed).
