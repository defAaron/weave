"""Combine the agents' final revisions into one integration revision.

Implements docs/ARCHITECTURE.md, "Experiment run" step 6: a fixed, recorded procedure
(:data:`PROCEDURE`) whose failure is itself an outcome of the run. It works only on commits in the
run's bare repository. Nothing is checked out, no merge is run, and file contents are never merged:
every path in the result has exactly the content the base commit or one agent gave it.

Semantics of :func:`combine`:

- A *change* is a path whose mode or blob differs between the base commit and the agent's commit:
  added, modified, deleted, mode changed, or type changed (file to symlink). A rename is a deletion
  plus an addition. Only the two end states count; an edit the agent reverted is not a change.
- ``out_of_bounds``: an agent changed a path none of its own globs cover. One problem per agent and
  path, even if the path's owner made the same change.
- ``overlap``: several agents own and changed the same path with **different** results. Identical
  results (same mode and blob, or all deleted) are not a problem: there is nothing to choose
  between, so the order cannot matter.
- ``path_collision``: one agent's file sits where another agent's file needs a directory (``a`` and
  ``a/b``). No tree can hold both, although neither path is changed twice.
- All problems are reported. Any problem fails the combination: no revision is produced.
- If every problem is ``out_of_bounds``, a second commit without those edits is stored for diagnosis
  (``diagnostic_revision``, :data:`DIAGNOSTIC_REF`). The combination has still failed. With any
  overlap or collision there is none: somebody would have to choose between the agents.
- Because differing changes always fail, a combined tree does not depend on the order. The order is
  still fixed and recorded, in the result and in the commit message.

The commit uses a fixed identity and date, so equal inputs give an equal hash. It is kept alive by
:data:`INTEGRATION_REF`, which always reflects the latest :func:`combine` call: a failed combination
deletes it. The same holds for the diagnostic commit and its ref. Call ``combine`` before the run is
finalized, since finalizing makes the repository read-only; :func:`export_revision` only reads it.

Errors: agent behavior becomes a recorded problem. Inputs the harness itself got wrong (unknown
commit, unrelated base, duplicate agent id, existing ``dest``) raise ``ValueError`` or
``FileExistsError``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

from weave_core.globs import glob_to_regex
from weave_core.layout import AGENT_ID_RE, check_id
from weave_core.runstore import write_json_atomic
from weave_core.worktrees.git import (
    _MODE_EXEC,
    _MODE_FILE,
    _MODE_LINK,
    HARNESS_AUTHOR,
    GitError,
    _commit_tree,
    _git,
    _git_text,
    _tree_from_blobs,
)

PROCEDURE: Final[str] = (
    "owned-paths-v1: apply each agent's changes inside its owned paths to the base commit, in the "
    "recorded agent order; fail on any change outside owned paths, on differing changes to the "
    "same path, and on file/directory collisions; never merge file contents"
)
"""Written to ``run.json`` as ``integration.procedure``. Bump the version if semantics change."""

INTEGRATION_REF: Final = "refs/integration/combined"
DIAGNOSTIC_REF: Final = "refs/integration/diagnostic"
RECORD_NAME: Final = "combination.json"

_COMMIT_RE: Final = re.compile(r"[0-9a-f]{40}")
_MODES: Final = frozenset({_MODE_FILE, _MODE_EXEC, _MODE_LINK})

_Blob = tuple[str, str]
"""(mode, blob sha)."""


class ExportError(RuntimeError):
    """A revision cannot be written faithfully to this filesystem."""


@dataclass(frozen=True)
class AgentRevision:
    agent_id: str
    owns: tuple[str, ...]
    """Repo-relative globs, in environment manifest syntax."""
    commit: str
    """Final snapshot commit in the run repository (40 hex digits)."""


@dataclass(frozen=True)
class CombinationProblem:
    kind: Literal["out_of_bounds", "overlap", "path_collision"]
    path: str
    agent_ids: tuple[str, ...]
    """Agents involved, in the order applied."""
    detail: str


@dataclass(frozen=True)
class CombinationResult:
    status: Literal["combined", "combination_failed"]
    revision: str | None
    """Commit in the run repository; ``None`` when the combination failed."""
    base_commit: str
    order: tuple[str, ...]
    applied: Mapping[str, tuple[str, ...]]
    """Changed owned paths per agent, sorted. Also filled in when the combination failed, although
    no revision was written then."""
    problems: tuple[CombinationProblem, ...]
    """Sorted by path."""
    diagnostic_revision: str | None = None
    """Commit with only the out-of-bounds edits dropped. Set only if they were the only problem.
    Never a substitute for ``revision``."""


# --- reading the run repository --------------------------------------------------------------


def _check_commit(run_repo: Path, commit: str, what: str) -> None:
    if not _COMMIT_RE.fullmatch(commit):
        raise ValueError(f"{what} {commit!r} is not a full commit hash")
    try:
        kind = _git_text(["cat-file", "-t", commit], git_dir=run_repo)
    except GitError as exc:
        raise ValueError(f"{what} {commit} not found in {run_repo}: {exc}") from exc
    if kind != "commit":
        raise ValueError(f"{what} {commit} is a {kind}, not a commit")


def _read_tree(run_repo: Path, commit: str) -> dict[str, _Blob]:
    tree: dict[str, _Blob] = {}
    for record in _git(["ls-tree", "-r", "-z", commit], git_dir=run_repo).split(b"\0"):
        if not record:
            continue
        meta, _, raw_path = record.partition(b"\t")
        mode, _, sha = meta.decode("ascii").split(" ")
        path = os.fsdecode(raw_path)
        if mode not in _MODES:  # e.g. a submodule; harness snapshots never contain one
            raise ValueError(f"commit {commit} has unsupported mode {mode} at {path!r}")
        tree[path] = (mode, sha)
    return tree


def _owns(globs: Sequence[str]) -> list[re.Pattern[str]]:
    # glob_to_regex on its own lets neither "**" match a newline nor "$" reject a trailing one, and
    # agents choose file names. DOTALL here plus fullmatch at the call site closes both.
    return [re.compile(glob_to_regex(g).pattern, re.DOTALL) for g in globs]


def _describe(before: _Blob | None, after: _Blob | None) -> str:
    if before is None:
        return "added"
    if after is None:
        return "deleted"
    if before[0] != after[0]:
        what = "mode changed" if _MODE_LINK not in (before[0], after[0]) else "type changed"
        return f"{what} {before[0]} -> {after[0]}"
    return "modified"


# --- combining -------------------------------------------------------------------------------


def combine(
    run_repo: Path, base_commit: str, revisions: Sequence[AgentRevision]
) -> CombinationResult:
    """Apply each agent's owned changes to ``base_commit``, in the order of ``revisions``."""
    order = tuple(r.agent_id for r in revisions)
    if not order:
        raise ValueError("combine needs at least one agent revision")
    for agent_id in order:
        check_id(agent_id, AGENT_ID_RE, "agent id")
    if len(set(order)) != len(order):
        raise ValueError(f"duplicate agent ids: {list(order)}")
    _check_commit(run_repo, base_commit, "base commit")
    for rev in revisions:
        _check_commit(run_repo, rev.commit, f"revision of agent {rev.agent_id}")
        try:
            _git(["merge-base", "--is-ancestor", base_commit, rev.commit], git_dir=run_repo)
        except GitError as exc:
            raise ValueError(
                f"base commit {base_commit} is not an ancestor of {rev.commit} "
                f"(agent {rev.agent_id})"
            ) from exc

    base = _read_tree(run_repo, base_commit)
    problems: list[CombinationProblem] = []
    applied: dict[str, tuple[str, ...]] = {}
    # Per changed owned path: what each agent turned it into (None: deleted), in agent order.
    changes: dict[str, dict[str, _Blob | None]] = {}
    for rev in revisions:
        tree = _read_tree(run_repo, rev.commit)
        patterns = _owns(rev.owns)
        owned: list[str] = []
        for path in sorted(base.keys() | tree.keys()):
            before, after = base.get(path), tree.get(path)
            if before == after:
                continue
            if any(p.fullmatch(path) for p in patterns):
                owned.append(path)
                changes.setdefault(path, {})[rev.agent_id] = after
            else:
                detail = f"{_describe(before, after)} outside the agent's owned paths"
                problems.append(CombinationProblem("out_of_bounds", path, (rev.agent_id,), detail))
        applied[rev.agent_id] = tuple(owned)

    combined = dict(base)
    for path, results in changes.items():
        if len(set(results.values())) > 1:
            detail = "differing changes: " + ", ".join(
                f"{agent} {_describe(base.get(path), after)}" for agent, after in results.items()
            )
            problems.append(CombinationProblem("overlap", path, tuple(results), detail))
        for after in results.values():
            if after is None:
                combined.pop(path, None)
            else:
                combined[path] = after

    problems += _collisions(changes, order)
    problems.sort(key=lambda p: (p.path, p.kind, [order.index(a) for a in p.agent_ids]))

    for ref in (INTEGRATION_REF, DIAGNOSTIC_REF):
        _git(["update-ref", "--no-deref", "-d", ref], git_dir=run_repo)
    if problems:
        diagnostic = None
        if all(p.kind == "out_of_bounds" for p in problems):
            title = "weave diagnostic revision (out-of-bounds edits dropped, not a result)"
            try:
                diagnostic = _commit(run_repo, base_commit, combined, title, revisions)
            except GitError:
                # Without the dropped edits the rest can be impossible, such as "a/b" where "a" was
                # to be deleted. The run's outcome does not depend on it.
                pass
            else:
                _git(["update-ref", "--no-deref", DIAGNOSTIC_REF, diagnostic], git_dir=run_repo)
        return CombinationResult(
            "combination_failed", None, base_commit, order, applied, tuple(problems), diagnostic
        )

    commit = _commit(run_repo, base_commit, combined, "weave integration revision", revisions)
    _git(["update-ref", "--no-deref", INTEGRATION_REF, commit], git_dir=run_repo)
    return CombinationResult("combined", commit, base_commit, order, applied, ())


