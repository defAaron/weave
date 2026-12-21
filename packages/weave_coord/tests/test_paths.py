from __future__ import annotations

from pathlib import Path

import pytest

from weave_coord.intel.paths import HiddenAssetError, check_file, check_tree

REPO_ROOT = Path(__file__).resolve().parents[3]
ENV = REPO_ROOT / "environments" / "payments-v1"


def _env(tmp_path: Path) -> Path:
    env = tmp_path / "environments" / "demo"
    for d in ("repo/src", "hidden", "reference", "mutants"):
        (env / d).mkdir(parents=True)
    (env / "manifest.yaml").write_text("id: demo\n")
    return env


def test_starting_repo_is_allowed() -> None:
    assert check_tree(ENV / "repo") == (ENV / "repo").resolve()


@pytest.mark.parametrize("name", ["hidden", "reference", "mutants"])
def test_forbidden_dirs_and_their_files_are_refused(tmp_path: Path, name: str) -> None:
    env = _env(tmp_path)
    with pytest.raises(HiddenAssetError):
        check_tree(env / name)
    with pytest.raises(HiddenAssetError):
        check_file(env / name / "deep" / "x.ts")


def test_env_dir_and_repo_root_are_refused(tmp_path: Path) -> None:
    env = _env(tmp_path)
    with pytest.raises(HiddenAssetError):
        check_tree(env)
    with pytest.raises(HiddenAssetError):
        check_tree(tmp_path)
    with pytest.raises(HiddenAssetError):
        check_tree(REPO_ROOT)


def test_symlink_into_hidden_is_refused(tmp_path: Path) -> None:
    env = _env(tmp_path)
    (env / "hidden" / "secret.ts").write_text("export const x = 1;\n")
    link = env / "repo" / "src" / "link.ts"
    link.symlink_to(env / "hidden" / "secret.ts")
    assert check_tree(env / "repo")
    with pytest.raises(HiddenAssetError):
        check_file(link)


def test_a_dir_merely_named_hidden_outside_an_environment_is_fine(tmp_path: Path) -> None:
    (tmp_path / "app" / "hidden").mkdir(parents=True)
    assert check_file(tmp_path / "app" / "hidden" / "x.ts")
