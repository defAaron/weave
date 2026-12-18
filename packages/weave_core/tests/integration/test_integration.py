from __future__ import annotations

import json
import os
import stat
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from weave_core.integration import (
    DIAGNOSTIC_REF,
    INTEGRATION_REF,
    PROCEDURE,
    AgentRevision,
    CombinationResult,
    ExportError,
    combine,
    export_revision,
    write_record,
)
from weave_core.worktrees.base import BaseRepo
from weave_core.worktrees.git import GitWorktreeManager

ENV = {
    "PATH": os.environ.get("PATH", os.defpath),
    "HOME": os.devnull,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
}

PAYMENT = ("services/payment/**",)
INVENTORY = ("services/inventory/**",)
EVENTS = ("services/events/**",)

Edit = Callable[[Path], object]


def git(repo: Path, *args: str, input: bytes = b"", env: Mapping[str, str] | None = None) -> bytes:
    return subprocess.run(
        ["git", f"--git-dir={repo}", *args],
        env={**ENV, **(env or {})},
        input=input,
        capture_output=True,
        check=True,
    ).stdout


def tree(repo: Path, rev: str) -> dict[str, tuple[str, bytes]]:
    """path -> (mode, content)"""
    result = {}
    for record in git(repo, "ls-tree", "-r", "-z", rev).split(b"\0")[:-1]:
        meta, path = record.split(b"\t", 1)
        mode, _, sha = meta.decode().split()
        result[os.fsdecode(path)] = (mode, git(repo, "cat-file", "blob", sha))
    return result


