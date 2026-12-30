"""Repo-relative globs as written in environment manifests (``owns``, ``protected_paths``)."""

from __future__ import annotations

import re


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Translate a repo-relative glob (``*`` within a segment, ``**`` across segments).

    Agents choose file names, and a name may contain a line break. ``**`` matches one, and the end
    of the pattern is the end of the path: ``package.json`` does not match ``package.json\\n``.
    """
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("^" + "".join(out) + r"\Z", re.DOTALL)
