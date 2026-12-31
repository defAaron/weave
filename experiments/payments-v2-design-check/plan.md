# payments-v2 design check: can agents agree after one exchange?

**Status:** prepared, not approved, not run. This is calibration and never a result.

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
| Limits per agent and round | USD 0.03, 40 turns, 20 minutes |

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

## Cost estimate

**No run of this kind has been made.** These are assumptions multiplied by list prices (USD per million
tokens, prompts up to 100K: input 0.10, output 0.50, cache read 0.01, cache write 0.125).

Cost = calls × average context × cache read + new context × cache write + output × output price.

| Scenario | Calls | Average context | New context | Output | Per agent and round | 30 agent rounds |
|---|---:|---:|---:|---:|---:|---:|
| Low | 5 | 15k | 18k | 8k | 0.007 | 0.21 |
| Middle | 10 | 25k | 35k | 20k | 0.017 | 0.51 |
| High | 20 | 40k | 60k | 45k | 0.038 | 1.14, stopped by the caps and the ceiling |

For scale: in the canary, the events agent wrote and tested a whole service for USD 0.032.

**Hard ceiling: USD 1.**

- The CLI checks an agent's cap only after each call, so the agent can pass it by at most one call: about
  USD 0.08 at list prices (128,000 output tokens and a prompt of 100K tokens).
- A round starts only if the spend so far plus 3 × (0.03 + 0.08) = USD 0.33 is at most USD 1. An unknown cost
  counts as USD 0.11. So even if every agent passes its cap by the most possible, the total stays within
  USD 1.
- The price of that: the last round starts only if at most USD 0.67 is spent. That holds up to an average of
  about USD 0.024 per agent and round. Above it, the check stops early and there is no decision.
- This relies on prompts staying under 100K tokens, where prices are five times lower. The workspace and prompt are
  about 10K to 20K tokens, and auto-compaction is on.

**Time:** at most 20 minutes per round, so 3 h 20 min for ten rounds. The real time is not known.

## Running it

1. Fill in the approval block in `design-check.yaml` and the table below, and commit both.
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
| Approved ceiling | USD 1 |
| Approved by | Aaron Dutta |
| Date | 2026-12-30 |
