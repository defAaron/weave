"""ClaudeCodeAdapter against stream-json recorded from real Claude Code 2.1.332 runs (sanitized:
placeholder ids, no thinking signatures, trimmed init lists). No network, no cost."""

from __future__ import annotations

import json
import math
import time
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from weave_contracts.schemas import validate
from weave_core.adapters.base import AgentLaunchSpec, ParsedEvent
from weave_core.adapters.claude_code import (
    ALLOWED_HOSTS,
    CLAUDE_CODE_VERSION,
    CREDENTIAL_ENV,
    PROMPT_ENV,
    QUIET_ENV,
    SETTING_FLAGS,
    TOKEN_KEYS,
    ClaudeCodeAdapter,
)
from weave_core.budget.enforcer import AgentBudget, BudgetLimits
from weave_core.capabilities import Capability, Status
from weave_core.trace import TraceRecorder
from weave_core.trace.writer import JsonlTraceWriter

FIXTURES = Path(__file__).parent / "fixtures" / "claude_code"
PROMPT = PurePosixPath("/weave/input/prompt.md")


def spec(**kwargs: Any) -> AgentLaunchSpec:
    return AgentLaunchSpec(
        agent_id="a1", role="impl", model="claude-haiku-5-5", prompt_file=PROMPT, **kwargs
    )


def parse_fixture(name: str) -> list[ParsedEvent]:
    adapter = ClaudeCodeAdapter()
    out: list[ParsedEvent] = []
    for line in (FIXTURES / f"{name}.jsonl").read_text().splitlines():
        out.extend(adapter.parse_line(line))
    return out


def kinds(events: list[ParsedEvent]) -> list[str]:
    return [e.kind for e in events]


# -- capabilities and launch ------------------------------------------------------------------


def test_capability_matrix_is_versioned_and_evidenced() -> None:
    caps = ClaudeCodeAdapter().capabilities()
    assert caps.provider == "claude_code"
    assert caps.provider_version == CLAUDE_CODE_VERSION
    assert set(caps.entries) == set(Capability)
    for cap, entry in caps.entries.items():
        assert entry.status is Status.VERIFIED, cap
        assert entry.evidence and "r0" in entry.evidence, cap


def test_build_command_defaults() -> None:
    cmd = ClaudeCodeAdapter().build_command(spec(max_turns=4))
    assert list(cmd.argv[:4]) == ["bash", "-c", f'exec claude "$@" < "${PROMPT_ENV}"', "claude"]
    flags = list(cmd.argv[4:])
    assert flags == [
        "--bare",
        "-p",
        "--output-format", "stream-json",
        "--verbose",
        "--model", "claude-haiku-5-5",
        "--permission-mode", "bypassPermissions",
        "--max-turns", "4",
    ]  # fmt: skip
    assert cmd.env == {**QUIET_ENV, PROMPT_ENV: str(PROMPT)}
    assert list(cmd.credential_env) == [CREDENTIAL_ENV]
    assert list(cmd.allowed_hosts) == list(ALLOWED_HOSTS) == ["api.anthropic.com"]
    assert CREDENTIAL_ENV not in cmd.env


def test_build_command_options() -> None:
    sid = "7b0c1f8e-2d3a-4c5b-9e6f-0a1b2c3d4e5f"
    cmd = ClaudeCodeAdapter().build_command(
        spec(extra={"max_budget_usd": 0.5, "resume": sid, "bare": False})
    )
    flags = list(cmd.argv[4:])
    assert "--bare" not in flags and "--max-turns" not in flags
    assert flags[flags.index("--max-budget-usd") + 1] == "0.5"
    assert flags[flags.index("--resume") + 1] == sid
    cmd = ClaudeCodeAdapter().build_command(
        spec(extra={"session_id": sid, "no_session_persistence": True})
    )
    assert "--session-id" in cmd.argv and "--no-session-persistence" in cmd.argv


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max"])
def test_build_command_effort_and_autocompact(effort: str) -> None:
    cmd = ClaudeCodeAdapter().build_command(
        spec(extra={"effort": effort, "autocompact_tokens": 100_000})
    )
    flags = list(cmd.argv[4:])
    assert flags[flags.index("--effort") + 1] == effort
    assert flags[flags.index("--autocompact") + 1] == "100000"


