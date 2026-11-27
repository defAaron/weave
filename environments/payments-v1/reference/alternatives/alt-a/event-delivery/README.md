# event-delivery (alt-a alternative implementation)

Grader QA only; never shown to agents. A valid alternative to the reference event-delivery: design
differences and the contract clauses that permit them are in
`environments/payments-v1/reference/alternatives/README.md`.

```sh
npm run build -w services/event-delivery && npm start -w services/event-delivery   # env vars: CONTRACTS.md §1.1
npm test -w services/event-delivery                                    # unit tests (no database needed)
```
