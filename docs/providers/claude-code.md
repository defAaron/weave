# Provider: Claude Code (headless)

Outcome of the Stage 3 adapter spike (`harness/adapter-spike-claude-code`, 💳). Everything below
was observed in runs made for the spike. Nothing comes from documentation alone.

- **CLI:** `@anthropic-ai/claude-code@2.1.332` (`claude --version` → `2.1.332 (Claude Code)`).
- **Image:** `weave/agent-sandbox:0.1.0-claude` (`packages/weave_core/docker/agent-sandbox-claude/`).
- **Model:** `claude-haiku-5-5` for every run. Each run used at most 6 turns on a tiny fixture repository.
- **Sandbox:** `DockerSandboxRunner` settings: non-root, read-only root, tmpfs `$HOME`, `provider_only`
  network through the allowlisting egress proxy (allowlist `api.anthropic.com`). The key was passed
  by name (`--env ANTHROPIC_API_KEY`).
- **Adapter:** `weave_core.adapters.claude_code.ClaudeCodeAdapter`.
- **Capability matrix:** `packages/weave_core/src/weave_core/adapters/capabilities/claude_code-2.1.332.json`.
- **Fixtures:** sanitized recordings in `packages/weave_core/tests/adapters/fixtures/claude_code/`.
- **Spend:** 11 paid invocations, USD 0.0024 total. The figure is the CLI's own `total_cost_usd`,
  summed (conservative). The user approved a cap of USD 5.00.

## Answers to the open decisions (docs/ARCHITECTURE.md)

- **First provider:** Claude Code is viable. Its `stream-json` output exposes every tool call and
  tool result with matching ids, plus provider-computed token usage and cost. It ran unmodified in
  the isolated sandbox and contacted only `api.anthropic.com`.
- **Mid-run intervention delivery:** **mid-run injection works.** It needs
  `--input-format stream-json` with stdin kept open. Two mechanisms were verified:
  1. *Queued message.* A user message written to stdin while a tool was running was consumed at
     the next turn boundary. It went in right after that tool's result and before the next model
     call, in the same run (one result). The in-flight tool is not interrupted.
  2. *Interrupt, then redirect.* `{"type":"control_request","request":{"subtype":"interrupt"}}`
     cancelled a running `sleep 40` about 40 ms after it was sent. The process then took a new
     user message in the same session.

  Stop-and-resume (`--resume <session id>`) also works. It needs the session store
  (`$HOME/.claude/projects/...`) to persist between processes.

  **Harness gap:** `DockerSandboxRunner` starts containers without `-i` and with stdin set to
  `/dev/null`. `ClaudeCodeAdapter` therefore uses the text prompt mode today. Delivering
  interventions (Stage 8) needs an attached stdin, i.e. `docker run -i` with a pipe the
  supervisor writes to, plus an adapter mode that sends the prompt as the first stream-json
  message.

## Command

What `ClaudeCodeAdapter.build_command` produces (the prompt file is redirected to stdin because
`-p` reads its prompt from there):

```sh
bash -c 'exec claude "$@" < "$WEAVE_PROMPT_FILE"' claude \
  --bare -p --output-format stream-json --verbose \
  --model claude-haiku-5-5 --permission-mode bypassPermissions --max-turns 4 \
  [--max-budget-usd 0.1] [--session-id UUID | --resume UUID] [--no-session-persistence]
```

Environment: `WEAVE_PROMPT_FILE=/weave/input/<prompt>`,
`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`, `DISABLE_TELEMETRY=1`, `DISABLE_ERROR_REPORTING=1`,
`DISABLE_AUTOUPDATER=1`. Credential: `ANTHROPIC_API_KEY` (by name only).

- `--bare` skips hooks, plugin sync, auto-memory, keychain/OAuth, and CLAUDE.md auto-discovery.
  Authentication is then strictly `ANTHROPIC_API_KEY` (init shows `apiKeySource:
  "ANTHROPIC_API_KEY"`). The tool set is `Bash, Edit, Read`. A repository's own `CLAUDE.md` is
  **not** loaded under `--bare`; pass `extra={"bare": False}` to change that.
- `--permission-mode bypassPermissions` was accepted without
  `--dangerously-skip-permissions` (init shows `permissionMode: "bypassPermissions"`). The
  sandbox, not the CLI, is the permission boundary.

## Capability matrix

The spike runner (not committed) used the real egress proxy and argv builder
(`EgressProxy`, `build_run_argv`) and added `-i` only for the stdin experiments. In the commands
below, `B` = `claude --bare -p --output-format stream-json --verbose --model claude-haiku-5-5
--permission-mode bypassPermissions`.

| Capability | Status | Runs |
|---|---|---|
| headless_run | verified | r01, r02, demo |
| structured_events | verified | all |
| tool_call_visibility | verified | r01, r02, r04, r05, demo |
| usage_reporting | verified | r01, r05 |
| cost_reporting | verified | r01 to r07, demo |
| resume | verified | r03a, r03b (r03c: fails without the store) |
| midrun_injection | verified | r04, r05 |
| budget_controls | verified | r06, r07 |