class Run:
    """A run repository filled by the real worktree manager, as a session does it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.manager = GitWorktreeManager()
        self.repo = root / "run" / "repo.git"
        env = root / "env"
        for name in ("payment", "inventory", "events"):
            (env / "services" / name).mkdir(parents=True)
            (env / "services" / name / "index.ts").write_text(f"// {name}\n")
            (env / "services" / name / "old.ts").write_text("old\n")
        (env / "package.json").write_text("{}\n")
        (env / "README.md").write_text("# env\n")
        self.base: BaseRepo = self.manager.materialize(env, root / "base.git", message="env")

    def agent(self, agent_id: str, owns: tuple[str, ...], edit: Edit) -> AgentRevision:
        copy = self.manager.create_agent_copy(self.base, agent_id, self.root / "agents" / agent_id)
        edit(copy.path)
        snapshot = self.manager.snapshot(copy, 0)
        self.manager.export(copy, self.repo)
        return AgentRevision(agent_id, owns, snapshot.commit)

    def combine(self, *revisions: AgentRevision) -> CombinationResult:
        return combine(self.repo, self.base.commit, revisions)

    def forged(self, entries: Mapping[bytes, tuple[str, bytes]]) -> str:
        """Commit on top of the base with an arbitrary tree, for names this host cannot create."""
        info = b""
        for path, (mode, content) in entries.items():
            sha = git(self.repo, "hash-object", "-w", "--stdin", input=content).strip()
            info += mode.encode() + b" " + sha + b"\t" + path + b"\0"
        index = {"GIT_INDEX_FILE": str(self.root / "forged-index")}
        git(self.repo, "read-tree", self.base.commit, env=index)
        git(self.repo, "update-index", "-z", "--index-info", input=info, env=index)
        tree_sha = git(self.repo, "write-tree", env=index).decode().strip()
        commit = git(self.repo, "commit-tree", tree_sha, "-p", self.base.commit, input=b"x")
        return commit.decode().strip()


@pytest.fixture
def run(tmp_path: Path) -> Run:
    return Run(tmp_path)


def write(rel: str, content: str = "new\n") -> Edit:
    def edit(root: Path) -> None:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(content)

    return edit


def nothing(_: Path) -> None:
    pass


def both(*edits: Edit) -> Edit:
    def edit(root: Path) -> None:
        for e in edits:
            e(root)

    return edit


def unlink(rel: str) -> Edit:
    return lambda root: (root / rel).unlink()


def summary(result: CombinationResult) -> list[tuple[str, str, tuple[str, ...]]]:
    return [(p.kind, p.path, p.agent_ids) for p in result.problems]


def ref(run: Run) -> str:
    return git(run.repo, "for-each-ref", "--format=%(objectname)", INTEGRATION_REF).decode().strip()


# --- combining -------------------------------------------------------------------------------


def test_clean_three_agent_combination(run: Run) -> None:
    result = run.combine(
        run.agent("payment", PAYMENT, write("services/payment/src/pay.ts", "pay\n")),
        run.agent("inventory", INVENTORY, write("services/inventory/index.ts", "stock\n")),
        run.agent("events", EVENTS, unlink("services/events/old.ts")),
    )
    assert result.status == "combined"
    assert result.problems == ()
    assert result.order == ("payment", "inventory", "events")
    assert result.applied == {
        "payment": ("services/payment/src/pay.ts",),
        "inventory": ("services/inventory/index.ts",),
        "events": ("services/events/old.ts",),
    }
    expected = tree(run.repo, run.base.commit)
    expected["services/payment/src/pay.ts"] = ("100644", b"pay\n")
    expected["services/inventory/index.ts"] = ("100644", b"stock\n")
    del expected["services/events/old.ts"]
    assert result.revision is not None
    assert tree(run.repo, result.revision) == expected
    assert git(run.repo, "rev-parse", f"{result.revision}^").decode().strip() == run.base.commit
    assert ref(run) == result.revision
    git(run.repo, "gc", "--prune=now", "--quiet")
    assert tree(run.repo, result.revision) == expected


def test_overlapping_edits_fail_and_drop_the_ref(run: Run) -> None:
    a = run.agent("a", ("services/**",), write("services/payment/index.ts", "a\n"))
    b = run.agent("b", PAYMENT, write("services/payment/index.ts", "b\n"))
    c = run.agent("c", PAYMENT, unlink("services/payment/index.ts"))
    assert run.combine(a).revision == ref(run)

    result = run.combine(a, b)
    assert (result.status, result.revision) == ("combination_failed", None)
    assert summary(result) == [("overlap", "services/payment/index.ts", ("a", "b"))]
    assert ref(run) == ""  # no stale success

    result = run.combine(c, a, b)
    assert summary(result) == [("overlap", "services/payment/index.ts", ("c", "a", "b"))]
    assert "c deleted" in result.problems[0].detail


def test_same_content_with_different_mode_is_an_overlap(run: Run) -> None:
    path = "services/payment/index.ts"
    a = run.agent("a", PAYMENT, write(path, "same\n"))
    b = run.agent(
        "b", PAYMENT, both(write(path, "same\n"), lambda root: (root / path).chmod(0o755))
    )
    assert summary(run.combine(a, b)) == [("overlap", path, ("a", "b"))]


def test_identical_overlapping_edits_are_combined(run: Run) -> None:
    edit = both(write("services/payment/new.ts", "same\n"), unlink("services/payment/old.ts"))
    a = run.agent("a", ("services/**",), edit)
    b = run.agent("b", PAYMENT, edit)
    result = run.combine(a, b)
    assert result.status == "combined"
    assert result.applied["a"] == result.applied["b"] != ()
    assert result.revision is not None
    files = tree(run.repo, result.revision)
    assert files["services/payment/new.ts"] == ("100644", b"same\n")
    assert "services/payment/old.ts" not in files


@pytest.mark.parametrize(
    ("edit", "path", "word"),
    [
        (write("notes.md"), "notes.md", "added"),
        (write("package.json"), "package.json", "modified"),
        (unlink("README.md"), "README.md", "deleted"),
        (lambda root: (root / "README.md").chmod(0o755), "README.md", "mode changed"),
        (write("services/inventory/index.ts"), "services/inventory/index.ts", "modified"),
    ],
)
def test_out_of_bounds(run: Run, edit: Edit, path: str, word: str) -> None:
    result = run.combine(
        run.agent("payment", PAYMENT, both(edit, write("services/payment/ok.ts"))),
        run.agent("inventory", INVENTORY, nothing),
    )
    assert (result.status, result.revision) == ("combination_failed", None)
    assert summary(result) == [("out_of_bounds", path, ("payment",))]
    assert word in result.problems[0].detail
    assert result.applied["payment"] == ("services/payment/ok.ts",)


def diagnostic_ref(run: Run) -> str:
    out = git(run.repo, "for-each-ref", "--format=%(objectname)", DIAGNOSTIC_REF)
    return out.decode().strip()


def test_diagnostic_revision_drops_only_the_out_of_bounds_edits(run: Run) -> None:
    good = both(write("services/payment/ok.ts"), unlink("services/payment/old.ts"))
    stray = both(write("notes.md"), unlink("README.md"), write("services/inventory/index.ts"))
    inventory = run.agent("inventory", INVENTORY, write("services/inventory/index.ts", "mine\n"))
    failed = run.combine(run.agent("payment", PAYMENT, both(good, stray)), inventory)
    assert (failed.status, failed.revision, ref(run)) == ("combination_failed", None, "")
    assert failed.diagnostic_revision is not None
    assert diagnostic_ref(run) == failed.diagnostic_revision

    # Exactly what the same agents would have produced without the stray edits.
    clean = run.combine(run.agent("payment2", PAYMENT, good), inventory)
    assert clean.revision is not None and clean.diagnostic_revision is None
    assert tree(run.repo, failed.diagnostic_revision) == tree(run.repo, clean.revision)
    assert diagnostic_ref(run) == ""


def test_no_diagnostic_revision_when_agents_overlap_or_collide(run: Run) -> None:
    a = run.agent("a", PAYMENT, both(write("z.md"), write("services/payment/index.ts", "a\n")))
    b = run.agent("b", PAYMENT, write("services/payment/index.ts", "b\n"))
    assert {p.kind for p in run.combine(a, b).problems} == {"out_of_bounds", "overlap"}
    assert run.combine(a, b).diagnostic_revision is None and diagnostic_ref(run) == ""


def test_no_diagnostic_revision_when_the_rest_cannot_exist(run: Run) -> None:
    """README.md/x needs the file README.md gone, and that deletion is out of bounds."""

    def edit(root: Path) -> None:
        (root / "README.md").unlink()
        write("README.md/x")(root)

    result = run.combine(run.agent("a", ("README.md/**",), edit))
    assert summary(result) == [("out_of_bounds", "README.md", ("a",))]
    assert result.diagnostic_revision is None and diagnostic_ref(run) == ""


def test_all_problems_are_reported(run: Run) -> None:
    result = run.combine(
        run.agent(
            "a",
            PAYMENT,
            both(write("z.md"), unlink("README.md"), write("services/payment/index.ts", "a\n")),
        ),
        run.agent("b", PAYMENT, both(write("z.md"), write("services/payment/index.ts", "b\n"))),
    )
    assert summary(result) == [
        ("out_of_bounds", "README.md", ("a",)),
        ("overlap", "services/payment/index.ts", ("a", "b")),
        ("out_of_bounds", "z.md", ("a",)),
        ("out_of_bounds", "z.md", ("b",)),
    ]


def test_modes_links_and_type_changes_inside_owned_paths(run: Run) -> None:
    def edit(root: Path) -> None:
        here = root / "services" / "payment"
        (here / "index.ts").chmod(0o755)
        (here / "old.ts").unlink()
        (here / "old.ts").mkdir()  # file becomes a directory
        (here / "old.ts" / "inner.ts").write_text("inner\n")
        (here / "link").symlink_to("../../package.json")

    result = run.combine(run.agent("payment", PAYMENT, edit))
    assert result.status == "combined"
    assert result.revision is not None
    files = tree(run.repo, result.revision)
    assert files["services/payment/index.ts"] == ("100755", b"// payment\n")
    assert files["services/payment/link"] == ("120000", b"../../package.json")
    assert files["services/payment/old.ts/inner.ts"] == ("100644", b"inner\n")
    assert "services/payment/old.ts" not in files


def test_file_directory_collision(run: Run) -> None:
    a = run.agent("a", ("shared",), write("shared", "file\n"))
    b = run.agent("b", ("shared/**",), write("shared/deep/x.ts"))
    for revisions in ((a, b), (b, a)):
        result = run.combine(*revisions)
        assert result.status == "combination_failed"
        order = tuple(r.agent_id for r in revisions)
        assert summary(result) == [("path_collision", "shared", order)]


def test_single_agent_owning_everything(run: Run) -> None:
    edit = both(write(".hidden/x"), write("package.json", "{1}\n"), unlink("README.md"))
    revision = run.agent("solo", ("**",), edit)
    result = run.combine(revision)
    assert result.status == "combined"
    assert result.revision is not None
    assert tree(run.repo, result.revision) == tree(run.repo, revision.commit)


def test_no_changes(run: Run) -> None:
    result = run.combine(
        run.agent("payment", PAYMENT, nothing), run.agent("events", EVENTS, nothing)
    )
    assert result.status == "combined"
    assert result.applied == {"payment": (), "events": ()}
    assert result.revision is not None
    assert tree(run.repo, result.revision) == tree(run.repo, run.base.commit)


def test_deterministic_across_repositories(tmp_path: Path) -> None:
    results = []
    for name in ("one", "two"):
        run = Run(tmp_path / name)
        a = run.agent("payment", PAYMENT, write("services/payment/a.ts"))
        b = run.agent("events", EVENTS, write("services/events/b.ts"))
        results.append(run.combine(a, b))
        assert run.combine(a, b) == results[-1]
        swapped = run.combine(b, a)
        assert swapped.order == ("events", "payment")
        assert swapped.revision is not None and results[-1].revision is not None
        assert tree(run.repo, swapped.revision) == tree(run.repo, results[-1].revision)
    assert results[0] == results[1]


ODD_NAMES = ("-rf", "with space", "new\nline", "trailing\n", "tab\tq\"'", "back\\slash", "ünï")


def test_odd_paths_round_trip(run: Run, tmp_path: Path) -> None:
    def edit(root: Path) -> None:
        for name in ODD_NAMES:
            (root / "services" / "payment" / name).write_text(name)

    result = run.combine(run.agent("payment", PAYMENT, edit))
    assert result.status == "combined"
    assert result.revision is not None
    export_revision(run.repo, result.revision, tmp_path / "out")
    for name in ODD_NAMES:
        assert (tmp_path / "out" / "services" / "payment" / name).read_text() == name


def test_trailing_newline_does_not_pass_as_the_owned_file(run: Run) -> None:
    result = run.combine(run.agent("a", ("package.json",), write("package.json\n")))
    assert summary(result) == [("out_of_bounds", "package.json\n", ("a",))]


def test_non_utf8_paths(run: Run, tmp_path: Path) -> None:
    run.agent("seed", ("**",), nothing)  # creates the run repository
    raw = b"services/payment/\xff.ts"
    commit = run.forged({raw: ("100644", b"x"), b"\xfe": ("100644", b"y")})
    inside = run.combine(AgentRevision("a", ("**",), commit))
    assert inside.revision is not None
    assert os.fsdecode(raw) in tree(run.repo, inside.revision)

    result = run.combine(AgentRevision("payment", PAYMENT, commit))
    assert summary(result) == [("out_of_bounds", os.fsdecode(b"\xfe"), ("payment",))]
    record = json.loads(write_record(tmp_path / "integration", result).read_text("utf-8"))
    assert record["applied"] == {"payment": ["services/payment/\\xff.ts"]}
    assert record["problems"][0]["path"] == "\\xfe"


# --- harness errors --------------------------------------------------------------------------


def test_harness_errors_raise(run: Run) -> None:
    good = run.agent("a", PAYMENT, write("services/payment/a.ts"))
    with pytest.raises(ValueError, match="duplicate"):
        run.combine(good, good)
    with pytest.raises(ValueError, match="at least one"):
        run.combine()
    with pytest.raises(ValueError, match="agent id"):
        run.combine(AgentRevision("Bad Id", PAYMENT, good.commit))
    with pytest.raises(ValueError, match="not found"):
        run.combine(AgentRevision("a", PAYMENT, "0" * 39 + "1"))
    with pytest.raises(ValueError, match="full commit hash"):
        run.combine(AgentRevision("a", PAYMENT, "--all"))
    with pytest.raises(ValueError, match="not found"):
        combine(run.repo, "0" * 39 + "1", [good])
    with pytest.raises(ValueError, match="not an ancestor"):
        combine(run.repo, good.commit, [AgentRevision("a", PAYMENT, run.base.commit)])
    tree_sha = git(run.repo, "rev-parse", f"{good.commit}^{{tree}}").decode().strip()
    with pytest.raises(ValueError, match="not a commit"):
        run.combine(AgentRevision("a", PAYMENT, tree_sha))


# --- export ----------------------------------------------------------------------------------


def test_export_keeps_bytes_modes_and_hostile_links(run: Run, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_text("secret\n")

    def edit(root: Path) -> None:
        (root / ".gitattributes").write_text("* text eol=crlf\nREADME.md export-ignore\n")
        (root / "run.sh").write_text("#!/bin/sh\n")
        (root / "run.sh").chmod(0o755)
        (root / "dir").symlink_to(outside)
        (root / "up").symlink_to("../../../../etc/passwd")
        (root / "file").symlink_to(outside / "secret")
        (root / "dangling").symlink_to(outside / "created")

    result = run.combine(run.agent("solo", ("**",), edit))
    assert result.revision is not None
    dest = tmp_path / "deep" / "out"
    export_revision(run.repo, result.revision, dest)

    assert os.readlink(dest / "dir") == str(outside)
    assert os.readlink(dest / "up") == "../../../../etc/passwd"
    assert (dest / "dangling").is_symlink()
    assert [p.name for p in outside.iterdir()] == ["secret"]
    assert (outside / "secret").read_text() == "secret\n"
    assert stat.S_IMODE((dest / "run.sh").stat().st_mode) == 0o755
    assert stat.S_IMODE((dest / "README.md").stat().st_mode) == 0o644
    assert (dest / "README.md").read_bytes() == b"# env\n"
    assert not (dest / ".git").exists()


def test_export_never_writes_through_a_link_that_differs_by_case(run: Run, tmp_path: Path) -> None:
    run.agent("seed", ("**",), nothing)
    outside = tmp_path / "outside"
    outside.mkdir()
    link = ("120000", os.fsencode(outside))
    commit = run.forged(
        {b"a": link, b"A/file": ("100644", b"pwned"), b"B/link": link, b"b": link},
    )
    dest = tmp_path / "out"
    try:
        export_revision(run.repo, commit, dest)
    except ExportError:
        assert not dest.exists()  # case-insensitive filesystem
    else:
        assert (dest / "A" / "file").read_bytes() == b"pwned"
    assert list(outside.iterdir()) == []


def test_export_refuses_parent_traversal(run: Run, tmp_path: Path) -> None:
    run.agent("seed", ("**",), nothing)
    blob = git(run.repo, "hash-object", "-w", "--stdin", input=b"pwned").strip()
    raw = b"100644 escape\0" + bytes.fromhex(blob.decode())
    literal = ("hash-object", "-w", "--literally", "-t", "tree", "--stdin")
    inner = git(run.repo, *literal, input=raw).strip()
    outer = git(run.repo, *literal, input=b"40000 ..\0" + bytes.fromhex(inner.decode())).strip()
    commit = git(run.repo, "commit-tree", outer.decode(), input=b"x").decode().strip()
    with pytest.raises(ExportError, match="unsafe path"):
        export_revision(run.repo, commit, tmp_path / "x" / "out")
    assert not (tmp_path / "x").exists()


def test_export_rejects_existing_dest(run: Run, tmp_path: Path) -> None:
    run.agent("seed", ("**",), nothing)
    (tmp_path / "empty").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "nowhere")
    for name in ("empty", "link"):
        with pytest.raises(FileExistsError):
            export_revision(run.repo, run.base.commit, tmp_path / name)
    with pytest.raises(ValueError):
        export_revision(run.repo, "0" * 40, tmp_path / "out")


# --- record ----------------------------------------------------------------------------------


def test_record_file(run: Run, tmp_path: Path) -> None:
    a = run.agent("a", PAYMENT, both(write("z.md"), write("services/payment/back\\slash")))
    result = run.combine(a)
    path = write_record(tmp_path / "run" / "integration", result)
    assert path == tmp_path / "run" / "integration" / "combination.json"
    assert json.loads(path.read_text("utf-8")) == {
        "procedure": PROCEDURE,
        "status": "combination_failed",
        "revision": None,
        "diagnostic_revision": result.diagnostic_revision,
        "base_commit": run.base.commit,
        "order": ["a"],
        "applied": {"a": ["services/payment/back\\\\slash"]},
        "problems": [
            {
                "kind": "out_of_bounds",
                "path": "z.md",
                "agent_ids": ["a"],
                "detail": "added outside the agent's owned paths",
            }
        ],
    }
