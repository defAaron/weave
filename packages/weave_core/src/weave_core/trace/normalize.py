"""Merge an adapter's parsed events with its capability matrix into honest trace payloads.

Rules (docs/ARCHITECTURE.md principle 9: record what is exposed, mark the rest unavailable):

* A telemetry field governed by a capability that is not ``verified`` is never recorded: it is
  removed from the payload (the raw value stays in ``stdout.log``) and listed in ``unavailable``.
* On ``usage`` events with verified usage reporting, ``input_tokens``/``output_tokens`` missing
  from the payload are listed unavailable. If the payload has no token field at all but the adapter
  reported ``usage_tokens``, that count is recorded as ``total_tokens``.
* On ``usage`` events with verified cost reporting, the adapter's ``cost_usd`` is recorded if the
  payload lacks it; if neither has it, ``cost_usd`` is listed unavailable.
* :func:`capability_notice` describes, once per recording session, every telemetry capability that
  is not verified (for example tool-call visibility, which marks ``tool_calls`` unavailable).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from weave_core.adapters.base import ParsedEvent
from weave_core.capabilities import Capability, CapabilityMatrix

TOKEN_FIELDS: Final = ("input_tokens", "output_tokens")
USAGE_FIELDS: Final = (*TOKEN_FIELDS, "total_tokens")

CAPABILITY_FIELDS: Final[Mapping[Capability, tuple[str, ...]]] = {
    Capability.TOOL_CALL_VISIBILITY: ("tool_calls",),
    Capability.USAGE_REPORTING: TOKEN_FIELDS,
    Capability.COST_REPORTING: ("cost_usd",),
}
"""Telemetry fields that are unavailable whenever the capability is not verified."""


def capability_notice(caps: CapabilityMatrix) -> tuple[dict[str, Any], list[str]] | None:
    """Payload and unavailable fields for the harness notice, or None if all are verified."""
    missing = {cap: caps.status(cap) for cap in CAPABILITY_FIELDS if not caps.supports(cap)}
    if not missing:
        return None
    payload: dict[str, Any] = {
        "notice": "telemetry_unavailable",
        "provider": caps.provider,
        "provider_version": caps.provider_version,
        "capabilities": {cap.value: status.value for cap, status in missing.items()},
    }
    unavailable = [name for cap in missing for name in CAPABILITY_FIELDS[cap]]
    return payload, unavailable


def normalize_event(event: ParsedEvent, caps: CapabilityMatrix) -> tuple[dict[str, Any], list[str]]:
    """Return the payload and ``unavailable`` list to record for one parsed event."""
    payload = dict(event.payload)
    unavailable = list(event.unavailable)
    if event.kind == "usage":
        if caps.supports(Capability.USAGE_REPORTING):
            if event.usage_tokens is not None and not any(f in payload for f in USAGE_FIELDS):
                payload["total_tokens"] = event.usage_tokens
            unavailable.extend(f for f in TOKEN_FIELDS if f not in payload)
        else:
            for name in USAGE_FIELDS:
                payload.pop(name, None)
            unavailable.extend(TOKEN_FIELDS)
        if caps.supports(Capability.COST_REPORTING):
            if event.cost_usd is not None and "cost_usd" not in payload:
                payload["cost_usd"] = event.cost_usd
            if "cost_usd" not in payload:
                unavailable.append("cost_usd")
        else:
            payload.pop("cost_usd", None)
            unavailable.append("cost_usd")
    return payload, list(dict.fromkeys(unavailable))
