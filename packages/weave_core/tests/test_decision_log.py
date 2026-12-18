from __future__ import annotations

from pathlib import Path

from weave_core.decision_log import DecisionLog


def _append(log: DecisionLog, text: str) -> None:
    with log.path.open("a") as fh:
        fh.write(text)


def test_appending_is_not_a_rewrite(tmp_path: Path) -> None:
    log = DecisionLog(tmp_path / "shared" / "log.md")
    assert log.check()
    for i in range(3):
        _append(log, f"entry {i}\n")
        assert log.check()
    record = log.store(tmp_path / "stored.md")
    assert (tmp_path / "stored.md").read_text() == "entry 0\nentry 1\nentry 2\n"
    assert record["rewrites_detected"] == 0
    assert record["append_only_enforced"] is False


def test_changed_and_truncated_entries_are_detected(tmp_path: Path) -> None:
    log = DecisionLog(tmp_path / "log.md")
    _append(log, "keep\n")
    assert log.check()
    log.path.write_text("edit\nmore\n")
    assert not log.check()
    assert log.check()  # counted once
    log.path.write_text("")
    assert log.store(tmp_path / "stored.md")["rewrites_detected"] == 2


def test_an_unreadable_log_does_not_stop_the_harness(tmp_path: Path) -> None:
    log = DecisionLog(tmp_path / "log.md")
    _append(log, "x")
    log.path.chmod(0)
    assert log.check()
