"""Keep code intelligence away from hidden evaluation assets.

An environment directory holds ``manifest.yaml`` next to ``hidden/``, ``reference/`` and
``mutants/``. The coordination engine must never load those (CLAUDE.md). Every tree it analyzes,
and every file inside one, goes through these checks. Symlinks are resolved first, so a link
cannot point the engine into a forbidden directory.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

FORBIDDEN: Final = frozenset({"hidden", "reference", "mutants"})


class HiddenAssetError(PermissionError):
    """A path is, contains, or lies inside an environment's hidden evaluation assets."""


def _is_env_dir(path: Path) -> bool:
    return (path / "manifest.yaml").is_file()


def _forbidden_ancestor(path: Path) -> Path | None:
    for p in (path, *path.parents):
        if p.name in FORBIDDEN and _is_env_dir(p.parent):
            return p
    return None


def check_file(path: Path) -> Path:
    """The resolved path, or :class:`HiddenAssetError` if it lies in a forbidden directory."""
    resolved = path.resolve()
    hit = _forbidden_ancestor(resolved)
    if hit is not None:
        raise HiddenAssetError(f"{path} is inside hidden evaluation assets ({hit})")
    return resolved


def check_tree(root: Path) -> Path:
    """The resolved root, if analyzing it cannot reach hidden assets.

    Refused: a root inside a forbidden directory, an environment directory itself (it contains
    them), and a root holding environment directories (such as the repository root).
    """
    resolved = check_file(root)
    if _is_env_dir(resolved):
        raise HiddenAssetError(f"{root} is an environment directory; analyze its repo/ instead")
    envs = resolved / "environments"
    if envs.is_dir() and any(_is_env_dir(p) for p in envs.iterdir()):
        raise HiddenAssetError(f"{root} contains environments/; analyze one repo or worktree")
    return resolved
