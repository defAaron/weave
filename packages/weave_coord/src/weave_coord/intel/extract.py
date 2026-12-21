"""Run the TypeScript extractor (``@weave/extractor``) and return its ``symbol-index``.

The extractor is a Node CLI built from ``packages/weave_coord/extractor`` with
``pnpm --filter @weave/extractor build``. It reads only the tree it is given; this wrapper checks
that tree, every requested file and every file named in the output against the hidden-asset
guard, and validates the output against the contract before returning it.

``WEAVE_NODE`` overrides the Node executable and ``WEAVE_EXTRACTOR_CLI`` the built ``cli.js``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Iterator, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, Final

from weave_contracts.models import SymbolIndex
from weave_contracts.schemas import validate
from weave_coord.intel.paths import check_file, check_tree

EXTRACTOR_DIR: Final = Path(__file__).resolve().parents[3] / "extractor"
BUILD_HINT: Final = "build it with: pnpm install && pnpm --filter @weave/extractor build"


class ExtractorError(RuntimeError):
    """The extractor failed, timed out, or wrote something other than JSON."""


class ExtractorUnavailableError(ExtractorError):
    """Node or the built extractor CLI is missing."""


def node_executable() -> str:
    """The Node executable to run the extractor with."""
    override = os.environ.get("WEAVE_NODE")
    node = override or shutil.which("node")
    if not node or (override and not Path(override).is_file()):
        raise ExtractorUnavailableError(
            "Node.js is required to run the TypeScript extractor but was not found"
            + (f" at WEAVE_NODE={override}" if override else " on PATH")
        )
    return node


def cli_path() -> Path:
    """The built extractor CLI (``dist/cli.js``)."""
    override = os.environ.get("WEAVE_EXTRACTOR_CLI")
    cli = Path(override) if override else EXTRACTOR_DIR / "dist" / "cli.js"
    if not cli.is_file():
        raise ExtractorUnavailableError(f"the extractor CLI is not built ({cli}); {BUILD_HINT}")
    return cli


def _relative(path: str) -> str:
    p = PurePosixPath(path)
    if not path or p.is_absolute() or ".." in p.parts or "\\" in path:
        raise ValueError(f"not a repository-relative POSIX path: {path!r}")
    return path


def _output_paths(data: dict[str, Any]) -> Iterator[str]:
    for f in data["files"]:
        yield f["path"]
    for s in data["symbols"]:
        yield s["file"]
    for e in data["edges"]:
        yield e["file"]
        for end in (e["source"], e["target"]):
            if end.startswith("file:"):
                yield end.removeprefix("file:")
            elif not end.startswith("external:"):
                yield end.split("#", 1)[0]
    for u in data["unresolved"]:
        yield u["file"]
    yield from data["projects"]


def extract(
    root: Path,
    *,
    files: Sequence[str] | None = None,
    revision: str | None = None,
    timeout_s: float = 120,
) -> SymbolIndex:
    """Index the TypeScript tree at ``root``: every file, or only ``files`` (scope ``files``).

    Raises :class:`~weave_coord.intel.paths.HiddenAssetError` if the tree, a listed file or a
    file in the output lies in hidden evaluation assets, :class:`ExtractorUnavailableError` if
    Node or the built CLI is missing, :class:`ExtractorError` if the run fails, and
    :class:`~weave_contracts.schemas.ContractValidationError` if its output is not a valid
    symbol-index.
    """
    resolved = check_tree(root)
    wanted = None if files is None else [_relative(f) for f in files]
    for f in wanted or []:
        check_file(resolved / f)

    cmd = [node_executable(), str(cli_path()), "--root", str(resolved)]
    if wanted is not None:
        cmd += ["--files", *wanted]
    if revision is not None:
        cmd += ["--revision", revision]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ExtractorError(f"the extractor timed out after {timeout_s}s on {resolved}") from exc
    if proc.returncode != 0:
        raise ExtractorError(
            f"the extractor exited with status {proc.returncode}: {proc.stderr.strip()}"
        )
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ExtractorError(f"the extractor wrote invalid JSON: {exc}") from exc

    validate("symbol-index", data)
    for path in sorted(set(_output_paths(data))):
        check_file(resolved / _relative(path))
    return SymbolIndex.model_validate(data)
