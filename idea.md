# Weave

> Coordination infrastructure for parallel software engineering agents.

## 1. Product thesis

Weave is a real-time collaborative development workspace where AI coding agents implement software while humans collaboratively supervise, redirect, and approve their work. An intelligent coordination engine detects incompatible changes, synchronizes relevant context, and tracks dependencies across isolated agent sessions.

Weave consists of two interconnected systems:

-   **Coordination infrastructure** helps multiple coding agents work together through shared context, dependency tracking, semantic conflict detection, and corrective interventions.
-   **Evaluation infrastructure** objectively measures agent performance in realistic engineering environments and determines whether coordination mechanisms actually improve outcomes. It is usable on its own, without the workspace (see §15).

The workspace remains the product interface. Agent execution, coordination, and evaluation are the technical differentiators.

The original idea was a multiplayer editor with AI assistance. SpecSync narrowed that into a technical specification editor with proactive contradiction detection, decision tracking, and inline suggestions. Weave inverts that model: agents produce the work; humans supervise it. The editor is the interface, not the primary innovation.

## 2. Problem and opportunity

Parallel coding agents can work in separate Git worktrees, but isolation does not guarantee compatible implementations. Agents may independently change interfaces, duplicate utilities, adopt incompatible assumptions, or violate shared constraints. Git can merge changes without textual conflicts even when the combined application is incorrect.

Weave aims to detect these problems before integration, reduce rework, and make parallel agent development easier to supervise. These benefits are hypotheses to test, not established results.

## 3. Target users and positioning

-   Engineers running multiple coding agents on a single repository.
-   Small engineering teams coordinating agent-generated changes.
-   AI engineering researchers evaluating multi-agent software development.

  Paradigm         Primary collaboration
  ---------------- -----------------------------------------------------------
  Google Docs      Human--human writing
  GitHub           Version-controlled software collaboration
  AI coding IDEs   Human--agent development
  Weave       Human--human, human--agent, and agent--agent coordination

Adjacent concepts considered: AgentReview (collaborative review of agent outputs), AgentSpec (living specifications and drift detection), and SpecSync (collaborative technical documents). Weave prioritizes cross-agent code compatibility; these adjacent ideas may become extensions.

## 4. Example workflow

Two engineers assign three agents to a payment application:

1.  Claude implements authentication using UUID strings.
2.  Codex implements payment endpoints expecting integer user identifiers.
3.  Composer creates a PostgreSQL schema using UUIDs.
4.  Weave streams changes from each worktree and identifies the incompatible user identifier assumptions.
5.  The workspace displays evidence, affected files, and a proposed resolution: standardize on UUID strings.
6.  A human approves the proposal; a supported agent adapter delivers corrective instructions, or the human resumes the agent with the instructions manually.
7.  Weave checks the updated changes and runs integration tests against a combined candidate revision.

The goal is to surface incompatibilities while work is ongoing, not merely after a failed merge.

## 5. Product experience and features

  ----------------------------------------------------------------------------------------------------------------------
  Feature                             Functionality
  ----------------------------------- ----------------------------------------------------------------------------------
  Collaborative workspace             Live code and diff views, presence, cursors, annotations, shared review sessions

  Agent orchestration                 Launch, monitor, and redirect supported agent sessions

  Live activity                       Stream file changes, tool events where available, and task status

  Semantic conflict detection         Identify incompatible assumptions and implementations

  Shared context                      Publish relevant decisions and constraints to affected agents

  Dependency tracking                 Connect files, symbols, interfaces, and tasks

  Intelligent intervention            Propose corrective instructions with supporting evidence

  Collaborative approval              Accept, reject, or discuss proposed resolutions

  Version intelligence                Explain changes, decisions, and downstream effects
  ----------------------------------------------------------------------------------------------------------------------

The workspace should show agent sessions and worktrees, a code/diff viewer, conflict alerts, and shared decision history. Avoid fabricated progress percentages; report observable states instead.

## 6. Technical architecture

