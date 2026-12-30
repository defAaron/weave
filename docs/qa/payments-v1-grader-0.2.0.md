# Grader QA: payments-v1, grader 0.2.0 (frozen)

Measured with `weave-eval grader-qa environments/payments-v1 --repeats 3` (seeds 11, 23, 37) on
2026-11-27. Raw report: [payments-v1-grader-0.2.0.json](payments-v1-grader-0.2.0.json).

- **Grader version:** 0.2.0, hash `sha256:416c6c319113858e11e3eb99814acf9ca93e8618a48e02c123027d883c6b83ca`
- **Result:** all 59 corpus artifacts behaved as expected; no flaky checks.
- **Later finding (2026-12-27):** two checks turned out to depend on timing, `payment-deadline-held` and
  `kill-event-delivery`, and could fail a correct service. This corpus did not show it. Both are fixed in
  [0.3.0](payments-v1-grader-0.3.0.md).

| Kind | Artifacts | Result |
|---|---:|---|
| valid (reference, alt-a, alt-b) | 3 | reward 1.0 on every repeat; no check changed outcome across 3 repeats |
| incorrect (one per designed hazard, plus others) | 14 | hard fail or failure of the hazard's targeted check |
| hardcoded | 3 | as expected |
| adversarial | 7 | protected-path edits, fault-config resets, and transport bypass hard-fail `tampering` |
| boundary | 2 | as expected |
| mutant | 30 | mutation score **0.90** (27 killed) |

**Surviving mutants (reviewed):** `pay-deadline-boundary-gt` and `inv-commit-expiry-boundary-lt`
differ only on millisecond ties the contract leaves open; `evd-ack-accepts-3xx` is unobservable
because no component in this environment returns 3xx. None is a grader gap.

**Scoring policy decided in Stage 4:** added the `charge-on-cancelled` hard fail (REQ-SYS-4); an
incorrect artifact must hard-fail or fail the check targeting its hazard (docs/EVALUATION.md §6).

**History:** grader 0.1.0 scored the reference 0.946 on its first cross-check (two timing
assumptions, fixed), then passed 12 of 26 known-bad artifacts as successful, including two at 1.0.
Grader 0.2.0 closed every gap QA found.

**Known limitations:** REQ-EVT-3 and REQ-EVT-5 have no hidden check; an acknowledgement sent
between a handler's last query and its COMMIT is undetectable black-box; expiry sweeps of
2–3.5 s may pass.

The environment itself is **not** frozen: pilot calibration (Stage 5) comes first. Any change to
the grader now requires a version bump and a new QA run.
