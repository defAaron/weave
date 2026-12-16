"""Claude Code adapter: runs the ``claude`` CLI headless in the agent sandbox and maps its
``stream-json`` output to trace events.

Verified against Claude Code 2.1.332 in ``weave/agent-sandbox:0.1.0-claude`` (see
``docs/providers/claude-code.md`` and the capability matrix in
``adapters/capabilities/claude_code-2.1.332.json``). What was observed and how it is mapped:

- ``system``/``init`` -> ``message`` (session id, model, tools, permission mode, CLI version).
  ``system``/``compact_boundary`` (one per completed compaction) and ``system``/``status`` ->
  ``message`` with the fields in :data:`COMPACT_FIELDS` and :data:`STATUS_FIELDS`. Other
  ``system`` subtypes -> ``message`` with the subtype only; ``thinking_tokens`` (a running
  *estimate*) and ``ui_invalidate`` (UI noise) are not recorded (they stay in ``stdout.log``).
- ``assistant`` -> one event per content block: ``text`` -> ``message``; ``tool_use`` ->
  ``tool_call`` (counted for the tool-call budget); ``thinking``/``redacted_thinking`` -> a
  ``message`` that records only that a block occurred (``thinking`` listed unavailable; content and
  signature are never recorded). An assistant event with an ``error`` field (for example
  ``authentication_failed``) -> ``error``.
- Per-message ``usage`` on ``assistant`` events is **not** used: it is the stream-start snapshot
  (``output_tokens`` is not final) and is repeated on every content block of one API message.
- ``user`` -> ``tool_result`` per ``tool_result`` block, ``message`` per text block or plain-string
  content (injected or replayed user messages). Messages the CLI wrote itself (``isSynthetic``, such
  as the summary after a compaction) are marked ``synthetic``.
- ``result`` -> ``usage`` with the token counts and cost since the previous result, summed over the
  models in ``model_usage_since_last_result``. That covers every call the CLI made, including
  compactions. ``result.usage`` leaves those out, so it is recorded apart as ``main_loop_usage`` and
  never used as the total. ``modelUsage`` and ``total_cost_usd`` are cumulative, so they stand in
  only for the first result. ``usage_source`` names the field the counts came from. A count with no
  complete figure is listed unavailable. ``usage_tokens`` is input + output + cache creation +
  cache read tokens. An error result (``is_error``) also yields an ``error`` event
  (``error_max_turns``, ``error_max_budget_usd``, ``error_during_execution``, ...).
- ``control_response`` -> ``message``. Anything else -> a derived ``message`` naming the type.

Cost is what the CLI reports (``costBasis: "list"``: computed by the client at list price), not an
invoice.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, Final

from weave_core.adapters.base import (
    PROVIDER_STOP,
    AgentLaunchSpec,
    LaunchCommand,
    ParsedEvent,
    SettingValue,
)
from weave_core.capabilities import CapabilityMatrix

CLAUDE_CODE_VERSION: Final = "2.1.332"
CLAUDE_CODE_IMAGE: Final = "weave/agent-sandbox:0.1.0-claude"
"""Agent image with the pinned CLI (``packages/weave_core/docker/agent-sandbox-claude``)."""
CREDENTIAL_ENV: Final = "ANTHROPIC_API_KEY"
ALLOWED_HOSTS: Final = ("api.anthropic.com",)
"""The only host the CLI contacted with :data:`QUIET_ENV` set (proxy decision logs)."""
QUIET_ENV: Final[Mapping[str, str]] = {
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "DISABLE_TELEMETRY": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "DISABLE_AUTOUPDATER": "1",
}
"""Without these the CLI also tried ``http-intake.logs.us5.datadoghq.com`` (denied)."""
PROMPT_ENV: Final = "WEAVE_PROMPT_FILE"
MATRIX_FILE: Final = Path(__file__).with_name("capabilities") / (
    f"claude_code-{CLAUDE_CODE_VERSION}.json"
)

TEXT_LIMIT: Final = 8000
"""Longest text or tool output recorded in a trace payload (the full line is in stdout.log)."""
IGNORED_SYSTEM: Final = frozenset({"thinking_tokens", "ui_invalidate"})
EXTRA_KEYS: Final = frozenset(
    {
        "effort",
        "autocompact_tokens",
        "max_budget_usd",
        "session_id",
        "resume",
        "no_session_persistence",
        "bare",
    }
)
EFFORT_LEVELS: Final = ("low", "medium", "high", "xhigh", "max")
"""Levels the CLI accepts. It only warns about any other value and then uses its default."""
MIN_AUTOCOMPACT_TOKENS: Final = 100_000
"""Smallest ``--autocompact`` window the CLI accepts."""
SETTING_FLAGS: Final[Mapping[str, str]] = {
    "effort": "--effort",
    "autocompact_tokens": "--autocompact",
    "max_turns": "--max-turns",
    "max_budget_usd": "--max-budget-usd",
}
"""Options recorded in the run manifest (``LaunchCommand.settings``) and their flags."""
COMPACT_FIELDS: Final = ("trigger", "pre_tokens", "post_tokens", "duration_ms")
"""From ``compact_metadata``. The token counts are the CLI's own (last reported usage plus its
estimate of what came after), not provider usage."""
STATUS_FIELDS: Final = ("status", "compact_result", "compact_error")
UUID_RE: Final = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
MODEL_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,127}$")
TOKEN_KEYS: Final = (
    "input_tokens",
    "output_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
)
MODEL_USAGE_KEYS: Final[Mapping[str, str]] = {
    "input_tokens": "inputTokens",
    "output_tokens": "outputTokens",
    "cache_creation_input_tokens": "cacheCreationInputTokens",
    "cache_read_input_tokens": "cacheReadInputTokens",
}
"""Names of :data:`TOKEN_KEYS` in the CLI's per-model usage."""


