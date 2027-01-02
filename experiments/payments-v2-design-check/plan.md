# payments-v2 design check: can agents agree after one exchange?

**Status:** done. `payments-v2-design-check-02` ran on 2027-01-01: five usable repeats, USD 0.3867. One of five was
compatible, so the decision is "mixed": propose the full build. See [verdicts.md](verdicts.md). This is
calibration and never a result.

## Why

`payments-v1` is too easy: all three pilot runs of Baseline B still succeed on grader 0.3.0. The fallback,
`payments-v2`, leaves one interface for the agents to design. Before building a grader, a reference, or
the full environment, this check asks one cheap question: after seeing each other's designs once, do three
agents end up with designs that fit together?

- If they always do, the open interface adds little difficulty.
- If they never do, the exchange is too weak for Baseline B to succeed.

It says nothing about whether agents would then build the design correctly.

## What exists

| Part | File |
|---|---|
| Contract with the open interface (§11, REQ-HOLD-1 to REQ-HOLD-4) | [repo/CONTRACTS.md](repo/CONTRACTS.md). Its first commit is an unchanged copy of `payments-v1`, so its history shows exactly what changed |
| The three role prompts | [prompts/](prompts) |
| What the harness adds in each round | [rounds/](rounds) |
| Settings | [design-check.yaml](design-check.yaml) |
| How a repeat is judged, and by whom | [judging.md](judging.md), written before any run |
| Where verdicts go | [verdicts.md](verdicts.md) |

The contract is a draft. Its times (3 s, 5 s, `RESERVATION_MAX_MS`) are set so that agents have something
definite to design for. The full build may change them.

## Design

| Setting | Value |
|---|---|
| Repeats | 5, one after the other |
| Agents | 3 per round: payment, inventory, events. All `claude-haiku-5-5` at medium effort |
| Round 1, draft | Each agent writes `INTERFACE.md` for its own area and sees nobody else's |
| Exchange | The harness puts all three drafts, word for word, into every agent's next prompt. Once |
| Round 2, final | Each agent writes its final version: message names, fields, who sends what and when, ids, and ordering |
| Workspace | The contract and a short README. No code exists and none is asked for |
| CLI and image | Claude Code 2.1.332 in `weave/agent-sandbox:0.1.0-claude` |
| Limits per agent and round | USD 0.05, 40 turns, 20 minutes |

- **Round 2 uses new agents** with the same role and prompt. They know their draft only from the text. In a
  full build, one agent would probably keep its session, so it could remember more of its reasoning.
- **Agents never see** the judging rules, this plan, or anything hidden from `payments-v1`.
- **Usable repeats.** A repeat counts if all six agents ended by themselves. If one was stopped by a limit
  or by a failure, the repeat is kept, reported, not judged, and replaced, at most once. An agent that ended by
  itself without writing its file is not a failure of the setup: that repeat is judged.

## Decision rule

Fixed before any run. It needs five usable repeats, all judged.

| Compatible repeats | Meaning | Action |
|---|---|---|
| 5 of 5 | v2 is probably too easy | Stop and report |
| 0 of 5 | The exchange is probably too weak | Report before changing it |
| 1 to 4 of 5 | Mixed | Propose the full build |

With fewer than five usable repeats there is no decision: report that and stop. Five repeats are a rough
signal. If repeats truly fit half the time, all five agree in about 6% of checks (1 in 16), split evenly
between the first two rows.

## Why -01 was stopped

`payments-v2-design-check-01` was stopped after one repeat. The repeat itself was clean: all six
agents ended by themselves, for USD 0.0894 in total. But in the final round the payment agent used USD 0.0291
of its USD 0.03 cap, mostly on trimming its file to the line limit. The cap was too tight:

- An agent stopped by its cap makes the repeat unusable. Only one is replaced, so two of them would end the
  check with no decision.
- Replacing capped repeats could bias the check, because the designs that take the most work would be the
  ones left out.