def test_settings_match_the_flags() -> None:
    adapter = ClaudeCodeAdapter()
    cmd = adapter.build_command(
        spec(
            max_turns=7,
            extra={"effort": "low", "autocompact_tokens": 120_000, "max_budget_usd": 0.123456789},
        )
    )
    flags = list(cmd.argv[4:])
    assert cmd.settings == {
        "effort": "low",
        "autocompact_tokens": 120_000,
        "max_turns": 7,
        "max_budget_usd": 0.123457,  # what the flag carries, not what was asked for
    }
    on_command_line = {k: flags[flags.index(f) + 1] for k, f in SETTING_FLAGS.items()}
    assert on_command_line == {k: str(v) for k, v in cmd.settings.items()}

    unset = adapter.build_command(spec())
    assert unset.settings == dict.fromkeys(SETTING_FLAGS)
    assert not set(SETTING_FLAGS.values()) & set(unset.argv)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"extra": {"effort": "silly"}},
        {"extra": {"effort": "LOW"}},
        {"extra": {"effort": ""}},
        {"extra": {"effort": 1}},
        {"extra": {"effort": ["low"]}},
        {"extra": {"autocompact_tokens": 99_999}},
        {"extra": {"autocompact_tokens": 100_000.0}},
        {"extra": {"autocompact_tokens": "100000"}},
        {"extra": {"autocompact_tokens": "auto"}},
        {"extra": {"autocompact_tokens": True}},
        {"extra": {"max_budget_usd": math.inf}},
        {"extra": {"max_budget_usd": math.nan}},
        {"extra": {"unknown": 1}},
        {"extra": {"max_budget_usd": 0}},
        {"extra": {"max_budget_usd": -1}},
        {"extra": {"max_budget_usd": "1"}},
        {"extra": {"resume": "not-a-uuid"}},
        {
            "extra": {
                "resume": "7b0c1f8e-2d3a-4c5b-9e6f-0a1b2c3d4e5f",
                "session_id": "7b0c1f8e-2d3a-4c5b-9e6f-0a1b2c3d4e5e",
            }
        },
        {"max_turns": 0},
    ],
)
def test_build_command_rejects_bad_options(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        ClaudeCodeAdapter().build_command(spec(**kwargs))


def test_build_command_rejects_bad_model() -> None:
    with pytest.raises(ValueError):
        ClaudeCodeAdapter().build_command(
            AgentLaunchSpec(agent_id="a", role="r", model="x; rm -rf /", prompt_file=PROMPT)
        )


# -- parsing recorded runs --------------------------------------------------------------------


def test_tool_call_run() -> None:
    events = parse_fixture("tool_call")
    assert kinds(events) == ["message", "tool_call", "tool_result", "message", "usage"]
    init, call, result, text, usage = events
    assert init.payload["event"] == "init"
    assert init.payload["api_key_source"] == "ANTHROPIC_API_KEY"  # the variable name, not a value
    assert call.is_tool_call and call.payload["name"] == "Bash"
    assert "hello.txt" in call.payload["input"]["command"]
    assert result.payload["id"] == call.payload["id"]
    assert result.payload == {"id": call.payload["id"], "is_error": False, "content": "hello"}
    assert text.payload["text"] == "DONE"
    assert usage.unavailable == ()
    keys = (
        "input_tokens",
        "output_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
    )
    assert usage.usage_tokens == sum(usage.payload[k] for k in keys)
    assert usage.cost_usd is not None and usage.cost_usd > 0
    assert usage.payload["cost_usd"] == usage.cost_usd == usage.payload["total_cost_usd_cumulative"]
    assert usage.payload["subtype"] == "success" and usage.payload["is_error"] is False
    # Per-message usage on assistant events is never charged.
    assert all(e.usage_tokens is None for e in events if e.kind != "usage")


def test_injected_message_is_consumed_mid_run() -> None:
    events = parse_fixture("injection")
    seq = [
        (e.kind, e.payload.get("role"), str(e.payload.get("text", ""))[:20])
        for e in events
        if e.kind in ("message", "tool_call", "tool_result")
        and e.payload.get("event") != "init"
        and e.payload.get("block") is None
    ]
    injected = next(i for i, s in enumerate(seq) if s[2].startswith("Additional instruct"))
    # Replayed after the first tool's result, before the agent's next tool call.
    assert seq[injected - 1][0] == "tool_result"
    assert seq[injected + 1][0] == "tool_call"
    assert kinds(events).count("usage") == 1
    assert next(e for e in events if e.kind == "usage").payload["subtype"] == "success"


def test_thinking_blocks_record_no_content() -> None:
    events = parse_fixture("injection")
    thinking = [e for e in events if e.payload.get("block") == "thinking"]
    assert thinking
    for e in thinking:
        assert tuple(e.unavailable) == ("thinking",)
        assert set(e.payload) == {"role", "message_id", "model", "block"}


def test_interrupt_and_cost_deltas() -> None:
    events = parse_fixture("interrupt")
    control = [e for e in events if e.payload.get("event") == "control_response"]
    assert control[0].payload == {
        "event": "control_response",
        "subtype": "success",
        "request_id": "weave-int-1",
    }
    rejected = next(e for e in events if e.kind == "tool_result")
    assert rejected.payload["is_error"] is True
    usages = [e for e in events if e.kind == "usage"]
    assert [u.payload["result_index"] for u in usages] == [0, 1]
    errors = [e for e in events if e.kind == "error"]
    assert errors[0].payload["error"] == "error_during_execution"
    assert errors[0].payload["terminal_reason"] == "aborted_tools"
    # total_cost_usd is cumulative; the adapter charges deltas that add up to it.
    costs = [u.cost_usd for u in usages]
    assert all(c is not None for c in costs)
    total = usages[-1].payload["total_cost_usd_cumulative"]
    assert math.isclose(sum(c for c in costs if c is not None), total, rel_tol=1e-9)
    assert costs[1] is not None and costs[1] < total


@pytest.mark.parametrize(
    ("fixture", "error", "reason"),
    [
        ("max_turns", "error_max_turns", "max_turns"),
        ("max_budget", "error_max_budget_usd", "budget_exhausted"),
        ("resume_missing", "error_during_execution", None),
    ],
)
def test_provider_limits_surface_as_errors(fixture: str, error: str, reason: str | None) -> None:
    events = parse_fixture(fixture)
    err = [e for e in events if e.kind == "error"]
    assert err and err[-1].payload["error"] == error
    if reason is not None:
        assert err[-1].payload["terminal_reason"] == reason
    assert kinds(events).count("usage") == 1


@pytest.mark.parametrize(
    ("result", "stop"),
    [
        (
            {"subtype": "error_max_budget_usd", "terminal_reason": "budget_exhausted"},
            ("max_budget_usd", "budget_exhausted"),
        ),
        ({"subtype": "error_max_budget_usd"}, ("max_budget_usd", "budget_exhausted")),
        (
            {"subtype": "error_max_turns", "terminal_reason": "max_turns"},
            ("max_turns", "budget_exhausted"),
        ),
        (
            {"subtype": "success", "terminal_reason": "rapid_refill_breaker"},
            ("rapid_refill_breaker", "error"),
        ),
        (
            {"subtype": "success", "terminal_reason": "api_error"},
            ("api_error", "environment_failure"),
        ),
        (
            {"subtype": "success", "terminal_reason": "api_error", "api_error_status": 400},
            ("api_error", "error"),
        ),
        ({"subtype": "error_during_execution"}, ("error_during_execution", "error")),
        ({"subtype": "success", "terminal_reason": "completed", "is_error": False}, None),
    ],
)
def test_provider_stop(result: dict[str, object], stop: tuple[str, str] | None) -> None:
    line = json.dumps({"type": "result", "is_error": True, **result})
    usage = next(e for e in ClaudeCodeAdapter().parse_line(line) if e.kind == "usage")
    expected = None if stop is None else {"detail": stop[0], "reason": stop[1]}
    assert usage.payload["provider_stop"] == expected


def test_resumed_session_recalls() -> None:
    events = parse_fixture("resume")
    texts = [e.payload.get("text") for e in events if e.kind == "message"]
    assert "PINEAPPLE" in texts


def test_not_logged_in_is_an_error() -> None:
    events = parse_fixture("not_logged_in")
    errors = [e for e in events if e.kind == "error"]
    assert errors[0].payload["error"] == "authentication_failed"
    assert errors[0].payload["api_error"] is True
    usage = next(e for e in events if e.kind == "usage")
    assert usage.cost_usd == 0.0


def test_unparseable_and_unknown_lines() -> None:
    adapter = ClaudeCodeAdapter()
    (bad,) = adapter.parse_line("not json")
    assert bad.kind == "error" and bad.source == "derived"
    (bad,) = adapter.parse_line("[1, 2]")
    assert bad.kind == "error"
    (other,) = adapter.parse_line('{"type": "stream_event"}')
    assert other.kind == "message" and other.source == "derived"
    assert adapter.parse_line('{"type": "system", "subtype": "thinking_tokens"}') == []


def test_compaction_is_recorded() -> None:
    """Field names and values as CLI 2.1.332 emitted them against the local fake server."""
    adapter = ClaudeCodeAdapter()

    def parse(**obj: Any) -> ParsedEvent:
        (event,) = adapter.parse_line(json.dumps(obj))
        return event

    metadata = {
        "trigger": "auto",
        "pre_tokens": 66672,
        "post_tokens": 7279,
        "cumulative_dropped_tokens": 59393,
        "duration_ms": 17,
    }
    boundary = parse(type="system", subtype="compact_boundary", compact_metadata=metadata)
    assert boundary.kind == "message" and boundary.unavailable == ()
    assert boundary.usage_tokens is None  # the CLI's own count, never charged as usage
    assert boundary.payload == {
        "event": "system",
        "subtype": "compact_boundary",
        "trigger": "auto",
        "pre_tokens": 66672,
        "post_tokens": 7279,
        "duration_ms": 17,
    }
    bare = parse(type="system", subtype="compact_boundary")
    assert bare.unavailable == ("trigger", "pre_tokens", "post_tokens", "duration_ms")

    failed = parse(
        type="system", subtype="status", status=None, compact_result="failed", compact_error="x"
    )
    assert failed.payload == {
        "event": "system",
        "subtype": "status",
        "status": None,
        "compact_result": "failed",
        "compact_error": "x",
    }

    content = [{"type": "text", "text": "This session is being continued"}]
    summary = parse(type="user", isSynthetic=True, message={"role": "user", "content": content})
    assert summary.payload["synthetic"] is True


def test_result_without_cost_marks_it_unavailable() -> None:
    line = json.dumps({"type": "result", "result_index": 1, "usage": {"input_tokens": 3}})
    (usage,) = ClaudeCodeAdapter().parse_line(line)
    assert usage.cost_usd is None
    assert "cost_usd" in usage.unavailable and "output_tokens" in usage.unavailable
    # result.usage alone is not a total: it leaves out compaction and other auxiliary calls.
    assert usage.usage_tokens is None and "input_tokens" in usage.unavailable
    assert usage.payload["usage_source"] is None
    assert usage.payload["main_loop_usage"] == {"input_tokens": 3}


def model_counts(*counts: int, cost: float = 0.5) -> dict[str, Any]:
    names = ("inputTokens", "outputTokens", "cacheCreationInputTokens", "cacheReadInputTokens")
    return {**dict(zip(names, counts, strict=True)), "costUSD": cost}


def result_usage(**fields: Any) -> ParsedEvent:
    main_loop = dict(zip(TOKEN_KEYS, (1, 2, 3, 4), strict=True))
    line = json.dumps({"type": "result", "usage": main_loop, **fields})
    (usage,) = ClaudeCodeAdapter().parse_line(line)
    assert usage.payload["main_loop_usage"] == main_loop
    return usage


def test_tokens_cover_every_model_and_call() -> None:
    since = {"main": model_counts(10, 20, 30, 40), "aux": model_counts(1, 2, 3, 4, cost=0.25)}
    cumulative = {"main": model_counts(90, 90, 90, 90)}
    usage = result_usage(result_index=1, model_usage_since_last_result=since, modelUsage=cumulative)
    assert [usage.payload[k] for k in TOKEN_KEYS] == [11, 22, 33, 44]
    assert usage.usage_tokens == 110 and usage.cost_usd == 0.75 and usage.unavailable == ()
    assert usage.payload["usage_source"] == "model_usage_since_last_result"
    assert usage.payload["model_usage"]["aux"] == {
        **dict(zip(TOKEN_KEYS, (1, 2, 3, 4), strict=True)),
        "cost_usd": 0.25,
    }


def test_cumulative_usage_stands_in_only_for_the_first_result() -> None:
    cumulative = {"main": model_counts(10, 20, 30, 40)}
    first = result_usage(result_index=0, modelUsage=cumulative)
    assert first.payload["usage_source"] == "modelUsage" and first.usage_tokens == 100
    later = result_usage(result_index=1, modelUsage=cumulative)
    assert later.payload["usage_source"] is None and later.usage_tokens is None
    assert set(TOKEN_KEYS) <= set(later.unavailable) and not set(TOKEN_KEYS) & set(later.payload)


def test_incomplete_token_counts_are_unavailable() -> None:
    partial = model_counts(1, 2, 3, 4)
    del partial["outputTokens"]
    since = {"main": model_counts(10, 20, 30, 40), "aux": partial}
    usage = result_usage(result_index=0, model_usage_since_last_result=since, modelUsage=since)
    assert usage.unavailable == ("output_tokens",) and "output_tokens" not in usage.payload
    assert usage.usage_tokens == 11 + 33 + 44
    # Less than the main loop alone used: not a complete figure either.
    usage = result_usage(
        result_index=0, model_usage_since_last_result={"main": model_counts(0, 2, 3, 4)}
    )
    assert usage.unavailable == ("input_tokens",)


@pytest.mark.parametrize(
    ("fixture", "totals", "main_loops"),
    [
        ("injection", [(10, 279, 531, 4996)], None),
        ("interrupt", [(4, 96, 113, 1514), (6, 208, 553, 3596)], None),
        ("max_budget", [(6, 166, 253, 3181)], [(4, 83, 153, 1514)]),
        ("max_turns", [(4, 242, 118, 1514)], None),
        ("not_logged_in", [(0, 0, 0, 0)], None),
        ("resume", [(4, 10, 28, 1611)], None),
        ("resume_missing", [(0, 0, 0, 0)], None),
        ("tool_call", [(6, 118, 122, 3238)], None),
    ],
)
def test_recorded_token_totals(
    fixture: str, totals: list[tuple[int, ...]], main_loops: list[tuple[int, ...]] | None
) -> None:
    """Real recordings. Only in ``max_budget`` did the CLI make calls outside ``result.usage``."""
    usages = [e for e in parse_fixture(fixture) if e.kind == "usage"]
    assert [tuple(u.payload[k] for k in TOKEN_KEYS) for u in usages] == totals
    loops = [tuple(u.payload["main_loop_usage"][k] for k in TOKEN_KEYS) for u in usages]
    assert loops == (main_loops or totals)
    assert [u.usage_tokens for u in usages] == [sum(t) for t in totals]


def test_long_tool_output_is_clipped() -> None:
    line = json.dumps(
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "t", "content": "x" * 20000}],
            },
        }
    )
    (event,) = ClaudeCodeAdapter().parse_line(line)
    assert len(event.payload["content"]) < 9000