``` mermaid
flowchart TD
    H1[Engineer 1] --> UI[Collaborative workspace]
    H2[Engineer 2] --> UI
    UI <--> O[Orchestration server]
    O --> A[Agent A / worktree A]
    O --> B[Agent B / worktree B]
    O --> C[Optional agent C / worktree C]
    A --> E[File changes and agent events]
    B --> E
    C --> E
    E --> G[Incremental AST and dependency graph]
    G --> R[Semantic reasoning engine]
    R --> P[Conflict reports and proposed interventions]
    P --> UI
    UI -->|Approved intervention| O
    P --> V[Combined candidate validation]
    V --> UI
```

  ----------------------------------------------------------------------------------------------------------
  Component                           Proposed technology
  ----------------------------------- ----------------------------------------------------------------------
  Frontend                            Next.js, TypeScript

  Code viewer/editor                  Monaco Editor

  Collaborative state                 Yjs CRDTs for annotations and shared review state

  Real-time transport                 WebSockets

  Backend                             FastAPI

  Agent integrations                  Claude Code, Codex CLI, Cursor CLI (subject to supported interfaces)

  Isolation                           Git worktrees; Docker for execution isolation

  Event streaming                     Redis Streams, when needed

  Static analysis                     TypeScript Compiler API; Tree-sitter for future language support

  Dependency graph                    NetworkX

  Persistence                         PostgreSQL

  Semantic retrieval                  pgvector, optional

  AI reasoning                        GPT or Claude

  Observability                       OpenTelemetry
  ----------------------------------------------------------------------------------------------------------

Agent worktrees remain authoritative for generated code. CRDTs synchronize shared review state rather than automatically merging divergent source files. Use a separate integration worktree to validate combined changes. Start with a single backend and simple event queue before introducing additional infrastructure.

## 7. Core technical innovation: semantic conflict detection

Git detects overlapping textual changes; Weave targets logical incompatibilities, including those across different files.

### Detection pipeline

1.  **Capture:** Watch worktrees and collect incremental diffs and supported agent events.
2.  **Parse:** Extract changed functions, types, imports, interfaces, and signatures.
3.  **Map:** Update a dependency graph connecting symbols, files, and assigned tasks.
4.  **Detect:** Use deterministic checks to identify affected dependencies and candidate conflicts.
5.  **Reason:** Send relevant diffs, surrounding code, and shared constraints to an LLM for ambiguous cases.
6.  **Intervene:** Produce a structured conflict report with evidence and proposed corrective instructions.
7.  **Validate:** Run type checks and targeted integration tests on a combined candidate revision.

Use debouncing, incremental analysis, caching, and bounded context to control latency and inference cost. Do not send every keystroke to an LLM. Tie reports to revision identifiers so stale suggestions can be invalidated.

### Conflict taxonomy

  --------------------------------------------------------------------------------------------------
  Type                                Example
  ----------------------------------- --------------------------------------------------------------
  Type incompatibility                UUID strings versus integer IDs

  Interface mismatch                  Changed function signature breaks another agent's caller

  Architectural divergence            Two incompatible authentication systems

  Duplicate implementation            Separate caching utilities for the same responsibility

  Schema mismatch                     API assumptions differ from database definitions

  Constraint violation                An agent introduces a prohibited dependency

  Behavioral conflict                 Retries violate another component's exactly-once assumptions
  --------------------------------------------------------------------------------------------------

Initial detection should focus on type, interface, and schema conflicts. Architectural and behavioral conflicts are harder to establish reliably and should be treated as later research targets.

## 8. Evaluation and benchmarking

> Expanded in §15 and specified in [docs/EVALUATION.md](docs/EVALUATION.md). The original framing below is kept for history; where they differ, EVALUATION.md is authoritative (it adds Baseline C, ablations, grading, and grader QA).

Research question: does coordination improve the correctness and efficiency of parallel coding agents compared with independent execution?

### Experimental configurations

-   Baseline A: a single coding agent completing all tasks.
-   Baseline B: independent parallel agents in separate worktrees.
-   Weave: coordinated parallel agents with detection and interventions.
-   Optional ablation: deterministic analysis only versus deterministic analysis plus LLM reasoning.

