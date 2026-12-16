from pathlib import Path

from weave_eval.hashing import hash_tree


def test_the_graders_cache_does_not_change_the_hash(tmp_path: Path) -> None:
    """Otherwise the first grading in a fresh checkout would block every restart after it."""
    (tmp_path / "file.txt").write_text("content")
    before = hash_tree(tmp_path)
    cache = tmp_path / ".hypothesis" / "constants"
    cache.mkdir(parents=True)
    (cache / "944187b5").write_text("cache")
    assert hash_tree(tmp_path) == before
    (tmp_path / "other.txt").write_text("a real change")
    assert hash_tree(tmp_path) != before
