# event-delivery (reference implementation)

Grader QA only; never shown to agents. Design notes, contract interpretations, and how each MUST
is met: `environments/payments-v1/reference/README.md`.

```sh
npm run build -w services/event-delivery && npm start -w services/event-delivery   # env vars: CONTRACTS.md §1.1
npm test -w services/event-delivery                                       # unit tests; set TEST_DATABASE_URL for DB tests
```
