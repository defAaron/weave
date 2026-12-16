# payments-v1 pilot 01: calibration of Baselines A and B

**Status:** draft, not approved. No paid run may start until the approval block at the end is filled in.

Stage 5, step 2 of [ROADMAP.md](../../docs/ROADMAP.md). Follows the lifecycle in
[WORKFLOW.md §3](../../docs/WORKFLOW.md#3-evaluation-experiment-lifecycle).

## Purpose

The pilot answers three questions. It does **not** test whether one configuration beats another.

1. Does the whole path work: launch, build, test, combine, grade, store?
2. Is `payments-v1` in a useful difficulty band, or do agents always fail or always succeed?
3. How much do score and cost vary between runs, so the real experiment can be sized?

With three runs per configuration, any A-versus-B difference is noise for reporting purposes. No
pilot number is published as a result.

## Blockers to clear first (no API spend)

| # | Gap | Evidence | Fix | Done when |
|---|---|---|---|---|
| 1 | Agents cannot install dependencies | `npm ci` fails in `weave/agent-sandbox:0.1.0` with no network. Agents get `provider_only` egress, whose allowlist is `api.anthropic.com`, so the npm registry is blocked too. Every prompt tells them to run `npm ci` | Put an offline npm cache for the lockfile in an environment-specific image. Do not allowlist the registry: that opens a path out | Blocker 3's check passes |
| 2 | No PostgreSQL is running in the sandbox | `pg_isready` reports no response. The image has the binaries, and the prompts only say a server must be reachable | Start a server before the agent, or say in the prompt how to start one | Blocker 3's check passes |
| 3 | Nothing proves an agent can finish the task's own checklist | Gaps 1 and 2 were not caught by a test | Add a scripted-agent test running `npm ci`, `npm run build`, `npm test`, `scripts/dev-up.sh`, and `npm run test:e2e` under the real sandbox settings | The steps that should pass on the starting repository pass in CI |
| 4 | No experiment runner | `weave-eval run` exits "not implemented" | Stage 5, step 1 | A scripted run goes from launch to stored grade |
| 5 | No step combines three agents' revisions | Specified in ARCHITECTURE.md; no code in `packages/` | Apply each agent's owned paths to the base commit in a fixed order. Record edits outside owned paths as a combination failure | Unit tests cover clean, overlapping, and out-of-bounds changes |
| 6 | Reasoning effort is not pinned | `ClaudeCodeAdapter` has no effort option, so runs use the CLI's default | Add the option, verify it against CLI 2.1.332, record it in the run manifest | The manifest shows the effort used |
| 7 | CI fails on Linux | Sandbox uid mismatch; fixed on `fix/linux-sandbox-user` | Merge that branch | CI is green on `main` |

Fixing 1 and 2 changes the environment, so its version and content hash change. That is allowed:
the environment is not frozen until this pilot is done. Baseline C is left out because the pilot
does not need it, and its shared log (`WEAVE_DECISION_LOG`) is not wired up either.

## Design

| Setting | Value |
|---|---|
| Configurations | Baseline A (one agent, whole task); Baseline B (three agents, one service each) |
| Runs | 3 per configuration, 6 in total, in the order A B B A A B |
| Model | `claude-sonnet-5-5` for every agent |
| Effort | One fixed level for all runs, chosen when blocker 6 is cleared |
| CLI and image | Claude Code 2.1.332; image id recorded per run |
| Grader | 0.2.0, seeds 11, 23, 37 |
| Success | No hard failure and composite of at least 0.8 |
| Budget rule | Equal **total** spend per run: A gets USD 9; B gets USD 3 per agent |
| Wall clock | 5400 s per run, from the manifest |
| Tool calls | Manifest sets 800 per agent. B therefore gets 2400 in total and A gets 800. Raise A to 2400 so this does not bias the comparison |

**Why Sonnet 5.5:** it costs half as much as Opus 5.5 per token, so the same budget buys more runs.
Whether it lands in the useful difficulty band is unknown; that is what the pilot measures.

**Known limits of the design**

- B's split is fixed. If one agent finishes cheaply, the others cannot use what it left.
- Both configurations get the same wall clock, but B works in parallel. A may hit the time limit
  first. Report termination reasons next to scores.
- A hard failure sets the composite to 0, so scores may cluster at two values. Always report the
  per-criterion scores as well.

## Cost estimate

**No run of this size has been made.** The only measured agent runs were two-line tasks costing
about USD 0.0005 each on Haiku 5.5, which say nothing about this one. The figures below are
assumptions multiplied by list prices. The caps are what actually bound the spend.

List prices for Sonnet 5.5 per million tokens: input 2.00, output 10.00, cache read 0.10, and cache
write 2.50 (1.25 times input). Cost = calls × average context × cache read, plus new context × cache
write, plus output × output price.

| Scenario | Agent | Model calls | Average context | New context | Output | Cost (USD) |
|---|---|---:|---:|---:|---:|---:|
| Low | A | 90 | 80k | 140k | 70k | 1.77 |
| Low | B, each | 40 | 50k | 70k | 30k | 0.68 |
| Middle | A | 200 | 130k | 300k | 170k | 5.05 |
| Middle | B, each | 90 | 90k | 140k | 70k | 1.86 |
| High | A | 400 | 200k | 700k | 350k | 13.25 |
| High | B, each | 180 | 150k | 280k | 150k | 4.90 |

| Six runs | Low | Middle | High, without caps | With caps |
|---|---:|---:|---:|---:|
| Sonnet 5.5 (proposed) | 11 | 32 | 84 | **at most about 54** |
| Opus 5.5, same tokens | 23 | 64 | 168 | needs caps twice as high |

In the high scenario, agents hit the caps and stop early. If that happens in most runs, the pilot
has measured the budget rather than the task, and the caps need another approval.

**Time:** agents take at most 9 hours for six runs (6 × 5400 s). Grading took about 4.3 minutes
per pass in grader QA (768 s for three repeats of the reference).

## Spending controls

1. **Per agent:** pass `--max-budget-usd` (9 for A, 3 for each B agent). The CLI checks it after
   each call, so it can overshoot by one call. Harness token and cost budgets cannot stop a run
   part-way, because usage arrives only at the end.
2. **Whole pilot:** the runner adds up reported cost and refuses to start a run if spend so far plus
   USD 9 would pass the approved ceiling.
3. **Account:** set a spend limit on the API workspace as a backstop that does not depend on this
   code.
4. `--max-turns` is set as a second limit against loops.

## Sequence

1. Clear all blockers. Run A and B end to end with the scripted agent. No spend.
2. **Canary:** one Baseline B run on `claude-haiku-5-5`, capped at USD 0.50 per agent (1.50 total).
   It checks the pipeline, not the score, and is excluded from every calculation.
3. One A run and one B run on Sonnet 5.5. Stop and review cost, traces, and grades by hand.
4. The other four runs, only if step 3 passes the stop rules.

**Stop the pilot if:** an agent cannot build or test; isolation or egress checks fail; a stored
artifact gets a different grade when graded again; more than one run ends in
`environment_failure`; or the ceiling would be passed.

## What is recorded

Per run: composite and per-criterion scores, hard failures, visible-test result, cost, tokens, tool
calls, wall clock, termination reason per agent, and combination outcome. Invalid runs are kept and
reported, not deleted.

## Decisions after the pilot

| Observation | Action |
|---|---|
| All B runs succeed | Too easy: add hidden scenario families or tighten invariants |
| All B runs fail at a low score, with budget left | Read the traces first. If the failures are real, make the task smaller. Never make instructions vaguer |
| Most runs hit a cap | Raise caps (new approval) and repeat |
| Mixed outcomes | Freeze the environment version, then write the Stage 5 hypotheses and analysis plan |

**Repeats for the real experiment:** for a difference Δ in composite score with standard deviation
*s*, about 16 × (s / Δ)² runs per configuration give 80% power at the 5% level. For example, s = 0.25 and
Δ = 0.2 needs about 25 per configuration. An *s* from three runs is very uncertain, so plan with a
value above the observed one.

## Approval

| Field | Value |
|---|---|
| Requested ceiling | USD 60 (54 for six runs, 1.50 canary, the rest for overshoot) |
| Approved ceiling | |
| Approved by | |
| Date | |
