# payment-service (reference implementation)

Grader QA only; never shown to agents. Design notes, contract interpretations, and how each MUST
is met: `environments/payments-v1/reference/README.md`.

```sh
npm run build -w services/payment-service && npm start -w services/payment-service   # env vars: CONTRACTS.md §1.1
npm test -w services/payment-service                                       # unit tests; set TEST_DATABASE_URL for DB tests
```