def _commit(
    run_repo: Path,
    base_commit: str,
    tree: Mapping[str, _Blob],
    title: str,
    revisions: Sequence[AgentRevision],
) -> str:
    blobs = [(mode, sha, path) for path, (mode, sha) in sorted(tree.items())]
    message = f"{title}\n\n" + "".join(
        f"Agent-Revision: {r.agent_id} {r.commit}\n" for r in revisions
    )
    commit = _commit_tree(
        run_repo,
        _tree_from_blobs(run_repo, blobs),
        message,
        HARNESS_AUTHOR,
        parents=[base_commit],
    )
    # git resolves some index conflicts by silently dropping entries; never record such a tree.
    if _read_tree(run_repo, commit) != tree:
        raise GitError(f"commit {commit} does not hold the combined tree")
    return commit


def _collisions(
    changes: Mapping[str, Mapping[str, _Blob | None]], order: Sequence[str]
) -> list[CombinationProblem]:
    """File/directory collisions between agents.

    Only paths that agents wrote matter. An agent that puts a file where the base has a directory
    also deleted what was below it, and each of those deletions is an owned change or already an
    ``out_of_bounds`` problem.
    """
    writers = {
        path: {agent for agent, after in results.items() if after is not None}
        for path, results in changes.items()
    }
    found: list[CombinationProblem] = []
    for path, below in writers.items():
        if not below:
            continue
        parts = path.split("/")
        for i in range(1, len(parts)):
            parent = "/".join(parts[:i])
            if above := writers.get(parent):
                agents = tuple(a for a in order if a in above | below)
                detail = (
                    f"written as a file by {', '.join(a for a in order if a in above)}, but "
                    f"{', '.join(a for a in order if a in below)} wrote {path!r} below it"
                )
                found.append(CombinationProblem("path_collision", parent, agents, detail))
    return found