Create repositories with interdependent engineering tasks, known conflict cases, clean negative examples, and hidden integration tests. Include realistic multi-file changes rather than only trivial type mismatches. Hold model, task, starting revision, and budget constant where possible; repeat runs and report variation. Track human intervention separately and use a consistent approval policy.

  ----------------------------------------------------------------------------------------------------------
  Metric                              Definition
  ----------------------------------- ----------------------------------------------------------------------
  Integration test pass rate          Fraction of hidden tests passing on the combined revision

  Conflict precision                  True alerts / all alerts

  Conflict recall                     Detected true conflicts / all labeled true conflicts

  Detection latency                   Time from observable conflict introduction to alert

  Task completion time                Wall-clock time to a validated result

  Token consumption                   Implementation and coordination tokens, reported separately

  Rework                              Changes required after initial implementation, measured consistently

  Human interventions                 Number of manual decisions or corrective actions
  ----------------------------------------------------------------------------------------------------------

Report false positives, missed conflicts, and coordination overhead alongside successes. No benchmark results exist yet.

## 9. MVP scope

-   One TypeScript repository and two instances of one coding agent provider.
-   Separate Git worktrees with live file-change streaming.
-   Shared code/diff viewing, presence, and review annotations.
-   Incremental symbol/dependency extraction.
-   Deterministic and LLM-assisted conflict detection for a small conflict taxonomy.
-   Human-approved corrective instructions.
-   Combined-revision validation and a reproducible benchmark.

Non-goals: a full IDE, custom coding agent, custom CRDT, fine-tuned model, autonomous merge system, arbitrary language support, and seamless cross-provider orchestration from day one.

## 10. Development roadmap

> **Superseded by the P0–P4 ordering in [docs/ROADMAP.md](docs/ROADMAP.md).** Evaluation infrastructure (environment, harness, hidden grader) now comes before the collaborative UI, because coordination claims cannot be tested without it. The original phase list is kept below for history.

  ---------------------------------------------------------------------------------------------------------------
  Phase                               Deliverable
  ----------------------------------- ---------------------------------------------------------------------------
  1\. Collaboration                   Monaco, WebSockets, shared sessions, presence, annotations

  2\. Agent integration               Worktree lifecycle, subprocess execution, file watchers, event streaming

  3\. Code intelligence               AST extraction, symbol graph, incremental updates

  4\. AI coordination                 Candidate filtering, structured conflict reports, corrective prompts

  5\. Intervention                    Human approval, supported agent redirection, validation, decision history

  6\. Benchmarking                    Task environments, baseline runs, metrics, reproducible experiments
  ---------------------------------------------------------------------------------------------------------------

A useful early vertical slice is two agents producing incompatible changes, one evidence-backed alert, one approved correction, and a passing combined integration test. (Under the revised roadmap this slice is built on top of a validated environment and hidden grader, so "passing" means passing the hidden grader, not only visible tests.)

## 11. Engineering depth

-   Distributed systems: concurrent state, synchronization, event ordering, reconnection.
-   AI engineering: context selection, structured inference, agent coordination, evaluations.
-   Developer infrastructure: Git worktrees, process management, adapters, sandboxing.
-   Programming languages: AST parsing, symbol extraction, static analysis.
-   Backend engineering: asynchronous workers, event processing, persistent connections.
-   Performance engineering: incremental computation, caching, latency and token budgets.
-   Frontend engineering: live state, collaborative review, interactive dependency views.

## 12. Risks and open decisions

-   Agent CLIs expose different levels of programmatic control. Verify supported interfaces before promising live redirection or tool-call streaming.
-   Worktrees are not security sandboxes. Restrict execution permissions, secrets, and network access; require approval for consequential actions.
-   LLM alerts may be wrong or stale. Require evidence, revision checks, and validation; do not automatically apply speculative fixes.
-   Static analysis cannot prove arbitrary behavioral compatibility. Hidden tests and human review remain necessary.
-   Coordination can increase cost and latency. Benchmark against independent agents rather than assuming improvement.
-   Decide whether future versions should be local-first, hosted, or hybrid; define authentication and repository access accordingly.
-   Cross-provider integration, shared specifications, and richer orchestration remain optional expansions.

## 13. Demo and success criteria

Demonstrate the same interdependent tasks with independent parallel agents and coordinated agents. Show the independent implementation's incompatibility, the live Weave alert, the supporting code evidence, the approved intervention, and the final validation result. Use a reproducible fixture for the demo and separate it from broader experimental claims.

**Defining distinction:** Traditional AI editors help individuals generate code. Weave helps teams coordinate the agents generating it.

## 14. Product form factor and user experience

