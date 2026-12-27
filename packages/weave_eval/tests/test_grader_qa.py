from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from weave_eval.cli import app
from weave_eval.grader_qa import CorpusEntry, Expectation, build_artifact, load_corpus, run_qa
from weave_eval.grading import GradingError

from .conftest import FIXTURE_ENV


def test_full_corpus_behaves_as_expected() -> None:
    report = run_qa(FIXTURE_ENV)
    by_id = {a.id: a for a in report.artifacts}
    assert report.ok, [(a.id, a.problems, a.error) for a in report.artifacts]
    assert by_id["reference"].rewards == [1.0, 1.0]
    assert by_id["reference"].flaky_checks == []
    assert by_id["mutant-consumer-off-by-one"].killed is True
    assert by_id["mutant-noop"].killed is False
    assert report.mutation_score == 0.5
    assert report.to_json()["surviving_mutants"] == ["mutant-noop"]


def test_unexpected_success_is_reported(tmp_path: Path) -> None:
    corpus = load_corpus(FIXTURE_ENV / "mutants" / "corpus")
    entry = next(a for a in corpus.artifacts if a.id == "missing-consumer")
    entry.expect.success = True
    path = tmp_path / "corpus.yaml"
    path.write_text(json.dumps(corpus.model_dump(by_alias=True)))
    report = run_qa(FIXTURE_ENV, path, only=["missing-consumer"])
    assert not report.ok
    assert "expected success=True" in report.artifacts[0].problems[0]


def test_minimum_reward_applies_to_every_kind(tmp_path: Path) -> None:
    """Half of a broken pair is expected to pass every check on its own."""
    corpus = load_corpus(FIXTURE_ENV / "mutants" / "corpus")
    entry = next(a for a in corpus.artifacts if a.id == "missing-consumer")
    entry.expect = Expectation(min_reward=1.0)
    path = tmp_path / "corpus.yaml"
    path.write_text(json.dumps(corpus.model_dump(by_alias=True)))
    report = run_qa(FIXTURE_ENV, path, only=["missing-consumer"])
    assert "expected reward >= 1.0" in report.artifacts[0].problems[0]


def test_flaky_check_detected() -> None:
    from weave_eval.grading import grade

    calls = {"n": 0}

    def flaky_grade(env: Path, art: Path, seeds: object) -> object:
        calls["n"] += 1
        if calls["n"] == 2:
            (art / "consumer" / "value.txt").write_text("0\n")
        return grade(env, art)

    report = run_qa(FIXTURE_ENV, only=["reference"], grade_fn=flaky_grade)  # type: ignore[arg-type]
    assert report.artifacts[0].flaky_checks == ["integration.consume"]
    assert not report.ok


def test_bad_patch_is_an_error(tmp_path: Path) -> None:
    entry = CorpusEntry.model_validate(
        {
            "id": "x",
            "kind": "mutant",
            "description": "d",
            "patches": ["mutants/wrong-consumer.patch"],
        }
    )
    with pytest.raises(GradingError, match="does not apply"):
        build_artifact(FIXTURE_ENV, entry, tmp_path / "a")


def test_corpus_rejects_path_escape() -> None:
    with pytest.raises(ValueError):
        CorpusEntry.model_validate(
            {"id": "x", "kind": "mutant", "description": "d", "patches": ["../evil.patch"]}
        )


def test_cli_grader_qa(tmp_path: Path) -> None:
    out = tmp_path / "qa.json"
    result = CliRunner().invoke(
        app, ["grader-qa", str(FIXTURE_ENV), "--out", str(out), "--repeats", "1"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(out.read_text())["mutation_score"] == 0.5


def test_corpus_fragments_merge() -> None:
    corpus = load_corpus(FIXTURE_ENV / "mutants" / "corpus")
    assert corpus.artifacts[0].id == "reference"
    assert len(corpus.artifacts) == 5
    assert corpus.repeats_valid == 2