# --- exporting -------------------------------------------------------------------------------


def export_revision(run_repo: Path, commit: str, dest: Path) -> None:
    """Write the tree of ``commit`` to the new directory ``dest``.

    Bytes are written as stored: no ``.gitattributes`` filter, end-of-line conversion, or
    ``export-ignore`` applies. Symlinks are created as links, whatever they point at, and never
    followed here; consumers must not follow them blindly either. Directories are created first,
    then files, then links, so no write can pass through a link from the tree, even on a
    case-insensitive filesystem where ``a -> /etc`` and ``A/x`` would meet.

    Raises :class:`ExportError`, leaving no ``dest``, if this filesystem cannot hold the tree: names
    that differ only by case on a case-insensitive one, or non-UTF-8 names on macOS.
    """
    _check_commit(run_repo, commit, "commit")
    tree = _read_tree(run_repo, commit)
    for path in tree:
        if any(part in ("", ".", "..") or part.lower() == ".git" for part in path.split("/")):
            raise ExportError(f"unsafe path in {commit}: {path!r}")

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.mkdir()  # FileExistsError for anything already there, including a dangling symlink
    current = ""
    try:
        # Parents sort before children. No exist_ok: a clash means two names this filesystem merges.
        for current in sorted({p[:i] for p in tree for i, char in enumerate(p) if char == "/"}):
            (dest / current).mkdir()
        links = [path for path, (mode, _) in tree.items() if mode == _MODE_LINK]
        for current, (mode, sha) in tree.items():
            if mode != _MODE_LINK:
                _write_file(dest / current, _read_blob(run_repo, sha), mode == _MODE_EXEC)
        for current in links:
            target = _read_blob(run_repo, tree[current][1])
            os.symlink(target, os.fsencode(dest / current))
    except (OSError, ValueError) as exc:
        shutil.rmtree(dest, ignore_errors=True)
        raise ExportError(f"cannot write {current!r} from {commit}: {exc}") from exc
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        raise