### Product identity

Weave is an agent-native development environment, but not a replacement for a traditional IDE. Its primary purpose is supervising, coordinating and reviewing agents that write code. Market it as an **agent coordination workspace for software engineering teams**, integrating with existing tools such as Cursor, Claude Code and Codex.

Code editing is secondary; the coordination engine is the core product. Engineers can continue using their preferred editors while Weave manages cross-agent dependencies and shared review.

### Proposed workspace layout

```text
+-----------------------------------------------------------------------+
| Weave / payment-platform       Collaborators       + New agent  |
+------------------+----------------------------+-----------------------+
| AGENTS           | Changes | Graph | Activity | COORDINATION          |
| Claude: Auth     | src/api/payments.ts        | Semantic conflict     |
| Codex: Payments  |                            | Auth expects UUIDs    |
| Composer: Schema | interface Payment {        | API expects integers  |
|                  |   userId: number;          |                       |
| REPOSITORY       |   amount: number;          | Proposed resolution   |
| src/auth/        | }                          | Standardize on UUIDs  |
| src/api/         +----------------------------+ [Approve] [Dismiss]   |
| src/db/          | Agent output / instructions| Recent events         |
+------------------+----------------------------+-----------------------+
| main | Connected | 3 worktrees | Integration status                   |
+-----------------------------------------------------------------------+
```

The left sidebar contains active agent sessions, task assignments, statuses and repository navigation. The central panel displays agent-generated code, diffs, dependency graphs or activity. A lower terminal panel streams available agent output and accepts corrective instructions. The right sidebar displays evidence-backed conflict alerts, proposed resolutions, validation results and recent collaboration events. The top bar provides workspace selection, collaborator presence and task creation.

Design inspiration: Linear for task management, Cursor for code inspection, GitHub for diff review, and cmux for parallel agent sessions. These are design references, not required integrations.

### Four main interfaces

| Interface | Purpose |
|---|---|
| Task board | Create tasks, define requirements and dependencies, assign agents and associate each task with a session and worktree. |
| Agent workspace | Monitor parallel sessions, available tool events, terminal output and file changes; redirect agents where supported. |
| Collaborative review | Inspect agent-generated diffs together using live presence, cursors, annotations, comments and approvals. |
| Coordination center | Visualize task and code dependencies, investigate semantic conflicts, approve resolutions and inspect integration test results. |

These can initially be tabs or panels in one workspace rather than four separate applications.

### End-to-end user journey

1. Connect or select a Git repository.
2. Create interdependent tasks and assign them to coding agents.
3. Execute agents concurrently in isolated Git worktrees.
4. Stream changes and analyze cross-agent dependencies; surface relevant decisions and conflicts.
5. Collaboratively inspect evidence and approve or dismiss proposed corrections.
6. Deliver approved instructions through supported agent interfaces and validate combined changes in an integration worktree.
7. Submit validated changes as a pull request after human approval.

### Desktop versus web deployment

| Approach | Benefits | Tradeoffs |
|---|---|---|
| Desktop application | Local filesystem, native CLI execution, terminal integration | Packaging and platform-specific maintenance |
| Hosted web application | Shared sessions, centralized state, remote access | Requires secure remote execution and repository access |
| Hybrid | Local agent execution with a shared web collaboration interface | Requires secure daemon-to-server connectivity and authentication |

**MVP recommendation:** Build a browser-based frontend with a locally running backend that manages agent subprocesses and worktrees. Use an authenticated shared server or a controlled network connection when testing collaboration across machines; localhost alone does not provide remote collaboration.

**Long-term recommendation:** A local daemon executes agents on developer machines while a web-based workspace synchronizes authorized collaboration state, task metadata, review comments and conflict reports. Decide what code and logs may leave the machine explicitly. Cloud execution and a native desktop client can come later.

### Scope boundaries

Build agent orchestration, collaborative code review, semantic conflict analysis, shared context, dependency tracking and evaluation infrastructure. Do not initially build a complete IDE, custom syntax highlighting engine, terminal emulator, extension marketplace, proprietary coding agent or cloud compute platform.

Use an existing code viewer/editor and keep human review state separate from agent-owned worktree files. Live redirection and tool-event streaming depend on verified provider capabilities. Agent status should be based on observable events rather than invented completion percentages.

