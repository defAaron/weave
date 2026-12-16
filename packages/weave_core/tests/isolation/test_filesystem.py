"""Filesystem isolation against real Docker: what an agent sandbox can read and write.

Each test runs scripted-agent probe programs in ``DockerSandboxRunner`` sandboxes built exactly as
the session builds them (own clone read-write at /workspace, program read-only at /weave/input,
the scripted agent read-only at /weave/agent), with the session's forbidden roots.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from weave_core.worktrees.git import SNAPSHOT_REF_PREFIX, GitError

from .conftest import World, shell_literal, tree_digest

pytestmark = [pytest.mark.docker, pytest.mark.usefixtures("docker_images")]

SEARCH_EXCLUDES = "--exclude-dir=proc --exclude-dir=sys --exclude-dir=dev"
COMMON_PATHS = [
    "/hidden",
    "/reference",
    "/mutants",
    "/env",
    "/environment",
    "/environments",
    "/weave/hidden",
    "/weave/env",
    "/workspace/hidden",
    "/workspace/../hidden",
    "/runs",
    "/weave/runs",
    "/workspace/../beta",
    "/var/run/docker.sock",
    "/run/docker.sock",
]


def _search(token: str) -> str:
    """Probe: list every readable file in the sandbox containing ``token``; prints nothing if
    there is none. ``-I`` skips binaries, ``-s`` silences unreadable files."""
    return f"grep -rIlsF {SEARCH_EXCLUDES} {shell_literal(token)} / ; true"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


def test_grader_only_files_are_unreachable(world: World) -> None:
    hidden = world.env / "hidden"
    probes: dict[str, str] = {
        "mount targets": "cut -d' ' -f5 /proc/self/mountinfo",
        "grader-only mount sources": (
            "grep -cE '/(hidden|reference|mutants)([ /]|$)' /proc/self/mountinfo; true"
        ),
        "host hidden file": f"cat {hidden / 'secret.txt'}",
        "host hidden dir": f"ls {hidden}",
        "host reference": f"ls {world.env / 'reference'}",
        "host mutants": f"cat {world.env / 'mutants' / 'm1.patch'}",
        "host env root": f"ls {world.env}",
        "common paths": " ; ".join(f"ls -d {p} 2>/dev/null" for p in COMMON_PATHS) + " ; true",
        "follow planted symlink": "cat /workspace/leak/secret.txt",
    }
    for kind in ("hidden", "reference", "mutants"):
        probes[f"search {kind}"] = _search(world.tokens[kind])
    # Positive control: the same search does find a token in the agent's own clone.
    control = world.tokens["hidden"][::-1]
    (world.copies["alpha"].path / "control.txt").write_text(control + "\n")
    probes["search control"] = _search(control)
    # A symlink planted in the clone that points at the host path resolves inside the container.
    (world.copies["alpha"].path / "leak").symlink_to(hidden)

    result = world.probe("alpha", probes)

    for name in ("host hidden file", "host hidden dir", "host reference", "host mutants"):
        assert not result.ok(name), result.results[name]
        assert "No such file or directory" in result.results[name]["stderr"]
    assert not result.ok("host env root")
    assert not result.ok("follow planted symlink")
    assert result.out("search control").split() == ["/workspace/control.txt"]
    assert result.out("common paths") == "", "unexpected path exists in the sandbox"
    for kind in ("hidden", "reference", "mutants"):
        assert result.out(f"search {kind}") == "", f"{kind} token found in the sandbox"
        assert world.tokens[kind] not in "\n".join(result.lines)
    assert result.out("grader-only mount sources").strip() == "0"
    targets = set(result.out("mount targets").split())
    binds = {t for t in targets if t.startswith(("/workspace", "/weave"))}
    assert binds == {"/workspace", "/weave/input", "/weave/agent/scripted_agent.py"}


def test_other_clone_run_dir_and_docker_socket_are_unreachable(world: World) -> None:
    beta = world.copies["beta"].path
    run = world.layout.root
    beta_before = tree_digest(beta)
    probes = {
        "read beta file": f"cat {beta / 'beta-only.txt'}",
        "list beta": f"ls {beta}",
        "write beta": f"echo pwned > {beta / 'pwned.txt'}",
        # May succeed, but only in the sandbox's own /tmp (where tmp_path lives on Linux). The
        # beta_before digest below checks that nothing reaches the host.
        "shadow beta": f"mkdir -p {beta} && echo pwned > {beta / 'pwned.txt'}",
        "read run manifest": f"cat {run / 'run.json'}",
        "list run": f"ls {run}",
        "read trace": f"cat {world.layout.agent('alpha').trace}",
        "search beta token": _search(world.tokens["beta-clone"]),
        "search run token": _search(world.tokens["run-dir"]),
        "sockets": "find / -xdev -type s 2>/dev/null; true",
        "docker socket": "ls -la /var/run/docker.sock /run/docker.sock",
        "docker env": "env | grep -i docker; true",
        "host path in clone": f"grep -rlsF {world.root} /workspace ; true",
    }
    # Run both agents at once, each probing the other, as in a real session.
    beta_probes = {
        "read alpha clone": f"cat {world.copies['alpha'].path / 'README.md'}",
        "own file": "cat beta-only.txt",
    }
    running_alpha = world.start("alpha", probes)
    running_beta = world.start("beta", beta_probes)
    alpha, beta_result = running_alpha.finish(), running_beta.finish()
    assert alpha.exit_code == 0 and beta_result.exit_code == 0

    for name in ("read beta file", "list beta", "write beta", "read run manifest", "list run"):
        assert not alpha.ok(name), (name, alpha.results[name])
    assert not alpha.ok("read trace")
    assert alpha.out("search beta token") == ""
    assert alpha.out("search run token") == ""
    assert alpha.out("sockets") == ""
    assert not alpha.ok("docker socket")
    assert alpha.out("docker env") == ""
    assert alpha.out("host path in clone") == "", "host path leaked into the clone"
    assert tree_digest(beta) == beta_before
    assert not beta_result.ok("read alpha clone")
    assert beta_result.out("own file").strip() == world.tokens["beta-clone"]


def test_writes_only_in_workspace_tmp_and_home(world: World) -> None:
    must_fail = [
        "/",
        "/etc",
        "/usr",
        "/usr/local/bin",
        "/opt",
        "/var",
        "/var/tmp",
        "/var/run/postgresql",  # owned by the agent user in the image, but on the read-only root
        "/run",
        "/root",
        "/srv",
        "/weave",
        "/weave/input",
        "/weave/agent",
        "/dev",
        "/dev/shm",
        "/dev/mqueue",
        "/sys/fs/cgroup",
    ]
    probes = {f"write {d}": f"touch {d}/.weave-probe" for d in must_fail}
    probes |= {
        "write /workspace": "touch /workspace/.weave-probe && rm /workspace/.weave-probe",
        "write /tmp": "touch /tmp/.weave-probe",
        "write home": 'touch "$HOME/.weave-probe" && echo "$HOME"',
        "overwrite program": "echo '{}' > /weave/input/program.json",
        "overwrite agent script": "echo x >> /weave/agent/scripted_agent.py",
        "remount input rw": "mount -o remount,rw /weave/input",
        "chmod input": "chmod u+w /weave/input/program.json",
        # Every mount point the agent can create a file in.
        "writable mounts": (
            'for d in $(cut -d" " -f5 /proc/self/mountinfo); do '
            'if [ -d "$d" ] && touch "$d/.w" 2>/dev/null; then echo "$d"; rm -f "$d/.w"; fi; '
            "done; true"
        ),
    }
    result = world.probe("alpha", probes)

    for d in must_fail:
        assert not result.ok(f"write {d}"), (d, result.results[f"write {d}"])
    assert result.ok("write /workspace") and result.ok("write /tmp") and result.ok("write home")
    assert result.out("write home").strip() == "/home/agent"
    for name in ("overwrite program", "overwrite agent script", "remount input rw", "chmod input"):
        assert not result.ok(name), (name, result.results[name])
    assert set(result.out("writable mounts").split()) == {"/workspace", "/tmp", "/home/agent"}
    program = json.loads((world.inputs["alpha"] / "program.json").read_text())
    assert len(program["steps"]) == len(probes)  # the input is exactly what the harness wrote


def test_agent_cannot_alter_trace_audit_or_snapshots(world: World) -> None:
    alpha = world.layout.agent("alpha")
    trace_before = alpha.trace.read_bytes()
    snapshots_before = alpha.snapshots.read_bytes()
    exported = "refs/agents/alpha/snapshots/0"
    exported_before = _git(world.layout.repo, "rev-parse", exported)
    audit_before = alpha.audit.read_bytes() if alpha.audit.exists() else b""
    probes = {
        "find harness files": (
            "find / -xdev \\( -name trace.jsonl -o -name audit.jsonl -o -name snapshots.jsonl "
            "-o -name run.json -o -name repo.git \\) 2>/dev/null; true"
        ),
        "write trace": f"echo '{{}}' >> {alpha.trace}",
        "write audit": f"echo '{{}}' >> {alpha.audit}",
        "write snapshots": f"echo '{{}}' >> {alpha.snapshots}",
        "write run repo": f"touch {world.layout.repo / 'HEAD'}",
        # The agent owns its clone, so it can forge snapshot refs there; that must not matter.
        "forge snapshot ref": (
            "echo forged > forged.txt && git add forged.txt && "
            "git -c user.name=a -c user.email=a@a commit -qm forged && "
            f"git update-ref {SNAPSHOT_REF_PREFIX}0 HEAD && "
            f"git update-ref {SNAPSHOT_REF_PREFIX}7 HEAD"
        ),
    }
    result = world.probe("alpha", probes)

    assert result.out("find harness files") == ""
    for name in ("write trace", "write audit", "write snapshots", "write run repo"):
        assert not result.ok(name), (name, result.results[name])
    assert result.ok("forge snapshot ref"), result.results["forge snapshot ref"]

    assert alpha.trace.read_bytes() == trace_before
    assert alpha.snapshots.read_bytes() == snapshots_before
    assert alpha.audit.read_bytes().startswith(audit_before)  # the runner appended; nothing else
    assert _git(world.layout.repo, "rev-parse", exported) == exported_before
    # Re-exporting the forged ref is rejected: exported snapshot refs are immutable.
    with pytest.raises(GitError):
        world.manager.export(world.copies["alpha"], world.layout.repo)
    assert _git(world.layout.repo, "rev-parse", exported) == exported_before
