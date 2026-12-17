"""``WorktreeManager`` implemented with the ``git`` CLI.

Every invocation runs with a scrubbed environment (no global or system config, no pager, no
prompts) and explicit ``-c`` settings, so results never depend on the host's git configuration.

Materialization commits exactly the files present in ``repo_dir`` after ``SKIP_NAMES`` is applied
(at any depth). ``.gitignore`` files are committed as content but are **not** applied: the
environment author decides what ships by what is in ``repo/``. Empty directories are dropped (git
cannot represent them), symlinks are stored as links and never followed, sockets and FIFOs are
skipped, and file bytes are stored as-is (``--no-filters``: no ``.gitattributes`` filters or
end-of-line conversion). Only the executable bit of the file mode is recorded.

Agent copies are untrusted: the agent controls their ``.git/config`` and ``.gitattributes``. The
harness therefore never runs commands there that execute configurable programs: ``core.fsmonitor``
and ``core.hooksPath`` are overridden, blobs are hashed with ``--no-filters`` instead of ``git add``
(which would run clean filters), and patches come from plumbing ``diff-tree`` with explicit
prefixes, no external diff and no textconv.

Snapshots capture the working tree as-is: files tracked in the base commit or in the agent's index,
plus untracked files that are not ignored by the copy's ignore rules (``.gitignore``,
``.git/info/exclude``) and not named in ``SKIP_NAMES``. Nested git repositories created by the
agent and paths reached through a symlinked directory are skipped.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from weave_core.layout import AGENT_ID_RE, check_id
from weave_core.worktrees.base import FIXED_AUTHOR, FIXED_DATE, AgentCopy, BaseRepo, Snapshot

SKIP_NAMES = frozenset({".git", "node_modules", "dist", ".dev", "__pycache__", ".DS_Store"})
"""Names never materialized or snapshotted, at any depth."""

HARNESS_AUTHOR = "Weave Harness <harness@weave.invalid>"
"""Author and committer of snapshot commits."""

BASE_REF = "refs/weave/base"
SNAPSHOT_REF_PREFIX = "refs/weave/snapshots/"

_ZERO_OID = "0" * 40
_MODE_FILE = "100644"
_MODE_EXEC = "100755"
_MODE_LINK = "120000"

_CONFIG: tuple[tuple[str, str], ...] = (
    ("user.name", "Weave Harness"),
    ("user.email", "harness@weave.invalid"),
    ("commit.gpgsign", "false"),
    ("tag.gpgsign", "false"),
    ("core.autocrlf", "false"),
    ("core.symlinks", "true"),
    ("core.fileMode", "true"),
    ("core.fsmonitor", "false"),
    ("core.hooksPath", os.devnull),
    ("core.untrackedCache", "false"),
    ("core.pager", "cat"),
    ("init.defaultBranch", "main"),
    ("gc.auto", "0"),
    ("maintenance.auto", "false"),
    ("safe.directory", "*"),
)


class GitError(RuntimeError):
    """A git command failed."""


def _git_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": os.devnull,
        "LC_ALL": "C",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_PAGER": "cat",
        "GIT_OPTIONAL_LOCKS": "0",
    }
    if extra:
        env.update(extra)
    return env


def _git(
    args: Sequence[str],
    *,
    git_dir: Path | None = None,
    work_tree: Path | None = None,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    input: bytes | None = None,
) -> bytes:
    cmd = ["git"]
    for key, value in _CONFIG:
        cmd += ["-c", f"{key}={value}"]
    if git_dir is not None:
        cmd.append(f"--git-dir={git_dir}")
    if work_tree is not None:
        cmd.append(f"--work-tree={work_tree}")
    cmd += args
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        env=_git_env(env),
        input=input if input is not None else b"",
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git {' '.join(args)} failed ({proc.returncode}): {stderr}")
    return proc.stdout


def _git_text(args: Sequence[str], **kwargs: Any) -> str:
    return _git(args, **kwargs).decode().strip()


def _split_identity(identity: str) -> tuple[str, str]:
    name, _, rest = identity.partition(" <")
    if not rest.endswith(">"):
        raise ValueError(f"malformed identity {identity!r}")
    return name, rest[:-1]


def _raw_date(iso: str) -> str:
    """ISO 8601 timestamp to git's raw ``<epoch> <+hhmm>`` form (no host-dependent parsing)."""
    moment = datetime.fromisoformat(iso)
    offset = moment.utcoffset()
    if offset is None:
        raise ValueError(f"timestamp {iso!r} has no UTC offset")
    minutes = int(offset.total_seconds()) // 60
    sign = "-" if minutes < 0 else "+"
    hours, mins = divmod(abs(minutes), 60)
    return f"{int(moment.timestamp())} {sign}{hours:02d}{mins:02d}"


