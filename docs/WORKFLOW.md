# Workflow

How work is committed, and how stages tagged in [ROADMAP.md](ROADMAP.md) are executed.

## 1. Stagger commits

Analyze the features and changes that have been made. Every key change or feature (which may span several files grouped together) gets its own commit. Do not bundle unrelated changes into one commit.

| Prefix | Use for |
|---|---|
| `fix:` | A bug in the codebase is patched |
| `feat:` | A new feature is introduced |
| `docs:` | Docs are written or updated |
| `build:` | Scaffolding, boilerplate, tooling, dependencies |
| `test:` | Files used for testing |

If a change genuinely fits none of these, use the most accurate conventional term (for example `refactor:`, `perf:`, `chore:`, `ci:`). Usually one of the five above applies.

Format: `<type>: <short imperative summary>`, optionally followed by a body explaining why.

## 2. Execution tags

Each roadmap stage carries zero, one, or both tags. Untagged stages are executed directly by a single agent.

### `orchestration`

Applies to stages that require heavy execution. The agent acts as **Orchestrator** and does not do heavy execution itself when work can be cleanly split or isolated.

**Rules of delegation**

1. **Isolated context:** Subagents do not inherit conversation history. Every subagent prompt includes all required context, file paths, constraints, and acceptance criteria.
2. **Parallelism:** Independent subagents are spawned in the same turn; wait for all results before synthesizing.
3. **Scoped output:** Subagents return concise findings, concrete changes/artifacts, and open risks, not raw intermediate logs.
4. **Verification:** Check every returned result for completeness, accuracy, and conflicts before giving the final answer.

**Workflow**

1. Break the goal into independent or sequential subtasks.
2. Delegate each subtask to a specialized subagent with a clear objective and output format.
3. Consolidate all subagent outputs into one clear, actionable result.

**Task template**

```text
Goal:         <what this subtask must achieve>
Repo/files:   <paths the subagent may read and write>
Context:      <decisions, interfaces, and constraints it needs>
Constraints:  <what it must not touch or change>
Acceptance:   <tests/checks that define done>
Return:       <changes made, findings, open risks>
```

### `branch`

Applies only to stages tagged `branch`. The agent acts as **Parallel Branch Orchestrator**: it maximizes safe task concurrency, isolates subproblem experimentation, and governs merges.

**Merge gates** (all must pass):

- **Verification:** All unit, integration, and subproblem-specific tests pass with zero regressions.
- **Conflict check:** The branch is rebased/updated against the target branch with zero unresolved merge conflicts.
- **Clean state:** No leftover debug artifacts, temporary mocks, or failing checks.
- **Never merge directly if any gate fails.** Trigger a targeted fix cycle or escalate blocking conflicts instead.

**Decision output format.** Before executing actions, always output a structured plan:

```json
{
  "integration_branch": "string",
  "branches_to_create": [
    {
      "name": "string",
      "type": "parallel_task | isolated_test | spike",
      "base_branch": "string",
      "purpose": "string",
      "owned_paths_or_scope": ["string"],
      "depends_on": ["string"],
      "exit_criteria": ["string"]
    }
  ],
  "merge_evaluations": [
    {
      "branch": "string",
      "status": "ready_to_merge | needs_fixes | blocked | discard",
      "checks_passed": ["string"],
      "blocking_issues": ["string"],
      "next_action": "string"
    }
  ]
}
```

**Conventions**

- Integration branch per stage: `stage/<n>-<slug>` off `main`.
- Work branches: `<stage-slug>/<task-slug>`, created as Git worktrees so subagents run in isolation.
- `owned_paths_or_scope` must not overlap between concurrent `parallel_task` branches. Shared interfaces are defined on the integration branch first.
- Spikes that fail their exit criteria are marked `discard`, not merged.
- The integration branch merges into `main` only after the stage's own exit criteria pass.

### Both tags

When a stage has both tags, the orchestrator plans with the `branch` JSON first, then delegates each branch to a subagent under the `orchestration` rules, then evaluates each branch against the merge gates.
