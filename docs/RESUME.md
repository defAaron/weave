# Resume bullets

Every number here must point to stored evidence. Brackets stay empty until real runs fill them.
Scripted runs, the canary, and the pilot are never a source for a result. Bullet 2 uses pilot runs only
to say what was wrong with the grader, never how well agents did.

**Weave: evaluation platform for AI coding agent teams** | Python, TypeScript, Docker, PostgreSQL

## Ready to use

1. Built a platform that runs single and parallel AI coding agents on a distributed payments backend,
   combines their work, and grades it automatically, with per-agent spending caps and safe restart
   after crashes.
2. Designed a fault-injection grader that tests for duplicate charges, race conditions, and
   mid-transaction crashes; validated it on 68 known solutions, catching 27 of 30 seeded bugs, and
   found and fixed two timing faults in it by regrading real agent runs.
3. Isolated each agent in a non-root, read-only Docker sandbox with allowlisted network access, backed
   by 600+ automated tests in CI.
4. Built an incremental TypeScript code graph that maps each file to the agent that owns it, updating
   after a one-file edit in about 1.2 s (p95).

## Waiting for real runs

5. Compared single and parallel AI agent teams across **[N]** runs; parallel agents changed task
   success from **[A]%** to **[B]%** at **[X]x** the cost, or **$[Z]** per successful run.
6. Built a coordination engine that detects conflicts between agents as they work, with **[P]%**
   precision and **[R]%** recall, raising task success from **[B]%** to **[C]%** at **[Y]%** added
   cost.

If coordination does not help, bullet 6 says so: "found that coordination added **[Y]%** cost with no
measurable gain". Change the wording to fit the result, never the other way around.

## Evidence

| Bullet | Claim                                | Source                                                                         |
| ------ | ------------------------------------ | ------------------------------------------------------------------------------ |
| 1      | Runner, spending caps, restart       | [ARCHITECTURE.md](ARCHITECTURE.md#the-experiment-runner)                       |
| 2      | 68 solutions, 27 of 30               | [Grader QA report](qa/payments-v1-grader-0.3.0.md), 2026-12-28                 |
| 2      | Two timing faults found and fixed    | [Audit](../experiments/payments-v1-pilot-01/plan.md#audit-of-the-two-failed-checks), 2026-12-27; fixed in 0.3.0 |
| 3      | Sandbox isolation                    | `packages/weave_core/tests/isolation/`                                         |
| 3      | 600+ tests                           | CI on `main`, 2026-12-21: 650 passed in the main Python job                    |
| 4      | 1.0 to 1.2 s at p95 (20 edits)       | [Benchmark](../packages/weave_coord/bench/README.md), one laptop, 2026-12-21   |
| 5      | Success, cost, cost per success      | Not measured. Needs the Stage 5 baseline runs and the Stage 6 report           |
| 6      | Precision, recall, success, overhead | Not measured. Needs the Stage 8 engine, Stage 9 runs, and hand-labeled conflicts |

## Using them

- Use 3 or 4 at most. Once bullet 5 has numbers, put it first and drop bullet 4.
- For bullets 5 and 6, know the number of runs and the uncertainty range behind each figure.
- Be ready for "why did the grader miss 3 bugs?" Two differ from correct code only on exact-millisecond
  ties the contract leaves open. The third cannot be observed in this environment. The
  [0.2.0 QA report](qa/payments-v1-grader-0.2.0.md) has the details.
- Be ready for "how did the grader get two faults past its own QA?" Its known solutions never hit the
  timing that real agents' code did. The same code got different grades on repeat, and that gave it away.