def _clip(value: Any) -> Any:
    if isinstance(value, str) and len(value) > TEXT_LIMIT:
        return value[:TEXT_LIMIT] + f"... [{len(value) - TEXT_LIMIT} chars truncated]"
    return value


def _tool_result_text(content: Any) -> Any:
    """Tool result content is a string or a list of blocks; keep text, name other blocks."""
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
            elif isinstance(block, dict):
                parts.append(f"[{block.get('type', 'block')}]")
        return _clip("\n".join(parts))
    return _clip(content)


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _non_negative_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _non_negative_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        return None
    return float(value)


class ClaudeCodeAdapter:
    """``ProviderAdapter`` for the Claude Code CLI (headless ``-p``, ``stream-json``).

    ``AgentLaunchSpec.extra`` accepts ``effort`` (one of :data:`EFFORT_LEVELS`),
    ``autocompact_tokens`` (int, the auto-compaction window; the CLI compacts well below it, see
    ``docs/providers/claude-code.md``), ``max_budget_usd`` (float, the CLI's own spend cap),
    ``session_id`` (UUID for a new session), ``resume`` (session id to continue; needs the
    session store from the earlier run in ``$HOME/.claude``), ``no_session_persistence`` (bool),
    and ``bare`` (bool, default True: no hooks, plugins sync, CLAUDE.md auto-discovery, or
    keychain/OAuth; authentication is strictly ``ANTHROPIC_API_KEY``).
    """

    name = "claude_code"

    def __init__(self, matrix_file: Path = MATRIX_FILE) -> None:
        self._matrix_file = matrix_file

    def capabilities(self) -> CapabilityMatrix:
        return CapabilityMatrix.model_validate_json(self._matrix_file.read_text(encoding="utf-8"))

    def support_files(self) -> dict[PurePosixPath, Path]:
        """Nothing to mount: the CLI is in the image and the prompt is in the input directory."""
        return {}

    # -- launch -----------------------------------------------------------------------------

    @staticmethod
    def _settings(spec: AgentLaunchSpec) -> dict[str, SettingValue]:
        """Validated :data:`SETTING_FLAGS` options; ``None`` where not set. The flags are rendered
        from this mapping, so the manifest cannot disagree with the command line."""
        effort = spec.extra.get("effort")
        if effort is not None and effort not in EFFORT_LEVELS:
            raise ValueError(f"effort must be one of {list(EFFORT_LEVELS)}, got {effort!r}")
        window = spec.extra.get("autocompact_tokens")
        if window is not None:
            value = _non_negative_int(window)
            if value is None or value < MIN_AUTOCOMPACT_TOKENS:
                raise ValueError(
                    f"autocompact_tokens must be an integer >= {MIN_AUTOCOMPACT_TOKENS}, "
                    f"got {window!r}"
                )
        if spec.max_turns is not None and spec.max_turns < 1:
            raise ValueError("max_turns must be >= 1")
        budget = spec.extra.get("max_budget_usd")
        if budget is not None:
            amount = _non_negative_float(budget)
            if amount is None or amount == 0 or not math.isfinite(amount):
                raise ValueError(f"max_budget_usd must be a positive number, got {budget!r}")
            budget = float(f"{amount:g}")  # the precision the flag carries
        return {
            "effort": effort,
            "autocompact_tokens": window,
            "max_turns": spec.max_turns,
            "max_budget_usd": budget,
        }

    def build_command(self, spec: AgentLaunchSpec) -> LaunchCommand:
        if not MODEL_RE.match(spec.model):
            raise ValueError(f"invalid model name {spec.model!r}")
        unknown = set(spec.extra) - EXTRA_KEYS
        if unknown:
            raise ValueError(f"unknown claude_code options: {sorted(unknown)}")
        extra = spec.extra
        flags: list[str] = []
        if extra.get("bare", True):
            flags.append("--bare")
        flags += [
            "-p",
            "--output-format", "stream-json",
            "--verbose",
            "--model", spec.model,
            # The sandbox is the permission boundary (no network beyond the provider, own clone
            # only); inside it the agent must not block on prompts nobody can answer.
            "--permission-mode", "bypassPermissions",
        ]  # fmt: skip
        settings = self._settings(spec)
        for name, flag in SETTING_FLAGS.items():
            setting = settings[name]
            if setting is not None:
                flags += [flag, f"{setting:g}" if isinstance(setting, float) else str(setting)]
        for key, flag in (("session_id", "--session-id"), ("resume", "--resume")):
            value = extra.get(key)
            if value is not None:
                if not isinstance(value, str) or not UUID_RE.match(value):
                    raise ValueError(f"{key} must be a lowercase UUID, got {value!r}")
                flags += [flag, value]
        if extra.get("session_id") and extra.get("resume"):
            raise ValueError("session_id and resume are mutually exclusive")
        if extra.get("no_session_persistence"):
            flags.append("--no-session-persistence")
        # Headless mode reads the prompt from stdin; the sandbox's stdin is not attached, so the
        # prompt file is redirected in. $0 is a label, "$@" are the flags (no quoting issues).
        argv = ["bash", "-c", f'exec claude "$@" < "${PROMPT_ENV}"', "claude", *flags]
        return LaunchCommand(
            argv=argv,
            env={**QUIET_ENV, PROMPT_ENV: str(spec.prompt_file)},
            credential_env=(CREDENTIAL_ENV,),
            allowed_hosts=ALLOWED_HOSTS,
            settings=settings,
        )

    # -- parsing ----------------------------------------------------------------------------

    def parse_line(self, line: str) -> list[ParsedEvent]:
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            obj = None
        if not isinstance(obj, dict) or not isinstance(obj.get("type"), str):
            return [ParsedEvent(kind="error", payload={"unparsed": line[:2000]}, source="derived")]
        kind = obj["type"]
        if kind == "system":
            return self._system(obj)
        if kind == "assistant":
            return self._assistant(obj)
        if kind == "user":
            return self._user(obj)
        if kind == "result":
            return self._result(obj)
        if kind == "control_response":
            response = _dict(obj.get("response"))
            return [
                ParsedEvent(
                    kind="message",
                    payload={
                        "event": "control_response",
                        "subtype": response.get("subtype"),
                        "request_id": response.get("request_id"),
                    },
                )
            ]
        return [
            ParsedEvent(
                kind="message", payload={"event": "unrecognized", "type": kind}, source="derived"
            )
        ]

    @staticmethod
    def _system(obj: Mapping[str, Any]) -> list[ParsedEvent]:
        subtype = obj.get("subtype")
        if subtype in IGNORED_SYSTEM:
            return []
        if subtype == "init":
            payload = {
                "event": "init",
                "session_id": obj.get("session_id"),
                "model": obj.get("model"),
                "cwd": obj.get("cwd"),
                "tools": obj.get("tools"),
                "permission_mode": obj.get("permissionMode"),
                "claude_code_version": obj.get("claude_code_version"),
                "api_key_source": obj.get("apiKeySource"),
            }
            return [ParsedEvent(kind="message", payload=payload)]
        payload = {"event": "system", "subtype": subtype}
        unavailable: tuple[str, ...] = ()
        if subtype == "compact_boundary":
            metadata = _dict(obj.get("compact_metadata"))
            payload.update({k: metadata[k] for k in COMPACT_FIELDS if k in metadata})
            unavailable = tuple(k for k in COMPACT_FIELDS if k not in metadata)
        elif subtype == "status":
            payload.update({k: _clip(obj[k]) for k in STATUS_FIELDS if k in obj})
        return [ParsedEvent(kind="message", payload=payload, unavailable=unavailable)]

    @staticmethod
    def _assistant(obj: Mapping[str, Any]) -> list[ParsedEvent]:
        message = _dict(obj.get("message"))
        base = {"role": "assistant", "message_id": message.get("id"), "model": message.get("model")}
        if obj.get("parent_tool_use_id"):
            base["parent_tool_use_id"] = obj["parent_tool_use_id"]
        out: list[ParsedEvent] = []
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text":
                out.append(
                    ParsedEvent(kind="message", payload={**base, "text": _clip(block.get("text"))})
                )
            elif btype == "tool_use":
                out.append(
                    ParsedEvent(
                        kind="tool_call",
                        payload={
                            **base,
                            "id": block.get("id"),
                            "name": block.get("name"),
                            "input": block.get("input"),
                        },
                        is_tool_call=True,
                    )
                )
            elif btype in ("thinking", "redacted_thinking"):
                out.append(
                    ParsedEvent(
                        kind="message", payload={**base, "block": btype}, unavailable=("thinking",)
                    )
                )
            else:
                out.append(ParsedEvent(kind="message", payload={**base, "block": btype}))
        if obj.get("error"):
            out.append(
                ParsedEvent(
                    kind="error",
                    payload={
                        "error": obj.get("error"),
                        "api_error": bool(obj.get("is_api_error_message")),
                        "message_id": message.get("id"),
                    },
                )
            )
        return out

    @staticmethod
    def _user(obj: Mapping[str, Any]) -> list[ParsedEvent]:
        message = _dict(obj.get("message"))
        content = message.get("content")
        extra: dict[str, Any] = {}
        if obj.get("parent_tool_use_id"):
            extra["parent_tool_use_id"] = obj["parent_tool_use_id"]
        if obj.get("isSynthetic"):
            extra["synthetic"] = True
        if isinstance(content, str):
            payload = {**extra, "role": "user", "text": _clip(content)}
            return [ParsedEvent(kind="message", payload=payload)]
        out: list[ParsedEvent] = []
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_result":
                out.append(
                    ParsedEvent(
                        kind="tool_result",
                        payload={
                            **extra,
                            "id": block.get("tool_use_id"),
                            "is_error": bool(block.get("is_error")),
                            "content": _tool_result_text(block.get("content")),
                        },
                    )
                )
            elif block.get("type") == "text":
                out.append(
                    ParsedEvent(
                        kind="message",
                        payload={**extra, "role": "user", "text": _clip(block.get("text"))},
                    )
                )
            else:
                block_payload = {**extra, "role": "user", "block": block.get("type")}
                out.append(ParsedEvent(kind="message", payload=block_payload))
        return out

    @staticmethod
    def _result(obj: Mapping[str, Any]) -> list[ParsedEvent]:
        usage = _dict(obj.get("usage"))
        main_loop = {
            key: value
            for key in TOKEN_KEYS
            if (value := _non_negative_int(usage.get(key))) is not None
        }
        source, by_model = ClaudeCodeAdapter._model_usage(obj)
        payload: dict[str, Any] = {"usage_source": source}
        unavailable: list[str] = []
        tokens: int | None = None
        for key in TOKEN_KEYS:
            value = ClaudeCodeAdapter._total(by_model, key)
            # A total below the main loop's own count cannot cover every call.
            if value is None or value < main_loop.get(key, 0):
                unavailable.append(key)
                continue
            payload[key] = value
            tokens = (tokens or 0) + value
        payload["main_loop_usage"] = main_loop
        if by_model is not None:
            payload["model_usage"] = by_model
        cost = ClaudeCodeAdapter._cost_delta(obj)
        if cost is None:
            unavailable.append("cost_usd")
        else:
            payload["cost_usd"] = cost
        cumulative = _non_negative_float(obj.get("total_cost_usd"))
        if cumulative is not None:
            payload["total_cost_usd_cumulative"] = cumulative
        for key in (
            "subtype",
            "is_error",
            "num_turns",
            "terminal_reason",
            "stop_reason",
            "result_index",
            "duration_ms",
            "duration_api_ms",
            "session_id",
        ):
            if key in obj:
                payload[key] = obj[key]
        payload[PROVIDER_STOP] = ClaudeCodeAdapter._provider_stop(obj)
        events = [
            ParsedEvent(
                kind="usage",
                payload=payload,
                unavailable=tuple(unavailable),
                usage_tokens=tokens,
                cost_usd=cost,
            )
        ]
        if obj.get("is_error"):
            errors = obj.get("errors")
            detail: dict[str, Any] = {
                "error": obj.get("subtype"),
                "terminal_reason": obj.get("terminal_reason"),
            }
            if isinstance(errors, list):
                detail["errors"] = [_clip(str(e)) for e in errors]
            elif isinstance(obj.get("result"), str):
                detail["result"] = _clip(obj["result"])
            events.append(ParsedEvent(kind="error", payload=detail))
        return events

    @staticmethod
    def _provider_stop(obj: Mapping[str, Any]) -> dict[str, str] | None:
        """Why the CLI ended early, from ``subtype`` and ``terminal_reason``. Both are needed: a
        run stopped by ``rapid_refill_breaker`` or ``api_error`` has the subtype ``success``."""
        subtype, terminal = obj.get("subtype"), obj.get("terminal_reason")
        if subtype == "error_max_budget_usd" or terminal == "budget_exhausted":
            return {"detail": "max_budget_usd", "reason": "budget_exhausted"}
        if subtype == "error_max_turns" or terminal == "max_turns":
            return {"detail": "max_turns", "reason": "budget_exhausted"}
        if not obj.get("is_error"):
            return None
        raw = terminal if isinstance(terminal, str) and terminal else subtype
        detail = re.sub(r"[^a-z0-9_]+", "_", str(raw).lower())[:64]
        # A failing API is infrastructure, not the agent (docs/EVALUATION.md: provider outage),
        # unless it refused a request the agent made too large or malformed.
        outage = terminal == "api_error" and obj.get("api_error_status") not in (400, 413)
        reason = "environment_failure" if outage else "error"
        return {"detail": detail, "reason": reason}

    @staticmethod
    def _model_usage(
        obj: Mapping[str, Any],
    ) -> tuple[str | None, dict[str, dict[str, int | float]] | None]:
        """Usage of this result alone by model, and the field it came from (None if there is none).

        ``modelUsage`` is cumulative, so it stands in only for the first result. For a *resumed*
        session it also counts the earlier processes; nothing in the result shows that, so
        ``usage_source`` is what tells the two apart."""
        source = "model_usage_since_last_result"
        if source not in obj and obj.get("result_index", 0) == 0:
            source = "modelUsage"
        raw = obj.get(source)
        if not isinstance(raw, dict):
            return None, None
        by_model: dict[str, dict[str, int | float]] = {}
        for model, reported in raw.items():
            counts: dict[str, int | float] = {}
            for key, name in MODEL_USAGE_KEYS.items():
                value = _non_negative_int(_dict(reported).get(name))
                if value is not None:
                    counts[key] = value
            cost = _non_negative_float(_dict(reported).get("costUSD"))
            if cost is not None:
                counts["cost_usd"] = cost
            by_model[model] = counts
        return source, by_model

    @staticmethod
    def _total(by_model: Mapping[str, Mapping[str, int | float]] | None, key: str) -> int | None:
        """Sum over models, or None unless every model reports ``key``. No models means no calls."""
        if by_model is None or any(key not in counts for counts in by_model.values()):
            return None
        return sum(int(counts[key]) for counts in by_model.values())

    @staticmethod
    def _cost_delta(obj: Mapping[str, Any]) -> float | None:
        """Cost of this result alone. ``total_cost_usd`` is cumulative per process (observed with
        two results in one stream-json session), so it is a delta only for the first result."""
        since = obj.get("model_usage_since_last_result")
        if isinstance(since, dict) and since:
            costs: Sequence[float | None] = [
                _non_negative_float(m.get("costUSD")) if isinstance(m, dict) else None
                for m in since.values()
            ]
            if all(c is not None for c in costs):
                return float(sum(c for c in costs if c is not None))
            return None
        if obj.get("result_index", 0) == 0:
            return _non_negative_float(obj.get("total_cost_usd"))
        return None