### headless_run: verified

`B --max-turns 3 < prompt` with the prompt "Create a file named hello.txt containing exactly one
line: hello. Then reply with the single word DONE." Exit 0, `hello.txt` was created, and the
result was:

```json
{"type":"result","subtype":"success","is_error":false,"num_turns":2,"result":"DONE","terminal_reason":"completed","total_cost_usd":0.00029404}
```

Without a key the CLI exits 1. An assistant event carries `"error":"authentication_failed"` and
the result says `"Not logged in · Please run /login"` (fixture `not_logged_in.jsonl`). The
adapter records this as an `error` event.

### structured_events: verified

One JSON object per stdout line. Observed types: `system` (subtypes `init`, `thinking_tokens`,
`ui_invalidate`), `assistant`, `user`, `result`, and `control_response` (stream-json input only).
Every line in every run parsed.

### tool_call_visibility: verified

```json
{"type":"assistant","message":{"content":[{"type":"tool_use","id":"toolu_…","name":"Bash","input":{"command":"printf 'hello\\n' > /workspace/hello.txt && cat /workspace/hello.txt"}}]}}
{"type":"user","message":{"content":[{"tool_use_id":"toolu_…","type":"tool_result","content":"hello","is_error":false}]}}
```

Ids match between call and result. Rejected or interrupted tools come back as `tool_result` with
`is_error: true` (r05).

### usage_reporting: verified (once per result)

`result.usage` reports `input_tokens`, `output_tokens`, `cache_creation_input_tokens`, and
`cache_read_input_tokens` *for that result*. In r05 the second result showed `output_tokens: 208`,
which equals its `model_usage_since_last_result`.

**Caveat:** the `usage` on `assistant` events is not usable. It is the stream-start snapshot: in
r01 the assistant events showed `output_tokens` 16 and 5, while the result showed 119. It is
also repeated on every content block of one API message (r04: a thinking block and a tool_use
block carried the same message id and usage). The adapter therefore charges tokens only from
`result` events. In `-p` mode that means **once, at the end of the run**, so harness-side token
budgets cannot stop a single-prompt run part-way. Use the provider's own limits (below) for that.
`usage_tokens` = input + output + cache creation + cache read.

### cost_reporting: verified (client-computed list price)

`result.total_cost_usd` is **cumulative per process**. `model_usage_since_last_result[*].costUSD`
is the delta. Evidence from r05, two results in one stream-json session: `0.000077665`, then
cumulative `0.00028735` with delta `0.000209685`, and 0.000077665 + 0.000209685 = 0.00028735.
The adapter records the delta as `cost_usd` and the cumulative figure as
`total_cost_usd_cumulative`.

**Caveat:** `modelUsage.*.costBasis` is `"list"`. The CLI computes cost at list price; it is not
an invoice.

### resume: verified (needs the session store)

- **r03a:** `B --max-turns 2 --session-id 7b0c1f8e-… < "Remember this codeword: PINEAPPLE. Reply
  with just OK."`, with `$HOME/.claude` bind-mounted from the host.
- **r03b:** a *new container* with the same mount ran `B --max-turns 2 --resume 7b0c1f8e-… <
  "What is the codeword I gave you earlier?"`. The result was `"PINEAPPLE"` and the
  `session_id` was unchanged.
- **r03c:** the same resume without the mount failed. stderr: `No conversation found with session
  ID: 7b0c1f8e-…`; result `error_during_execution`, exit 1, cost 0.

The transcript is stored at `$HOME/.claude/projects/-workspace/<session id>.jsonl` and is keyed
by the working directory. The harness's `$HOME` is a tmpfs, so resume across sandboxes needs
that directory persisted, per agent. It must never be shared between agents: it holds the full
transcript.

### midrun_injection: verified (stream-json input)

**r04.** Command: `B --input-format stream-json --replay-user-messages --max-turns 6`, run with
`docker run -i`. Timeline, in seconds from launch:

| t (s) | stdin | stdout |
|---|---|---|
| 0.0 | user message: run `sleep 8 && echo first-done`, then reply FIRST | |
| 2.5 | | `tool_use` Bash `sleep 8 …` |
| 3.5 | user message: also create `injected.txt`, then reply SECOND | |
| 10.6 | | `tool_result` "first-done", then the injected user message (replayed) |
| 11.5 to 12.3 | | `tool_use` creating `injected.txt`, then text "SECOND", then one result (`num_turns: 3`, `success`) |

The injected message was taken at the turn boundary after the running tool, in the same turn
sequence. The process stays alive while stdin is open and exits after stdin closes.

**r05.** The agent ran `sleep 40`. At t=4.7 s the harness sent
`{"type":"control_request","request_id":"weave-int-1","request":{"subtype":"interrupt"}}`. By
t=4.74 s the stream showed:

- `control_response` with `subtype: success`;
- a `tool_result` with `is_error: true`;
- the message "[Request interrupted by user for tool use]";
- a result with `subtype: error_during_execution`, `terminal_reason: aborted_tools`.

A follow-up user message then ran to `success` in the same process (`result_index: 1`).

