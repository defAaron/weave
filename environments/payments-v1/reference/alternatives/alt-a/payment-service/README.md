# payment-service (alt-a alternative implementation)

Grader QA only; never shown to agents. A valid alternative to the reference payment-service: design
differences and the contract clauses that permit them are in
`environments/payments-v1/reference/alternatives/README.md`.

```sh
npm run build -w services/payment-service && npm start -w services/payment-service   # env vars: CONTRACTS.md §1.1
npm test -w services/payment-service                                    # unit tests (no database needed)
```
