"""Which subtask owns a repository path, from the ``owns`` globs of an environment manifest.

Globs use the harness semantics (:func:`weave_core.globs.glob_to_regex`): ``*`` stays within a
path segment, ``**`` crosses segments. Paths are repository-relative POSIX. Two subtasks whose
globs can match the same path are refused at construction, so a path has at most one owner.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from weave_contracts.models import EnvironmentManifest
from weave_core.globs import glob_to_regex


class OwnershipError(ValueError):
    """The ownership globs are invalid: duplicate subtask ids, or globs of two subtasks overlap."""


@dataclass(frozen=True)
class _Owner:
    subtask: str
    globs: tuple[str, ...]
    patterns: tuple[re.Pattern[str], ...] = field(compare=False, repr=False)


class Ownership:
    """Maps repository paths to the subtask whose ``owns`` globs match them."""

    def __init__(self, owners: Iterable[tuple[str, Sequence[str]]]) -> None:
        entries: list[_Owner] = []
        seen: set[str] = set()
        for subtask, globs in owners:
            if subtask in seen:
                raise OwnershipError(f"subtask {subtask!r} is listed twice")
            seen.add(subtask)
            gs = tuple(globs)
            entries.append(_Owner(subtask, gs, tuple(glob_to_regex(g) for g in gs)))
        overlaps = [
            f"{a.subtask} {ga!r} / {b.subtask} {gb!r}"
            for i, a in enumerate(entries)
            for b in entries[i + 1 :]
            for ga in a.globs
            for gb in b.globs
            if globs_overlap(ga, gb)
        ]
        if overlaps:
            raise OwnershipError("ownership globs overlap: " + "; ".join(overlaps))
        self._owners = tuple(entries)

    @classmethod
    def from_manifest(cls, manifest: EnvironmentManifest) -> Ownership:
        return cls((s.id, s.owns) for s in manifest.tasks.subtasks)

    @classmethod
    def from_globs(cls, mapping: Mapping[str, Sequence[str]]) -> Ownership:
        return cls(mapping.items())

    @property
    def subtasks(self) -> tuple[str, ...]:
        """Subtask ids in manifest order."""
        return tuple(o.subtask for o in self._owners)

    def to_mapping(self) -> dict[str, list[str]]:
        return {o.subtask: list(o.globs) for o in self._owners}

    def owner_of(self, path: str) -> str | None:
        """The subtask owning ``path``, or ``None`` if no ``owns`` glob matches."""
        for o in self._owners:
            if any(p.match(path) for p in o.patterns):
                return o.subtask
        return None

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Ownership) and self._owners == other._owners

    def __hash__(self) -> int:
        return hash(self._owners)

    def __repr__(self) -> str:
        return f"Ownership({self.to_mapping()!r})"


# --- glob intersection -------------------------------------------------------------------------
# A glob is a small NFA over characters. Two globs overlap iff the product automaton accepts some
# string. The alphabet is infinite, but only three classes matter: each literal character that
# occurs in either glob, '/', and "any other character" (stood in for by OTHER).

_OTHER = "\x00"
_State = tuple[int, bool]  # token index; for '**/', whether some of '.*' has been consumed


def _tokens(glob: str) -> list[str]:
    out, i = [], 0
    while i < len(glob):
        for tok in ("**/", "**", "*", "?"):
            if glob.startswith(tok, i):
                out.append(tok)
                i += len(tok)
                break
        else:
            out.append("L" + glob[i])
            i += 1
    return out


def _closure(tokens: list[str], states: Iterable[_State]) -> frozenset[_State]:
    seen: set[_State] = set()
    todo = list(states)
    while todo:
        s = todo.pop()
        if s in seen:
            continue
        seen.add(s)
        k, inner = s
        if k < len(tokens) and not inner and tokens[k] in ("*", "**", "**/"):
            todo.append((k + 1, False))
    return frozenset(seen)


def _step(tokens: list[str], state: _State, c: str) -> list[_State]:
    k, _inner = state
    if k == len(tokens):
        return []
    tok = tokens[k]
    if tok == "**/":
        return [(k, True), (k + 1, False)] if c == "/" else [(k, True)]
    if tok == "**":
        return [(k, False)]
    if tok == "*":
        return [(k, False)] if c != "/" else []
    if tok == "?":
        return [(k + 1, False)] if c != "/" else []
    return [(k + 1, False)] if c == tok[1] else []


def globs_overlap(a: str, b: str) -> bool:
    """Whether some path matches both globs."""
    ta, tb = _tokens(a), _tokens(b)
    alphabet = {t[1] for t in (*ta, *tb) if t.startswith("L")} | {"/", _OTHER}
    start = (_closure(ta, [(0, False)]), _closure(tb, [(0, False)]))
    seen = {start}
    todo = [start]
    while todo:
        sa, sb = todo.pop()
        if (len(ta), False) in sa and (len(tb), False) in sb:
            return True
        for c in alphabet:
            na = _closure(ta, (n for s in sa for n in _step(ta, s, c)))
            nb = _closure(tb, (n for s in sb for n in _step(tb, s, c)))
            if na and nb and (na, nb) not in seen:
                seen.add((na, nb))
                todo.append((na, nb))
    return False