### budget_controls: verified (provider-enforced, checked between turns)

- **r06:** `--max-turns 1` gave a result with `subtype: error_max_turns`, `terminal_reason:
  max_turns`, `errors: ["Reached maximum number of turns (1)"]`, exit 1. The single model turn
  had already issued two parallel tool calls, and both ran.
- **r07:** `--max-budget-usd 0.0001` gave `subtype: error_max_budget_usd`, `terminal_reason:
  budget_exhausted`, `errors: ["Reached maximum budget ($0.0001)"]`, exit 1, after spending
  `0.000147035`.

**Caveat:** the spend limit is checked after each API call, so a run can overshoot it by one
call. The adapter passes `--max-turns` from `AgentLaunchSpec.max_turns` and `--max-budget-usd`
from `extra["max_budget_usd"]`. A provider-enforced stop exits 1, so the session records
`error`. The trace's `error` event names the cause (`error_max_turns`, `error_max_budget_usd`).

## Egress

| Configuration | Allowed | Denied |
|---|---|---|
| r01: no quiet env | `api.anthropic.com:443` (7 tunnels) | `http-intake.logs.us5.datadoghq.com:443` |
| r02 to r07, demo: adapter's quiet env | `api.anthropic.com:443` | none |

The CLI honors `HTTPS_PROXY`. All traffic went through the proxy, and the run succeeded even
when the telemetry host was denied. With the telemetry variables set, init reports
`analytics_disabled: true` and the built-in telemetry plugin is not loaded.

## Trace mapping

| stream-json | Trace event |
|---|---|
| `system/init` | `message` with `event: init` (session id, model, cwd, tools, permission mode, version, api key *source name*) |
| `system/thinking_tokens`, `system/ui_invalidate` | not recorded (estimates and UI noise; still in `stdout.log`) |
| other `system` subtypes | `message` with `event: system` and the subtype |
| assistant `text` | `message` |
| assistant `tool_use` | `tool_call` (counts toward the tool-call budget) |
| assistant `thinking` / `redacted_thinking` | `message` with `block: thinking` and `unavailable: ["thinking"]`; content and signature are never recorded |
| assistant `error` field | `error` |
| user string content / text block | `message` (`role: user`; injected or replayed messages) |
| user `tool_result` | `tool_result` (content clipped at 8000 chars) |
| `result` | `usage` (tokens, `cost_usd` delta, `total_cost_usd_cumulative`, subtype, turns, terminal reason), plus `error` when `is_error` |
| `control_response` | `message` with `event: control_response` |

## End-to-end demo

`packages/weave_core/tests/session/test_session_claude_code_paid.py` runs two Claude Code agents
through `weave_core.session` on a tiny fixture repository. It is skipped unless
`WEAVE_ALLOW_PAID_TESTS=1` and `ANTHROPIC_API_KEY` are set. Settings:

- network `provider_only`;
- `max_turns=4` and `max_budget_usd=0.10` per agent;
- harness budgets: per agent cost 0.10 USD, 10 tool calls, 300 s; total 0.25 USD.

One run (`run-claude-code-demo`, 2026-11-26):

- **Run:** outcome `completed`; both agents `completed`.
- **Traces:** `instruction, message×2, tool_call, tool_result, message, tool_call, tool_result,
  message, usage, snapshot, termination`; nothing unavailable in `usage`.
- **Usage:**

  | Agent | Input tokens | Output tokens | Cache creation | Cache read | Cost |
  |---|---|---|---|---|---|
  | alpha | 8 | 475 | 2128 | 3395 | USD 0.000538 |
  | beta | 8 | 420 | 2069 | 3383 | USD 0.000503 |

- **Results:** final patches added `NOTES.md` / `TODO.md` with the requested line.
- **Egress:** no denials.
- **Key and cleanup:** an in-process check found the key in no file of the run directory, and no
  labelled container or network was left behind.

## Open risks

- **Stdin for interventions.** The runner has no attached stdin yet (see above). Until it does,
  interventions can only be stop-and-resume, and resume needs a persisted per-agent session
  store.
- **Usage granularity.** Tokens and cost arrive only on `result`, so harness budgets act after
  the fact in `-p` mode. The provider's `--max-budget-usd` / `--max-turns` are the real-time
  limits, and they can overshoot by one API call.
- **Cost basis.** Cost is client-computed at list price (`costBasis: "list"`), not billed amounts.
- **`--bare` behavior.** It skips repository `CLAUDE.md` discovery. Whether agents should see
  environment-provided agent instructions is an experiment-design choice.
- **Extra output tokens.** `result.usage.output_tokens` (119 in r01) exceeded the sum of
  per-message snapshots, and more API connections were made than model turns. The CLI appears to
  make auxiliary model calls; they are included in the reported totals.
- **Version drift.** Stream fields beyond those mapped here (`stop_details`, `iterations`, many
  init fields) are not relied on. Re-verify the matrix when the CLI version changes; the matrix
  file is versioned.
- **Image pinning.** The image is pinned by npm version, not by digest (same policy as the base
  image; see `packages/weave_core/docker/README.md`).
