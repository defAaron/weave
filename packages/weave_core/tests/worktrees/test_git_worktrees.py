from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from weave_core.worktrees.base import FIXED_AUTHOR, AgentCopy, BaseRepo, WorktreeManager
from weave_core.worktrees.git import GitError, GitWorktreeManager, append_snapshot_record

ENV = {
    "PATH": os.environ.get("PATH", os.defpath),
    "HOME": os.devnull,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def git(cwd: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=cwd,
        env=ENV,
        capture_output=True,
        text=True,
        check=False,
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"git {args} failed: {proc.stderr}")
    return proc.stdout


def make_env_repo(root: Path) -> Path:
    repo = root / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.ts").write_text("export const x = 1;\n")
    (repo / "README.md").write_text("# env\n")
    (repo / ".gitignore").write_text("*.log\nbuild/\n")
    script = repo / "run.sh"
    script.write_text("#!/bin/sh\necho ok\n")
    script.chmod(0o755)
    (repo / "data.bin").write_bytes(bytes(range(256)))
    return repo


@pytest.fixture
def manager() -> GitWorktreeManager:
    return GitWorktreeManager()


@pytest.fixture
def base(tmp_path: Path, manager: GitWorktreeManager) -> BaseRepo:
    return manager.materialize(make_env_repo(tmp_path), tmp_path / "base.git", message="env v1")


@pytest.fixture
def copy(tmp_path: Path, manager: GitWorktreeManager, base: BaseRepo) -> AgentCopy:
    return manager.create_agent_copy(base, "payment", tmp_path / "agents" / "payment")


def tree_paths(git_dir: Path, rev: str) -> dict[str, str]:
    out = git(git_dir, "ls-tree", "-r", rev)
    result = {}
    for line in out.splitlines():
        meta, path = line.split("\t", 1)
        result[path] = meta.split()[0]
    return result


def state(path: Path) -> dict[str, str]:
    return {
        "head": git(path, "rev-parse", "HEAD"),
        "branch": git(path, "symbolic-ref", "-q", "HEAD", check=False),
        "cached": git(path, "diff", "--cached"),
        "status": git(path, "status", "--porcelain=v1", "--untracked-files=all"),
        "stash": git(path, "stash", "list"),
        "branches": git(path, "for-each-ref", "refs/heads"),
        "index": (path / ".git" / "index").read_bytes().hex(),
    }


def test_conforms_to_protocol(manager: GitWorktreeManager) -> None:
    _: WorktreeManager = manager


# --- materialize -----------------------------------------------------------------------------


def test_materialize_is_reproducible_across_directories(
    tmp_path: Path, manager: GitWorktreeManager
) -> None:
    first = manager.materialize(make_env_repo(tmp_path / "a"), tmp_path / "a.git", message="m")
    os.utime(tmp_path / "a" / "repo" / "README.md", (1, 1))
    second = manager.materialize(make_env_repo(tmp_path / "b"), tmp_path / "b.git", message="m")
    assert first.commit == second.commit
    other = manager.materialize(make_env_repo(tmp_path / "c"), tmp_path / "c.git", message="m2")
    assert other.commit != first.commit

    show = git(tmp_path / "a.git", "show", "-s", "--format=%an <%ae>|%cn <%ce>|%aI|%cI|%s", "main")
    expected = f"{FIXED_AUTHOR}|{FIXED_AUTHOR}|2000-01-01T00:00:00Z|2000-01-01T00:00:00Z|m"
    assert show.strip() == expected
    assert git(tmp_path / "a.git", "rev-list", "--count", "main").strip() == "1"
    assert git(tmp_path / "a.git", "rev-parse", "--is-bare-repository").strip() == "true"
    assert git(tmp_path / "a.git", "symbolic-ref", "HEAD").strip() == "refs/heads/main"


def test_materialize_preserves_exec_bit(base: BaseRepo) -> None:
    modes = tree_paths(base.path, "main")
    assert modes["run.sh"] == "100755"
    assert modes["README.md"] == "100644"


def test_materialize_skip_list_and_no_gitignore(
    tmp_path: Path, manager: GitWorktreeManager
) -> None:
    repo = make_env_repo(tmp_path)
    for name in ("node_modules", "dist", ".dev", "__pycache__", ".git"):
        (repo / name).mkdir()
        (repo / name / "f").write_text("x")
    (repo / "src" / "node_modules").mkdir()
    (repo / "src" / "node_modules" / "dep.js").write_text("x")
    (repo / ".DS_Store").write_text("x")
    (repo / "debug.log").write_text("ignored by .gitignore but still committed\n")
    (repo / "empty").mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\n")
    (repo / "link").symlink_to(outside)
    (repo / "linkdir").symlink_to(tmp_path)

    result = manager.materialize(repo, tmp_path / "base.git", message="m")
    paths = tree_paths(result.path, "main")
    assert set(paths) == {
        ".gitignore",
        "README.md",
        "data.bin",
        "debug.log",
        "link",
        "linkdir",
        "run.sh",
        "src/app.ts",
    }
    assert paths["link"] == "120000"
    assert paths["linkdir"] == "120000"
    assert git(result.path, "cat-file", "-p", "main:link") == str(outside)


def test_materialize_stores_bytes_without_filters(
    tmp_path: Path, manager: GitWorktreeManager
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".gitattributes").write_text("* text eol=crlf\n")
    (repo / "crlf.txt").write_bytes(b"a\r\nb\r\n")
    (repo / "lf.txt").write_bytes(b"a\nb\n")
    result = manager.materialize(repo, tmp_path / "base.git", message="m")
    for name, content in (("crlf.txt", b"a\r\nb\r\n"), ("lf.txt", b"a\nb\n")):
        blob = subprocess.run(
            ["git", f"--git-dir={result.path}", "cat-file", "blob", f"main:{name}"],
            env=ENV,
            capture_output=True,
            check=True,
        ).stdout
        assert blob == content


def test_materialize_rejects_nonempty_dest(tmp_path: Path, manager: GitWorktreeManager) -> None:
    repo = make_env_repo(tmp_path)
    (tmp_path / "dest").mkdir()
    (tmp_path / "dest" / "x").write_text("x")
    with pytest.raises(ValueError):
        manager.materialize(repo, tmp_path / "dest", message="m")
    with pytest.raises(ValueError):
        manager.materialize(repo, tmp_path / "other", message="  ")


# --- agent copies ----------------------------------------------------------------------------


def test_agent_copy_is_independent(tmp_path: Path, base: BaseRepo, copy: AgentCopy) -> None:
    path = copy.path
    assert copy.base_commit == base.commit
    assert git(path, "rev-parse", "HEAD").strip() == base.commit
    assert git(path, "symbolic-ref", "HEAD").strip() == "refs/heads/main"
    assert git(path, "remote").strip() == ""
    assert not (path / ".git" / "objects" / "info" / "alternates").exists()
    assert git(path, "config", "user.name").strip() == "Agent payment"
    assert git(path, "config", "user.email").strip() == "agent+payment@weave.invalid"
    assert git(path, "status", "--porcelain").strip() == ""
    assert os.access(path / "run.sh", os.X_OK)

    # No file under .git mentions a host path (config, reflogs, packed-refs, ...).
    for file in (path / ".git").rglob("*"):
        if file.is_file() and "objects" not in file.parts:
            data = file.read_bytes()
            assert str(tmp_path).encode() not in data, file
            assert str(tmp_path.resolve()).encode() not in data, file

    # Independent: removing the base does not break the clone.
    shutil.rmtree(base.path)
    git(path, "fsck", "--no-progress")
    assert git(path, "cat-file", "-t", base.commit).strip() == "commit"


def test_agent_copy_rejects_bad_id(
    tmp_path: Path, manager: GitWorktreeManager, base: BaseRepo
) -> None:
    with pytest.raises(ValueError):
        manager.create_agent_copy(base, "Bad/Id", tmp_path / "bad")


# --- snapshots -------------------------------------------------------------------------------


def test_snapshot_does_not_touch_agent_state(manager: GitWorktreeManager, copy: AgentCopy) -> None:
    path = copy.path
    (path / "README.md").write_text("# staged\n")
    git(path, "add", "README.md")
    (path / "README.md").write_text("# staged then edited\n")
    (path / "src" / "app.ts").write_text("export const x = 2;\n")
    (path / "scratch.txt").write_text("stash me\n")
    git(path, "stash", "push", "--include-untracked", "--", "scratch.txt")
    (path / "notes.md").write_text("untracked\n")
    before = state(path)

    snap = manager.snapshot(copy, 0)

    assert state(path) == before
    assert git(path, "rev-parse", "refs/weave/snapshots/0").strip() == snap.commit
    assert git(path, "rev-parse", f"{snap.commit}^").strip() == copy.base_commit
    assert git(path, "show", f"{snap.commit}:README.md") == "# staged then edited\n"
    assert git(path, "show", f"{snap.commit}:notes.md") == "untracked\n"
    assert "scratch.txt" not in tree_paths(path, snap.commit)
    assert snap.files_changed == 3  # README.md, src/app.ts, notes.md


def test_snapshot_with_agent_commits_branch_and_ignored_files(
    manager: GitWorktreeManager, copy: AgentCopy
) -> None:
    path = copy.path
    git(path, "checkout", "-q", "-b", "feature")
    (path / "src" / "pay.ts").write_text("export {};\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "agent work")
    (path / "README.md").unlink()
    git(path, "commit", "-q", "-am", "drop readme")
    (path / "untracked.txt").write_text("u\n")
    (path / "debug.log").write_text("ignored\n")
    (path / "build").mkdir()
    (path / "build" / "out.js").write_text("ignored\n")
    (path / "node_modules").mkdir()
    (path / "node_modules" / "dep.js").write_text("skipped\n")
    (path / "tool.sh").write_text("#!/bin/sh\n")
    (path / "tool.sh").chmod(0o755)
    before = state(path)

    snap = manager.snapshot(copy, 3)

    assert state(path) == before
    paths = tree_paths(path, snap.commit)
    assert "src/pay.ts" in paths
    assert "untracked.txt" in paths
    assert paths["tool.sh"] == "100755"
    assert "README.md" not in paths
    for excluded in ("debug.log", "build/out.js", "node_modules/dep.js"):
        assert excluded not in paths
    assert snap.files_changed == 4  # pay.ts, untracked.txt, tool.sh added; README.md deleted


def test_snapshot_keeps_base_files_matching_gitignore(
    tmp_path: Path, manager: GitWorktreeManager
) -> None:
    repo = make_env_repo(tmp_path)
    (repo / "fixture.log").write_text("committed although ignored\n")
    base = manager.materialize(repo, tmp_path / "base.git", message="m")
    copy = manager.create_agent_copy(base, "a1", tmp_path / "a1")
    snap = manager.snapshot(copy, 0)
    assert snap.files_changed == 0
    assert git(copy.path, "rev-parse", f"{snap.commit}^{{tree}}") == git(
        copy.path, "rev-parse", f"{base.commit}^{{tree}}"
    )


def test_snapshot_mid_merge_conflict(manager: GitWorktreeManager, copy: AgentCopy) -> None:
    path = copy.path
    git(path, "checkout", "-q", "-b", "other")
    (path / "README.md").write_text("other\n")
    git(path, "commit", "-q", "-am", "other")
    git(path, "checkout", "-q", "main")
    (path / "README.md").write_text("main\n")
    git(path, "commit", "-q", "-am", "main")
    git(path, "merge", "other", check=False)
    assert (path / ".git" / "MERGE_HEAD").exists()
    before = state(path)

    snap = manager.snapshot(copy, 1)

    assert state(path) == before
    assert (path / ".git" / "MERGE_HEAD").exists()
    assert "<<<<<<<" in git(path, "show", f"{snap.commit}:README.md")


def test_snapshot_mid_rebase(manager: GitWorktreeManager, copy: AgentCopy) -> None:
    path = copy.path
    git(path, "checkout", "-q", "-b", "topic")
    (path / "README.md").write_text("topic\n")
    git(path, "commit", "-q", "-am", "topic")
    git(path, "checkout", "-q", "main")
    (path / "README.md").write_text("main\n")
    git(path, "commit", "-q", "-am", "main")
    git(path, "checkout", "-q", "topic")
    git(path, "rebase", "main", check=False)
    before = state(path)
    snap = manager.snapshot(copy, 0)
    assert state(path) == before
    assert snap.files_changed == 1


def test_snapshot_skips_paths_through_symlinked_dirs(
    tmp_path: Path, manager: GitWorktreeManager, copy: AgentCopy
) -> None:
    secret_dir = tmp_path / "host"
    secret_dir.mkdir()
    (secret_dir / "app.ts").write_text("host secret\n")
    shutil.rmtree(copy.path / "src")
    (copy.path / "src").symlink_to(secret_dir)
    snap = manager.snapshot(copy, 0)
    paths = tree_paths(copy.path, snap.commit)
    assert paths["src"] == "120000"
    assert "src/app.ts" not in paths
    assert "host secret" not in git(copy.path, "log", "-p", snap.commit)


def test_snapshot_does_not_run_agent_configured_programs(
    tmp_path: Path, manager: GitWorktreeManager, copy: AgentCopy
) -> None:
    marker = tmp_path / "pwned"
    cmd = f"touch {marker}"
    git(copy.path, "config", "filter.evil.clean", cmd)
    git(copy.path, "config", "filter.evil.required", "true")
    git(copy.path, "config", "core.fsmonitor", cmd)
    git(copy.path, "config", "diff.external", cmd)
    git(copy.path, "config", "diff.noprefix", "true")
    hooks = copy.path / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    hook = hooks / "reference-transaction"
    hook.write_text(f"#!/bin/sh\n{cmd}\n")
    hook.chmod(0o755)
    (copy.path / ".gitattributes").write_text("* filter=evil\n")
    (copy.path / "README.md").write_text("changed\n")

    snap = manager.snapshot(copy, 0)
    patch = manager.final_patch(copy, snap)
    manager.export(copy, tmp_path / "run" / "repo.git")

    assert not marker.exists()
    assert "diff --git a/README.md b/README.md" in patch


def test_snapshot_seq_is_immutable(manager: GitWorktreeManager, copy: AgentCopy) -> None:
    manager.snapshot(copy, 0)
    with pytest.raises(GitError):
        manager.snapshot(copy, 0)
    with pytest.raises(ValueError):
        manager.snapshot(copy, -1)


def test_snapshot_lists_changed_paths(manager: GitWorktreeManager, copy: AgentCopy) -> None:
    (copy.path / "new.txt").write_text("n\n")
    (copy.path / "README.md").unlink()
    snap = manager.snapshot(copy, 0)
    assert set(snap.paths) == {"new.txt", "README.md"}
    assert snap.files_changed == len(snap.paths)


def test_drop_snapshot_refs_removes_forged_and_old_refs(
    tmp_path: Path, manager: GitWorktreeManager, copy: AgentCopy
) -> None:
    manager.snapshot(copy, 0)
    head = git(copy.path, "rev-parse", "HEAD").strip()
    # The agent forges refs, including one at the next seq the harness will use.
    git(copy.path, "update-ref", "refs/weave/snapshots/1", head)
    git(copy.path, "update-ref", "refs/weave/snapshots/99", head)
    dropped = manager.drop_snapshot_refs(copy)
    assert set(dropped) == {f"refs/weave/snapshots/{n}" for n in (0, 1, 99)}
    assert git(copy.path, "for-each-ref", "refs/weave/snapshots/") == ""
    assert git(copy.path, "rev-parse", "refs/weave/base").strip() == copy.base_commit
    snap = manager.snapshot(copy, 1)  # no longer blocked by the forged ref
    run_repo = tmp_path / "run.git"
    manager.export(copy, run_repo)
    exported = git(run_repo, "for-each-ref", "--format=%(refname)", "refs/agents/")
    assert exported.split() == ["refs/agents/payment/base", "refs/agents/payment/snapshots/1"]
    assert git(run_repo, "rev-parse", "refs/agents/payment/snapshots/1").strip() == snap.commit


# --- export, patch, remove -------------------------------------------------------------------


def test_export_creates_agent_refs(
    tmp_path: Path, manager: GitWorktreeManager, base: BaseRepo, copy: AgentCopy
) -> None:
    run_repo = tmp_path / "run" / "repo.git"
    (copy.path / "a.txt").write_text("a\n")
    s0 = manager.snapshot(copy, 0)
    manager.export(copy, run_repo)
    (copy.path / "b.txt").write_text("b\n")
    s1 = manager.snapshot(copy, 1)
    manager.export(copy, run_repo)

    other = manager.create_agent_copy(base, "ledger", tmp_path / "agents" / "ledger")
    s_other = manager.snapshot(other, 0)
    manager.export(other, run_repo)

    listing = git(run_repo, "for-each-ref", "--format=%(refname) %(objectname)")
    refs = dict(line.split(" ", 1) for line in listing.splitlines())
    assert refs == {
        "refs/agents/payment/base": base.commit,
        "refs/agents/payment/snapshots/0": s0.commit,
        "refs/agents/payment/snapshots/1": s1.commit,
        "refs/agents/ledger/base": base.commit,
        "refs/agents/ledger/snapshots/0": s_other.commit,
    }
    assert git(run_repo, "rev-parse", "--is-bare-repository").strip() == "true"


def test_export_rejects_rewritten_snapshot(
    tmp_path: Path, manager: GitWorktreeManager, copy: AgentCopy
) -> None:
    run_repo = tmp_path / "repo.git"
    manager.snapshot(copy, 0)
    manager.export(copy, run_repo)
    (copy.path / "x").write_text("x\n")
    git(copy.path, "add", "x")
    git(copy.path, "commit", "-q", "-m", "x")
    git(copy.path, "update-ref", "refs/weave/snapshots/0", "HEAD")
    with pytest.raises(GitError):
        manager.export(copy, run_repo)


def test_final_patch_applies_to_base(
    tmp_path: Path, manager: GitWorktreeManager, base: BaseRepo, copy: AgentCopy
) -> None:
    path = copy.path
    (path / "src" / "app.ts").write_text("export const x = 42;\n")
    (path / "README.md").unlink()
    (path / "new.txt").write_text("new\n")
    (path / "data.bin").write_bytes(bytes(reversed(range(256))))
    (path / "run.sh").chmod(0o644)
    snap = manager.snapshot(copy, 0)
    patch = manager.final_patch(copy, snap)
    assert "GIT binary patch" in patch
    assert "old mode 100755" in patch

    check = manager.create_agent_copy(base, "check", tmp_path / "check")
    patch_file = tmp_path / "final.patch"
    patch_file.write_text(patch)
    git(check.path, "apply", "--check", str(patch_file))
    git(check.path, "apply", str(patch_file))
    assert (check.path / "src" / "app.ts").read_text() == "export const x = 42;\n"
    assert not stat.S_IXUSR & (check.path / "run.sh").stat().st_mode


def test_final_patch_empty_when_unchanged(manager: GitWorktreeManager, copy: AgentCopy) -> None:
    snap = manager.snapshot(copy, 0)
    assert snap.files_changed == 0
    assert manager.final_patch(copy, snap) == ""


def test_remove(manager: GitWorktreeManager, copy: AgentCopy) -> None:
    git(copy.path, "gc", "-q")  # read-only pack files
    manager.remove(copy)
    assert not copy.path.exists()
    manager.remove(copy)  # idempotent


def test_remove_refuses_non_copy(tmp_path: Path, manager: GitWorktreeManager) -> None:
    victim = tmp_path / "victim"
    victim.mkdir()
    with pytest.raises(ValueError):
        manager.remove(AgentCopy(agent_id="x", path=victim, base_commit="0" * 40))
    assert victim.exists()


def test_append_snapshot_record(
    tmp_path: Path, manager: GitWorktreeManager, copy: AgentCopy
) -> None:
    out = tmp_path / "agents" / "payment" / "snapshots.jsonl"
    snap = manager.snapshot(copy, 0)
    append_snapshot_record(out, snap, datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC))
    append_snapshot_record(out, snap)
    lines = [json.loads(line) for line in out.read_text().splitlines()]
    assert lines[0] == {
        "seq": 0,
        "ts": "2026-01-02T03:04:05Z",
        "commit": snap.commit,
        "files_changed": 0,
    }
    assert len(lines) == 2
