from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from weave_core.trace import JsonlTraceWriter, summarize

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def test_summarize_empty_trace(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    JsonlTraceWriter(path, "r", "a").close()
    summary = summarize(path)
    assert summary.events == 0 and summary.counts == {}
    assert summary.total_tokens is None and summary.tool_calls == 0
    assert summary.first_ts is None and summary.last_ts is None
    assert summary.unavailable == frozenset()


def test_summarize_token_rules_are_exact(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    ticks = iter(T0 + timedelta(seconds=i) for i in range(100))
    with JsonlTraceWriter(path, "r", "a", clock=lambda: next(ticks), fsync=False) as w:
        w.append("usage", {"input_tokens": 100, "output_tokens": 20}, source="provider_native")
        # total_tokens wins over the parts when both are present.
        w.append(
            "usage",
            {"input_tokens": 1, "output_tokens": 2, "total_tokens": 5},
            source="provider_native",
        )
        # Only one part reported: the other is unavailable, total counts what was reported.
        w.append("usage", {"input_tokens": 7}, source="derived", unavailable=["output_tokens"])
        # Non-integer values are never coerced.
        w.append("usage", {"input_tokens": True, "output_tokens": "9"}, source="provider_native")
        w.append("usage", {}, source="provider_native", unavailable=["input_tokens", "cost_usd"])
        w.append("tool_call", {"name": "shell"}, source="provider_native")
        # input_tokens outside a usage event is not counted.
        w.append("message", {"input_tokens": 1000}, source="provider_native")
    summary = summarize(path)
    assert summary.events == 7
    assert summary.counts == {"usage": 5, "tool_call": 1, "message": 1}
    assert summary.input_tokens == 108
    assert summary.output_tokens == 22
    assert summary.total_tokens == 120 + 5 + 7
    assert summary.tool_calls == 1
    assert summary.first_ts == T0 and summary.last_ts == T0 + timedelta(seconds=6)
    assert summary.unavailable == frozenset({"output_tokens", "input_tokens", "cost_usd"})


def test_summarize_usage_without_tokens_is_none(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    with JsonlTraceWriter(path, "r", "a", fsync=False) as w:
        w.append("usage", {}, source="provider_native", unavailable=["input_tokens"])
    assert summarize(path).total_tokens is None
