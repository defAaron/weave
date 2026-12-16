"""Content hashing for directory trees (environments, graders, artifacts)."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Iterator
from pathlib import Path

# Excluded everywhere: VCS metadata, dependency installs, build output, caches, and OS noise.
IGNORED_NAMES = frozenset(
    {
        ".git",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        # The payments grader writes this into the environment directory while it grades.
        ".hypothesis",
        ".venv",
        "dist",
        ".dev",
        ".DS_Store",
    }
)


def iter_tree(root: Path, *, exclude: Iterable[str] = ()) -> Iterator[Path]:
    """Yield files under ``root`` in sorted order, skipping ignored names and ``exclude`` paths."""
    excluded = set(exclude)
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part in IGNORED_NAMES for part in rel.parts) or rel.as_posix() in excluded:
            continue
        if path.is_file() and not path.is_symlink():
            yield path


def update_with_tree(digest: hashlib._Hash, root: Path, *, exclude: Iterable[str] = ()) -> None:
    for path in iter_tree(root, exclude=exclude):
        rel = path.relative_to(root).as_posix().encode()
        digest.update(b"file\0" + rel + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())


def hash_tree(root: Path, *, exclude: Iterable[str] = ()) -> str:
    """Location-independent hash of relative paths and file bytes under ``root``."""
    digest = hashlib.sha256()
    update_with_tree(digest, root, exclude=exclude)
    return f"sha256:{digest.hexdigest()}"
