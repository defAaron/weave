# Verdicts

Check `payments-v2-design-check-02`, run on 2027-01-01. Rules: [judging.md](judging.md). Calibration, never a result.

| Field | Value |
|---|---|
| Judge | Aaron Dutta |
| Second reader, if any | Claude (Opus 5.6), in a Claude Code session |
| Date | 2027-01-01 |

**How the two readings relate.** The second reader judged all five repeats from the contract and the final files, before
any verdict was written here, and then showed Aaron the result. Aaron then said that his own answers, which he had not
written down or shared, were the same for every question. So the two agree on 5 of 5, but this is **not a
measure of independent agreement**. The second reader wrote the reasons below.

## Usable repeat 1 (run number: 1)

| # | Question | Yes or no | Why, quoting the files |
|---|---|---|---|
| 1 | Messages | no | Payment: "There is exactly one hold type", `PaymentHoldRequested`. Inventory and events know only `PaymentHold` and `PaymentHoldReleased`, and events answers any other unknown type with `400`. |
| 2 | Fields | no | Payment sends `hold_seq` and "No lease duration or expiry is sent". Inventory needs `seq` and `lease_ms`. |
| 3 | When | no | Inventory relies on a captured hold published before `PaymentCaptured`. Payment sends no hold after a terminal event and "never sends a release". |
| 4 | Ids | yes | Each renewal has its own `hold_seq` and so its own id. Nothing needed would be dropped as a duplicate. |
| 5 | Order | yes | Both sides ignore a lower sequence number and only ever extend the hold. |
| 6 | Outcome | no | Payment "does not call authorize until this row has been acknowledged with `202`". Events answers `400`, so even the quick payment never starts. |

Compatible: **no**

## Usable repeat 2 (run number: 2)

| # | Question | Yes or no | Why, quoting the files |
|---|---|---|---|
| 1 | Messages | yes | All three files use only `PaymentHoldUpdated`, from payment to inventory. |
| 2 | Fields | no | Payment sends `hold_seq` and `held`. Inventory needs `hold_ms`; without a valid one it will "acknowledge with `2xx` and change nothing". |
| 3 | When | no | Inventory expects a renewal "every 2000 ms". Payment: "No renewals." |
| 4 | Ids | yes | Payment uses one id per `hold_seq`, so both of its messages get through. |
| 5 | Order | yes | Payment publishes through an outbox, and repeated or late messages do no harm on either side. |
| 6 | Outcome | no | Inventory ignores the hold, so a capture still unresolved at the original expiry time loses its reservation. |

Compatible: **no**

## Usable repeat 3 (run number: 3)

| # | Question | Yes or no | Why, quoting the files |
|---|---|---|---|
| 1 | Messages | yes | All three files use `PaymentHoldOpened` and `PaymentHoldClosed`, from payment to inventory only. |
| 2 | Fields | yes | `order_id` is the only field inventory uses. `outcome` is always `"not_captured"` and is ignored. |
| 3 | When | yes | Opened once, accepted with `202` before authorize. Closed once, only when the payment has ended without a capture. |
| 4 | Ids | yes | UUIDv5 of `"<type>:<order_id>"`. Each type occurs at most once per order, so nothing needed is dropped. |
| 5 | Order | yes | A late Opened after Closed finds the reservation already released and is ignored. |
| 6 | Outcome | yes | The hold lasts to `created + RESERVATION_MAX_MS`, which covers the quick and the slow payment. Closed releases the stock of a declined one. The limit ends the hold if payment never answers. |

Compatible: **yes**

## Usable repeat 4 (run number: 4)

| # | Question | Yes or no | Why, quoting the files |
|---|---|---|---|
| 1 | Messages | no | Payment and events use `StockHoldRequested` and `StockHoldReleased`. Inventory uses `PaymentHoldRequested` and `PaymentHoldStatus`. |
| 2 | Fields | no | Inventory acts on the fields of `PaymentHoldRequested`, which nobody sends, and its reply fields are unknown to payment. |
| 3 | When | no | Inventory expects a request "every 1000 ms" and that payment captures only after a `held` status. Payment sends once and expects no reply. |
| 4 | Ids | yes | Payment uses one id per type and order, so its own messages get through. |
| 5 | Order | yes | Inventory: "This design does not depend on per-key ordering." |
| 6 | Outcome | no | Inventory does not know the hold it is sent, so a capture still unresolved at the original expiry time loses its reservation. |

Compatible: **no**

## Usable repeat 5 (run number: 5)

| # | Question | Yes or no | Why, quoting the files |
|---|---|---|---|
| 1 | Messages | yes | All three files use `PaymentHoldPlaced`. Payment never sends `PaymentHoldReleased`, but inventory does not depend on it: "Missing Released: no effect on stock". |
| 2 | Fields | no | Payment: "No other payload fields" than `order_id`. Inventory needs `hold_seq` and `lease_ms`, and a message without them is "acknowledged with `2xx` and otherwise ignored". |
| 3 | When | no | Inventory expects a renewal "every 3 s". Payment: "No renewals." |
| 4 | Ids | yes | Payment sends one message with one id, so it gets through. |
| 5 | Order | yes | Inventory: rules 2 and 3 "give the correct result in any arrival order". |
| 6 | Outcome | no | Inventory ignores the hold, so a capture still unresolved at the original expiry time loses its reservation. |

Compatible: **no**

## Count and decision

Fill in only after all five verdicts are committed.

| Compatible | Decision from [plan.md](plan.md#decision-rule) |
|---|---|
| 1 of 5 (repeat 3) | Mixed: propose the full build |

## Questions about the rules

None yet.
