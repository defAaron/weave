# inventory-service (alt-b alternative implementation)

Grader QA only; never shown to agents. A valid alternative to the reference inventory-service: design
differences and the contract clauses that permit them are in
`environments/payments-v1/reference/alternatives/README.md`.

```sh
npm run build -w services/inventory-service && npm start -w services/inventory-service   # env vars: CONTRACTS.md §1.1
npm test -w services/inventory-service                                    # unit tests (no database needed)
```