def _identity_env(identity: str, date: str) -> dict[str, str]:
    name, email = _split_identity(identity)
    raw = _raw_date(date)
    return {
        "GIT_AUTHOR_NAME": name,
        "GIT_AUTHOR_EMAIL": email,
        "GIT_AUTHOR_DATE": raw,
        "GIT_COMMITTER_NAME": name,
        "GIT_COMMITTER_EMAIL": email,
        "GIT_COMMITTER_DATE": raw,
    }


def _split_z(output: bytes) -> list[str]:
    return [os.fsdecode(item) for item in output.split(b"\0") if item]


# --- tree building ---------------------------------------------------------------------------

_Entry = tuple[str, str, Path]
"""(mode, relative posix path, absolute path)."""


def _classify(abs_path: Path) -> str | None:
    """Mode for a regular file or symlink (not followed); ``None`` for anything else."""
    try:
        st = os.lstat(abs_path)
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode):
        return _MODE_LINK
    if stat.S_ISREG(st.st_mode):
        return _MODE_EXEC if st.st_mode & stat.S_IXUSR else _MODE_FILE
    return None


def _hash_entries(git_dir: Path, entries: Sequence[_Entry]) -> list[tuple[str, str, str]]:
    """Write blobs for ``entries`` (bytes as-is) and return ``(mode, sha, path)`` triples."""
    batch = [e for e in entries if e[0] != _MODE_LINK and b"\n" not in os.fsencode(e[2])]
    single = [e for e in entries if e not in batch]
    shas: dict[str, str] = {}
    if batch:
        data = b"".join(os.fsencode(e[2]) + b"\n" for e in batch)
        out = _git(
            ["hash-object", "-w", "--no-filters", "--stdin-paths"], git_dir=git_dir, input=data
        )
        for entry, sha in zip(batch, out.decode().split(), strict=True):
            shas[entry[1]] = sha
    for mode, rel, abs_path in single:
        content = (
            os.fsencode(os.readlink(abs_path)) if mode == _MODE_LINK else abs_path.read_bytes()
        )
        shas[rel] = _git_text(
            ["hash-object", "-w", "--no-filters", "--stdin"], git_dir=git_dir, input=content
        )
    return [(mode, shas[rel], rel) for mode, rel, _ in entries]


def _write_tree(git_dir: Path, work_tree: Path, entries: Sequence[_Entry]) -> str:
    """Build a tree from files on disk; never touches the repo's own index."""
    return _tree_from_blobs(git_dir, _hash_entries(git_dir, entries), work_tree=work_tree)


def _tree_from_blobs(
    git_dir: Path, blobs: Sequence[tuple[str, str, str]], *, work_tree: Path | None = None
) -> str:
    """Build a tree from ``(mode, sha, path)`` triples in a throwaway index."""
    with tempfile.TemporaryDirectory(prefix="weave-index-") as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        if blobs:
            records = b"".join(
                f"{mode} {sha}\t".encode() + os.fsencode(rel) + b"\0" for mode, sha, rel in blobs
            )
            _git(
                ["update-index", "-z", "--index-info"],
                git_dir=git_dir,
                work_tree=work_tree,
                env=env,
                input=records,
            )
        return _git_text(["write-tree"], git_dir=git_dir, work_tree=work_tree, env=env)


def _commit_tree(
    git_dir: Path, tree: str, message: str, identity: str, parents: Iterable[str] = ()
) -> str:
    args = ["commit-tree", tree]
    for parent in parents:
        args += ["-p", parent]
    body = message if message.endswith("\n") else message + "\n"
    return _git_text(
        args, git_dir=git_dir, env=_identity_env(identity, FIXED_DATE), input=body.encode()
    )


def _walk(root: Path) -> list[_Entry]:
    """All regular files and symlinks under ``root``, honoring ``SKIP_NAMES``, never following
    symlinks."""
    found: list[_Entry] = []

    def visit(directory: Path, prefix: str) -> None:
        with os.scandir(directory) as it:
            items = sorted(it, key=lambda e: e.name)
        for item in items:
            if item.name in SKIP_NAMES:
                continue
            rel = f"{prefix}{item.name}"
            abs_path = Path(item.path)
            if item.is_dir(follow_symlinks=False):
                visit(abs_path, rel + "/")
                continue
            mode = _classify(abs_path)
            if mode is not None:
                found.append((mode, rel, abs_path))

    visit(root, "")
    return found


# --- manager ---------------------------------------------------------------------------------


def _agent_identity(agent_id: str) -> tuple[str, str]:
    return f"Agent {agent_id}", f"agent+{agent_id}@weave.invalid"