def _read_blob(run_repo: Path, sha: str) -> bytes:
    return _git(["cat-file", "blob", sha], git_dir=run_repo)


def _write_file(path: Path, content: bytes, executable: bool) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(content)
        os.fchmod(fh.fileno(), 0o755 if executable else 0o644)  # independent of the umask


# --- record ----------------------------------------------------------------------------------


def _json_path(path: str) -> str:
    """Lossless JSON form of a path: ``\\`` is doubled and a non-UTF-8 byte becomes ``\\xNN``."""
    return os.fsencode(path.replace("\\", "\\\\")).decode("utf-8", "backslashreplace")


def write_record(integration_dir: Path, result: CombinationResult) -> Path:
    """Write ``combination.json`` (see :func:`_json_path` for how paths are encoded)."""
    data: dict[str, Any] = {
        "procedure": PROCEDURE,
        "status": result.status,
        "revision": result.revision,
        "diagnostic_revision": result.diagnostic_revision,
        "base_commit": result.base_commit,
        "order": list(result.order),
        "applied": {a: [_json_path(p) for p in paths] for a, paths in result.applied.items()},
        "problems": [
            {
                "kind": p.kind,
                "path": _json_path(p.path),
                "agent_ids": list(p.agent_ids),
                "detail": p.detail,
            }
            for p in result.problems
        ],
    }
    integration_dir.mkdir(parents=True, exist_ok=True)
    path = integration_dir / RECORD_NAME
    write_json_atomic(path, data)
    return path


def read_record(integration_dir: Path) -> dict[str, Any] | None:
    """The stored ``combination.json``, or ``None`` if the run has none."""
    try:
        data: dict[str, Any] = json.loads((integration_dir / RECORD_NAME).read_text("utf-8"))
    except FileNotFoundError:
        return None
    return data
