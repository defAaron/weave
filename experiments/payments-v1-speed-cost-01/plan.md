# payments-v1 speed and cost 01: one agent against three

**Status:** prepared, not approved, not run. The hypotheses and the analysis below were written on 2026-12-29,
before any run.

## Question

On `payments-v1` 0.3.0, how much sooner do three independent agents (Baseline B) finish than one agent
(Baseline A), and what does that cost?

**This experiment does not compare success.** The task is too easy: every Baseline B run of the pilot passes
grader 0.3.0. Success is reported with that note and supports no claim.
[EVALUATION.md §3](../../docs/EVALUATION.md#difficulty-calibration) allows a version outside the difficulty band
for time and cost only. That rule was added openly for this experiment, after the pilot.

## Hypotheses

| | Measure | Hypothesis |
|---|---|---|
| H1, primary | Agent wall-clock time per run | B takes less time than A (ratio B / A below 1) |
| H2, secondary | Cost per run | B costs more than A (ratio B / A above 1) |

Both directions were suggested by the pilot, which is why its runs cannot also test them. Every test is
two-sided, so a result in the other direction would show as well.

**Agent wall-clock time** is from the launch of the session until the longest-running agent ends. It includes
starting the sandboxes and leaves out combining and grading. **Cost** is the CLI's reported cost at list
prices, summed over the run's agents.

## Design

| Setting | Value |
|---|---|
| Runs | 10 new runs each of A and B, in 10 pairs |
| Order | A B, B A, A B, … The one that goes first alternates, so a drift in speed over the day affects both alike |
| Model, effort, image | `claude-haiku-5-5`, medium, `weave/payments-v1-agent:0.2.0-claude`, as in the pilot |
| Environment and grader | 0.3.0, frozen for time and cost only |
| Caps | A: USD 0.75. B: USD 0.25 per agent. Same total per run, as in the pilot, where no agent was capped |
| Wall-clock limit | 5400 s per run |
| Excluded | All pilot and canary runs. They have other experiment ids, and `analyze.py` refuses them |

**Can ten pairs show it?** The pilot's log times had standard deviations of 0.19 (A) and 0.24 (B). At that
spread, ten pairs detect a ratio of about 0.73 or lower with 80% power. Three runs each give a very
uncertain spread, so this is a rough guide. No runs are added after looking at the results.

## Analysis

Done by [analyze.py](analyze.py), committed and tested before any run.

- **Primary:** the geometric mean of B / A over the pairs for agent wall-clock time, with a 95% percentile bootstrap
  interval over pairs (10,000 resamples, fixed seed) and an exact sign-flip test. H1 is supported if the
  whole interval is below 1. If it contains 1, the result is "no clear difference", not "no difference".
- **Secondary:** the same for cost. There is no correction for testing two measures, so cost is always
  reported as secondary.
- **Which runs count:** every valid run, successful or not. If a run is invalid (a provider outage, a crash),
  its whole pair is left out, and one replacement pair may be added at the end, in the order that is next.
  Nothing is left out for being slow.
- **Checks of the primary measure, always reported, never a replacement:** without disturbed runs (below),
  without capped runs, only pairs where both succeeded, and separately for pairs where A or B went first.
- **Also reported:** success with the note above, tokens by type, compactions, capped runs, and invalid runs with their
  reasons, from `weave-eval report`.

What it can show is limited to this task, this model, this effort, and this split into three services. Time
includes the provider's response speed on that day. B runs three sandboxes at once on one machine, so its time
includes any competition between them.

## Keeping the machine quiet

Time is the measure, and this Mac has stalled for several seconds under memory pressure before.

**You, before starting:**

- Plug in the power. Turn off Low Power Mode. Pause Time Machine and software updates.
- Quit everything you can: browsers, editors, chat apps, other terminals, and other Claude Code sessions. Then
  leave the Mac alone until the script ends, for example overnight. Any use of it is noise.
- Decide about the other project's containers (`grt-prod-*`) once: stop them yourself for the whole experiment, or leave
  them running for all of it. The script never touches them. It only refuses to go on if they change.
- Start no other grading, build, or test.

**The script ([run.sh](run.sh)), for every run:**

- Waits until three checks in a row, over about 30 s, find the processor at least 75% idle, at least 30% of memory
  free, mains power, no Low Power Mode, no backup, and the same other containers as at the first run. After
  30 minutes it gives up without starting anything. Run it again to go on.
- Runs one experiment run at a time. Grading comes after the agents, never beside them, and the next wait lets
  the machine settle.
- Keeps the Mac awake, and records every 5 s whether the machine stalled, in `runs/_machine/`. A run is
  **disturbed** if the machine stood still for more than 10 s while its agents worked. Disturbed runs stay in the
  primary analysis.

## Cost and time

| | Per run, pilot mean (range) | Ten runs |
|---|---:|---:|
| A | USD 0.125 (0.103 to 0.156) | 1.25 |
| B | USD 0.148 (0.133 to 0.173) | 1.48 |
| **Estimate** | | **USD 2.73** (2.36 to 3.29 at the pilot's extremes) |

These come from three pilot runs each and are used only for planning.

**Ceiling: USD 5.** The runner starts a run only if the spend so far plus that run's full cap (USD 0.75) is within
USD 4.75. The other 0.25 is room for the last run: an agent can pass its cap by one call, at worst about
USD 0.08, so 0.24 for B's three. This holds for prompts under 100K tokens, as in every pilot run. The last run
therefore starts only if at most USD 4.00 is spent, an average of USD 0.21 per run. If the ceiling stops the
experiment early, report the complete pairs and say so.

**Time:** about 3.4 hours of agents at the pilot's speed, about 2.2 hours of grading at 6.5 minutes per run, and
the waits. Plan for one night.

## Running it

Needs #13 (agent time per run), #15 (0.3.0), and this change on `main`.

1. Fill in the approval block in [speed-cost.yaml](speed-cost.yaml) and the table below, and commit both.
2. Check that `ANTHROPIC_API_KEY` is set and Docker is running.
3. Prepare the machine as above, then start it from the repository root:

   ```sh
   experiments/payments-v1-speed-cost-01/run.sh
   ```

   It continues where it stopped if you run it again. `run.sh 2` does at most two runs, which is a good first step:
   check that both are valid and that the machine log exists, but do not change anything because of their times.
4. Analyse:

   ```sh
   uv run weave-eval metrics --experiment payments-v1-speed-cost-01 --out speed-cost-metrics.json
   uv run python experiments/payments-v1-speed-cost-01/analyze.py speed-cost-metrics.json runs
   uv run weave-eval report speed-cost-metrics.json
   ```

## Approval

| Field | Value |
|---|---|
| Requested ceiling | USD 5 |
| Approved ceiling | USD 5 |
| Approved by | Aaron Dutta |
| Date | 2026-12-30 |