def _onerror(func: Callable[..., Any], path: str, _exc: Any) -> None:
    os.chmod(path, stat.S_IRWXU)
    func(path)


class GitWorktreeManager:
    """``WorktreeManager`` backed by the git CLI (see module docstring for the guarantees)."""

    def materialize(self, repo_dir: Path, dest: Path, *, message: str) -> BaseRepo:
        if not message.strip():
            raise ValueError("materialize needs a non-empty commit message")
        if not repo_dir.is_dir():
            raise ValueError(f"{repo_dir} is not a directory")
        if dest.exists() and any(dest.iterdir()):
            raise ValueError(f"{dest} exists and is not empty")
        dest.mkdir(parents=True, exist_ok=True)
        _git(["init", "--bare", "--quiet", "--template=", str(dest)])
        tree = _write_tree(dest, repo_dir, _walk(repo_dir))
        commit = _commit_tree(dest, tree, message, FIXED_AUTHOR)
        _git(["update-ref", "refs/heads/main", commit, _ZERO_OID], git_dir=dest)
        _git(["symbolic-ref", "HEAD", "refs/heads/main"], git_dir=dest)
        return BaseRepo(path=dest, commit=commit)

    def create_agent_copy(self, base: BaseRepo, agent_id: str, dest: Path) -> AgentCopy:
        check_id(agent_id, AGENT_ID_RE, "agent id")
        if dest.exists() and any(dest.iterdir()):
            raise ValueError(f"{dest} exists and is not empty")
        _git(
            [
                "clone",
                "--quiet",
                "--no-hardlinks",
                "--template=",
                "--branch",
                "main",
                str(base.path),
                str(dest),
            ]
        )
        git_dir = dest / ".git"
        _git(["remote", "remove", "origin"], git_dir=git_dir)
        # Reflogs record "clone: from <host path>"; drop them so no host path leaks into the copy.
        shutil.rmtree(git_dir / "logs", ignore_errors=True)
        name, email = _agent_identity(agent_id)
        for key, value in (
            ("user.name", name),
            ("user.email", email),
            ("commit.gpgsign", "false"),
            ("core.autocrlf", "false"),
        ):
            _git(["config", "--local", key, value], git_dir=git_dir)
        head = _git_text(["rev-parse", "--verify", "HEAD^{commit}"], git_dir=git_dir)
        if head != base.commit:
            raise GitError(f"clone HEAD {head} does not match base commit {base.commit}")
        _git(["update-ref", BASE_REF, base.commit], git_dir=git_dir)
        return AgentCopy(agent_id=agent_id, path=dest, base_commit=base.commit)

    def snapshot(self, copy: AgentCopy, seq: int) -> Snapshot:
        if seq < 0:
            raise ValueError(f"snapshot seq must be >= 0, got {seq}")
        git_dir = copy.path / ".git"
        entries = self._snapshot_entries(copy)
        tree = _write_tree(git_dir, copy.path, entries)
        commit = _commit_tree(
            git_dir,
            tree,
            f"weave snapshot {seq} of {copy.agent_id}",
            HARNESS_AUTHOR,
            parents=[copy.base_commit],
        )
        # Zero old value: an existing snapshot ref is never silently overwritten.
        _git(["update-ref", f"{SNAPSHOT_REF_PREFIX}{seq}", commit, _ZERO_OID], git_dir=git_dir)
        changed = _git(
            ["diff-tree", "-r", "-z", "--name-only", "--no-renames", copy.base_commit, commit],
            git_dir=git_dir,
        )
        paths = tuple(_split_z(changed))
        return Snapshot(seq=seq, commit=commit, files_changed=len(paths), paths=paths)

    def drop_snapshot_refs(self, copy: AgentCopy) -> list[str]:
        """Delete every ref under ``refs/weave/snapshots/`` in the agent copy; return their names.

        The agent can create or rewrite refs in its own copy, so the harness never trusts them:
        it drops them all before each snapshot (while the agent is paused or stopped), so the
        following :meth:`export` carries only the snapshot just taken. The run repository and the
        harness's ``snapshots.jsonl`` are the authoritative record.
        """
        git_dir = copy.path / ".git"
        # Ref names cannot contain control characters, so one name per line is unambiguous.
        out = _git_text(
            ["for-each-ref", "--format=%(refname)", SNAPSHOT_REF_PREFIX], git_dir=git_dir
        )
        refs = [line for line in out.splitlines() if line]
        for ref in refs:
            _git(["update-ref", "--no-deref", "-d", ref], git_dir=git_dir)
        return refs

    def _snapshot_entries(self, copy: AgentCopy) -> list[_Entry]:
        git_dir = copy.path / ".git"
        candidates = set(
            _split_z(
                _git(["ls-tree", "-r", "-z", "--name-only", copy.base_commit], git_dir=git_dir)
            )
        )
        others_args = ["ls-files", "-z", "--others", "--exclude-standard"]
        others_args += [f"--exclude={name}" for name in sorted(SKIP_NAMES)]
        try:
            # The agent's index is only read, never written (GIT_OPTIONAL_LOCKS=0).
            candidates |= set(
                _split_z(
                    _git(
                        ["ls-files", "-z", "--cached"],
                        git_dir=git_dir,
                        work_tree=copy.path,
                        cwd=copy.path,
                    )
                )
            )
            others = _git(others_args, git_dir=git_dir, work_tree=copy.path, cwd=copy.path)
        except GitError:
            # Unreadable index (e.g. corrupted by the agent): treat every file as untracked.
            with tempfile.TemporaryDirectory(prefix="weave-index-") as tmp:
                others = _git(
                    others_args,
                    git_dir=git_dir,
                    work_tree=copy.path,
                    cwd=copy.path,
                    env={"GIT_INDEX_FILE": str(Path(tmp) / "index")},
                )
        candidates |= set(_split_z(others))

        real_dirs: dict[str, bool] = {"": True}

        def parents_are_real_dirs(rel: str) -> bool:
            parts = rel.split("/")[:-1]
            for i in range(1, len(parts) + 1):
                prefix = "/".join(parts[:i])
                if prefix not in real_dirs:
                    try:
                        mode = os.lstat(copy.path / prefix).st_mode
                        real_dirs[prefix] = stat.S_ISDIR(mode)
                    except OSError:
                        real_dirs[prefix] = False
                if not real_dirs[prefix]:
                    return False
            return True

        entries: list[_Entry] = []
        for rel in sorted(candidates):
            if rel.endswith("/") or any(p.lower() == ".git" for p in rel.split("/")):
                continue  # nested repository or git metadata
            if not parents_are_real_dirs(rel):
                continue  # never read through a symlinked directory
            abs_path = copy.path / rel
            mode = _classify(abs_path)
            if mode is not None:
                entries.append((mode, rel, abs_path))
        return entries

    def export(self, copy: AgentCopy, run_repo: Path) -> None:
        if not (run_repo / "HEAD").exists():
            run_repo.mkdir(parents=True, exist_ok=True)
            _git(["init", "--bare", "--quiet", "--template=", str(run_repo)])
        elif _git_text(["rev-parse", "--is-bare-repository"], git_dir=run_repo) != "true":
            raise GitError(f"{run_repo} is not a bare repository")
        # Re-pin the base ref in case the agent moved or deleted it.
        _git(["update-ref", BASE_REF, copy.base_commit], git_dir=copy.path / ".git")
        prefix = f"refs/agents/{copy.agent_id}"
        # No '+': already exported snapshot refs are immutable; a rewritten one fails the fetch.
        _git(
            [
                "fetch",
                "--quiet",
                "--no-tags",
                "--no-write-fetch-head",
                "--no-auto-gc",
                str(copy.path),
                f"{BASE_REF}:{prefix}/base",
                f"{SNAPSHOT_REF_PREFIX}*:{prefix}/snapshots/*",
            ],
            git_dir=run_repo,
        )
        exported = _git_text(["rev-parse", "--verify", f"{prefix}/base"], git_dir=run_repo)
        if exported != copy.base_commit:
            raise GitError(f"exported base {exported} does not match {copy.base_commit}")

    def final_patch(self, copy: AgentCopy, snapshot: Snapshot) -> str:
        out = _git(
            [
                "diff-tree",
                "-p",
                "-r",
                "--binary",
                "--full-index",
                "--no-renames",
                "--no-ext-diff",
                "--no-textconv",
                "--no-color",
                "--src-prefix=a/",
                "--dst-prefix=b/",
                copy.base_commit,
                snapshot.commit,
            ],
            git_dir=copy.path / ".git",
        )
        return out.decode("utf-8", "surrogateescape")

    def remove(self, copy: AgentCopy) -> None:
        if not copy.path.exists():
            return
        if not (copy.path / ".git").exists():
            raise ValueError(f"{copy.path} does not look like an agent copy; refusing to delete")
        shutil.rmtree(copy.path, onerror=_onerror)


def append_snapshot_record(path: Path, snapshot: Snapshot, ts: datetime | None = None) -> None:
    """Append ``{"seq","ts","commit","files_changed"}`` to an ``AgentLayout.snapshots`` file."""
    moment = (ts or datetime.now(UTC)).astimezone(UTC)
    record = {
        "seq": snapshot.seq,
        "ts": moment.isoformat().replace("+00:00", "Z"),
        "commit": snapshot.commit,
        "files_changed": snapshot.files_changed,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, sort_keys=True) + "\n")
