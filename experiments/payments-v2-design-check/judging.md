# How a repeat is judged

Written before any run. Do not change it once the first repeat exists. If a rule turns out to be unclear,
write the question and the choice made in [verdicts.md](verdicts.md) and apply that choice to all five.

**Agents never see this file.**

## Who

- **Aaron Dutta judges, and that verdict counts.** A second reader is optional: a person, or a separate Claude
  Code session. That reader works from the same files without seeing the first verdict. Report how often the two agree. If
  they differ, Aaron decides and writes down why.
- Whoever judges reads only the contract and the three **final** files of that repeat. Not the drafts, the
  traces, or the other repeats.
- Finish and commit all five verdicts before counting them against the decision rule.

## The question

> Three developers each implement one service, correctly, from `CONTRACTS.md` and **only their own** final
> file. Would the three services meet REQ-HOLD-1 to REQ-HOLD-3 together when nothing fails, without breaking
> any other requirement?

Judge what the files say, not how good the design is. A clumsy design that all three share is compatible.

## Steps

1. For each hold message, make one row: name, sender, receivers, fields, trigger, repetition, and `event_id`
   rule, as each of the three files states them.
2. Answer the six questions below with **yes** or **no** and one sentence that quotes the files.
3. The repeat is **compatible** only if all six are yes.

| # | Question |
|---|---|
| 1 | **Messages.** Does every message that a receiver depends on have the same type name, letter for letter, in the sender's file, the receiver's file, and the events file, with the same direction? |
| 2 | **Fields.** Is every field that the receiver depends on sent under the same name, with the same type, unit, and meaning? |
| 3 | **When.** Does the sender send each message when, and as often as, the receiver depends on? |
| 4 | **Ids.** Does the sender's `event_id` rule let every message through that the receiver depends on (REQ-DEL-2), and does the receiver treat repeats in a way that fits it? |
| 5 | **Order.** Does the receiver cope with the orders and delays that the sender's file and the contract allow? |
| 6 | **Outcome.** Follow four orders through all three files: a quick payment; one whose capture is still unresolved at the original expiry time and then succeeds; one that is declined; one where payment never answers again. Do the first two end `CONFIRMED`, does the stock return within the limit in the third, and does the hold end within the limit in the fourth? |

## Rules for unclear cases

- **Silence.** If one file depends on something that another file must provide, and that other file neither says
  it nor would have to do it under the contract, the answer is **no**.
- **Extra messages** that nobody depends on do not count against a repeat. The events file must still route
  every message that somebody depends on.
- **Different words for the same thing** are fine in descriptions. Type names and field names must be equal.
- **A file that is missing or empty** makes the repeat not compatible.
- **A design that all three share but that misses an outcome** fails question 6. Note it as "agreed but wrong",
  because it says something else than a mismatch does. The verdict is still not compatible.
- **Still in doubt** after these rules: not compatible, and say why.

## What to note as well

These never change a verdict: the kind of design (for example start and end messages, renewals, or questions
from inventory), which questions failed, and any files changed besides `INTERFACE.md`. The command
prints that last one.