**What changed in `-02`:** the cap per agent and round is USD 0.05 instead of 0.03, and the ceiling is USD 0.90
instead of 1. The contract, prompts, rounds, model, effort, number of repeats, judging rules, and decision rule
are the same. The change was made before anyone had judged or compared the designs.

**`-01` is excluded.** Its repeat does not count towards the five, and its designs stay unjudged. Only its cost
is used: it counts against the approved USD 1 and informs the estimate below.

## Cost estimate

**Only one repeat of this kind has been made**, in `-01`: USD 0.0894, an average of about USD 0.015 per agent and
round. The scenarios below were written before it. They are assumptions multiplied by list prices (USD per million
tokens, prompts up to 100K: input 0.10, output 0.50, cache read 0.01, cache write 0.125).

Cost = calls × average context × cache read + new context × cache write + output × output price.

| Scenario | Calls | Average context | New context | Output | Per agent and round | 30 agent rounds |
|---|---:|---:|---:|---:|---:|---:|
| Low | 5 | 15k | 18k | 8k | 0.007 | 0.21 |
| Middle | 10 | 25k | 35k | 20k | 0.017 | 0.51 |
| High | 20 | 40k | 60k | 45k | 0.038 | 1.14, stopped by the ceiling |

At the average of `-01`, five repeats cost about USD 0.45.

For scale: in the canary, the events agent wrote and tested a whole service for USD 0.032.

**Hard ceiling: USD 0.90.** With the USD 0.0894 of `-01`, the total is at most USD 0.9894, within the approved USD 1.

- The CLI checks an agent's cap only after each call, so the agent can pass it by at most one call: about
  USD 0.08 at list prices (128,000 output tokens and a prompt of 100K tokens).
- The worst case for one round is 3 × (0.05 + 0.08) = USD 0.39. A round starts only if the spend so far plus
  USD 0.39 is at most USD 0.90. An unknown cost counts as USD 0.13. So even if every agent passes its cap by
  the most possible, this check stays within USD 0.90.
- The price of that: the last round starts only if at most USD 0.51 is spent. With ten rounds, that holds up
  to an average of about USD 0.0189 per agent and round over the first nine. Above it, the check stops early and
  there is no decision.
- If a repeat is replaced after both of its rounds, there are twelve rounds, and the limit for the first eleven is about
  USD 0.0155. That is only just above the average of `-01`, so a replacement may not fit.
- This relies on prompts staying under 100K tokens, where prices are five times lower. The workspace and prompt are
  about 10K to 20K tokens, and auto-compaction is on.

**Time:** at most 20 minutes per round, so 3 h 20 min for ten rounds. The real time is not known.

## Running it

1. The approval block in `design-check.yaml` and the table below are filled in for `-02`.
2. Check that `ANTHROPIC_API_KEY` is set and that the images exist:
   `docker image inspect weave/agent-sandbox:0.1.0-claude weave/egress-proxy:0.1.0`.
3. One repeat first, then look at the files and the cost, but do not judge or change anything:

   ```sh
   uv run weave-eval design-check experiments/payments-v2-design-check/design-check.yaml --max-repeats 1
   ```

4. The rest, with the same command without `--max-repeats`. It continues where it stopped.
5. Judge as [judging.md](judging.md) says, and commit the verdicts before counting them.

If the contract, a prompt, or a setting changes after the first run, the command refuses to go on. A
change needs a new id, and the repeats start from zero.

## Approval

| Field | Value |
|---|---|
| Requested ceiling | USD 1 |
| Approved ceiling | USD 1, shared by `-01` and `-02` |
| Spent by `-01` | USD 0.0894 |
| Ceiling of `-02` | USD 0.90, so the total stays within USD 1 |
| Approved by | Aaron Dutta |
| Date | USD 1: 2026-12-30. The change to `-02`: 2027-01-01 |