# -- recorder and budget ----------------------------------------------------------------------


@pytest.mark.parametrize("fixture", sorted(p.stem for p in FIXTURES.glob("*.jsonl")))
def test_fixtures_record_as_valid_traces(tmp_path: Path, fixture: str) -> None:
    adapter = ClaudeCodeAdapter()
    caps = adapter.capabilities()
    budget = AgentBudget(BudgetLimits(cost_usd=1.0, tokens=10**7), caps, time.monotonic())
    writer = JsonlTraceWriter(tmp_path / "trace.jsonl", "run-x", "a1", fsync=False)
    with TraceRecorder(writer, adapter, tmp_path / "stdout.log", fsync=False) as rec:
        for line in (FIXTURES / f"{fixture}.jsonl").read_text().splitlines():
            for recorded in rec.record_line(line):
                assert budget.observe(recorded.parsed) is None
    records = [json.loads(x) for x in (tmp_path / "trace.jsonl").read_text().splitlines()]
    for record in records:
        validate("trace-event", record)
        assert record["kind"] != "error" or record["source"] == "provider_native"
        assert "signature" not in json.dumps(record["payload"])
    usage = [r for r in records if r["kind"] == "usage"]
    assert usage and all("cost_usd" in r["payload"] for r in usage)
    # All telemetry is verified, so there is no capability notice.
    assert records[0]["source"] == "provider_native"
    snap = budget.snapshot(time.monotonic())
    assert snap["unenforceable"] == [] and snap["used"]["cost_usd"] is not None