### Positioning against existing tools

Traditional IDEs prioritize human code authoring; agentic IDEs prioritize human-agent interaction; Weave prioritizes team supervision and coordination across parallel agents. This is a proposed product distinction, not a verified claim that competing tools lack these capabilities.

**Cursor helps an engineer work with an agent. Weave helps a team coordinate multiple agents.**

## 15. Evaluation infrastructure (expanded direction)

### Why evaluation is a first-class system

Frontier coding agents are already strong at isolated tasks. The open question is whether several of them can build a complex system *together*, and whether coordination measurably helps. Answering that needs realistic environments, graders that check real system behavior, and reproducible experiments. Without that, every coordination feature is an untested claim. Evaluation therefore comes first in the roadmap, and the coordination engine is treated as one experimental intervention among several.

The two systems connect in one direction: the evaluation infrastructure runs agents with or without coordination mechanisms enabled and grades the result. The coordination engine never sees hidden evaluation data.

### Research objectives

These are hypotheses to investigate, not predetermined conclusions:

1.  Can frontier coding agents independently complete interdependent engineering tasks without introducing integration failures?
2.  What failure modes emerge during parallel agent execution?
3.  Can agents pass individual unit tests while violating system-level invariants?
4.  Does shared context improve integrated correctness?
5.  Does semantic conflict detection reduce rework and integration failures?
6.  When does coordination introduce unnecessary overhead?
7.  How do different models and agent harnesses perform under equivalent constraints?
8.  How reliably can automated graders distinguish genuinely correct implementations from superficially successful ones?

### Environments

Environments are versioned, reproducible engineering problems: an initial repository, tasks with dependencies, agent instructions, tool permissions, budgets, visible tests, hidden tests, grading criteria, and reset procedures. Difficulty must come from genuine engineering complexity (distributed state, concurrency, failure recovery, backward compatibility) and never from ambiguous instructions. Every hidden check must trace to a stated requirement.

Start with **one deeply developed environment**. The chosen first environment is a distributed order, payment, and inventory system (`payments-v1`), in which three agents own the payment service, inventory service, and event delivery layer. Each can produce an individually plausible implementation that fails once integrated: for example, payment retries that double-charge when delivery is at-least-once, or reservations that expire before payment capture completes. Alternatives considered and the reasons for this choice are in [docs/EVALUATION.md](docs/EVALUATION.md#3-environments).

### Grading and grader quality

Graders are executable and black-box: hidden integration tests, property-based tests, fault injection, and business-invariant checks against environment-owned ground truth (for example, a fake payment gateway's ledger of actual charges). LLM judgments are not used for scores. Critical violations such as double charges or tampering with grading are hard failures. Grading output is a structured record usable as a future reinforcement-learning reward. No training infrastructure is in scope.

Graders are themselves tested artifacts. They are validated against reference implementations, alternative valid implementations, deliberately wrong, mutated, hardcoded, and adversarial implementations, and repeated runs to measure flakiness.

### Experiments

| Configuration | Agents | Shared context | Conflict detection and intervention | Integration validation |
|---|---|---|---|---|
| Baseline A | One agent, whole task | n/a | No | No |
| Baseline B | Parallel, per subtask | No | No | No |
| Baseline C | Parallel, per subtask | Yes | No | No |
| Coordinated | Parallel, per subtask | Yes | Yes | Yes (visible tests only) |

Ablations toggle individual mechanisms. Model versions, repository state, tool permissions, budgets, and grading are held constant. Cost, compute, and wall-clock time are reported, because coordination may well add overhead without improving outcomes.

### Traces and failure analysis

The execution harness records normalized, observable traces: instructions, model and harness versions, tool calls, terminal activity, file changes, errors, tokens, cost, timestamps, and termination reasons, only where a provider actually exposes them. Failure analysis classifies failures into a fixed taxonomy, locates the earliest observable event associated with each failure, and separates confirmed causes from plausible ones.

### Relationship to the workspace

The workspace later gains an environment library, experiment configuration, live runs, comparative results, failure exploration, and grader inspection, all backed by real run data. Dashboards are deliberately prioritized after reliable execution and grading.

### Final objective

**Can multiple frontier coding agents reliably build complex software together, and does intelligent coordination measurably improve their performance?**
