"""End-to-end suppression through real tasks (backlog P0.2).

Each test follows the review loop's lifecycle:
  run 1 — the finding is reported;
  a reviewer accepts it as a false positive at its current magnitude;
  run 2 — same data: the finding is suppressed;
  run 3 — the problem has worsened beyond tolerance: the finding is reported
          again, labelled "previously accepted, now worse" with both values.
"""
from __future__ import annotations

import builtins
import contextlib
import io
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from agent.review import reviewer
from agent.tasks.base_task import RunContext, TaskResult
from agent.tasks.categorical_cleaning import CategoricalCleaningTask
from agent.tasks.data_dictionary import DataDictionaryTask
from agent.tasks.impossible_values import ImpossibleValuesTask
from agent.tasks.missing_values import MissingValuesTask
from knowledge.knowledge_base import RESURFACED_LABEL, KnowledgeBase


# ── Helpers ─────────────────────────────────────────────────────────────────


@pytest.fixture
def env(tmp_path: Path) -> dict[str, Any]:
    kb_path = tmp_path / "learnings.json"
    reports = tmp_path / "reports"
    common = {"reports_dir": str(reports), "knowledge_base_path": str(kb_path)}
    csv_path = tmp_path / "data.csv"
    dict_path = tmp_path / "dictionary.md"
    dict_path.write_text(
        "| Variable | Definition | Data Type |\n"
        "| --- | --- | --- |\n"
        "| amount | Order amount | Integer/Number |\n",
        encoding="utf-8",
    )
    config = {
        "data_dictionary": {
            **common,
            "csv_path": str(csv_path),
            "dictionary_path": str(dict_path),
            "sample_rows": 1000,
            "inconsistency_threshold": 0.05,
            "case_insensitive_column_match": True,
        },
        "missing_values": {**common, "high_null_threshold": 0.50},
        "impossible_values": {
            **common,
            "min_violation_rate": 0.0,
            "rules": [{"label": "score_range", "column": "score", "min": 0, "max": 10}],
        },
        "categorical_cleaning": {
            **common,
            "max_cardinality": 50,
            "similarity_threshold": 0.85,
            "low_frequency_threshold": 0.0,
            "columns_include": [],
            "columns_exclude": [],
        },
        "llm_dedup": {"enabled": False},
        "knowledge_base": {"tolerance": {"high_null": 0.10, "impossible_value": 0.05,
                                         "type_mismatch": 0.05, "categorical_cleaning": 2}},
    }
    return {"tmp": tmp_path, "config": config, "kb_path": kb_path, "csv_path": csv_path}


def run(task, env: dict[str, Any], df: pd.DataFrame) -> TaskResult:
    df.to_csv(env["csv_path"], index=False)  # data_dictionary reads the CSV itself
    ctx = RunContext(base_dir=env["tmp"], config=env["config"], sample_df=df)
    with contextlib.redirect_stdout(io.StringIO()):
        result = task.run(ctx)
    assert result.ok, result.message
    return result


def accept(env: dict[str, Any], column: str, issue_type: str, observed: float) -> None:
    KnowledgeBase.from_config(env["kb_path"], env["config"]).add_learning(
        column_name=column, issue_type=issue_type, expected_type="—",
        detail="accepted in test", resolution="false_positive", observed_value=observed,
    )


def report_text(result: TaskResult) -> str:
    return Path(result.report_path).read_text(encoding="utf-8")


def with_nulls(n_null: int, total: int = 20) -> pd.DataFrame:
    return pd.DataFrame({"id": range(total),
                         "notes": [None] * n_null + ["x"] * (total - n_null)})


# ── missing_values: rate measure ────────────────────────────────────────────


def test_high_null_lifecycle(env):
    first = run(MissingValuesTask(), env, with_nulls(11))           # 55%
    [row] = first.raw_findings["high_null"]
    assert row["observed_value"] == pytest.approx(0.55)
    assert row["previously_accepted"] is None
    accept(env, "notes", "high_null", row["observed_value"])

    same = run(MissingValuesTask(), env, with_nulls(13))            # 65% = 55% + 10 pts
    assert same.raw_findings["high_null"] == []
    assert same.findings["suppressed_by_learnings_count"] == 1

    worse = run(MissingValuesTask(), env, with_nulls(16))           # 80%
    [row] = worse.raw_findings["high_null"]
    prev = row["previously_accepted"]
    assert prev["status"] == "worse"
    assert prev["accepted_value"] == pytest.approx(0.55)
    assert prev["observed_value"] == pytest.approx(0.80)
    assert worse.findings["resurfaced_count"] == 1
    text = report_text(worse)
    assert "Previously accepted, now worse" in text
    assert "55.0%" in text and "80.0%" in text
    assert f"| {RESURFACED_LABEL} | 1 |" in text


# ── impossible_values: rate measure on a rule label ─────────────────────────


def scores(n_bad: int, total: int = 40) -> pd.DataFrame:
    return pd.DataFrame({"score": [99] * n_bad + [5] * (total - n_bad)})


def test_impossible_value_lifecycle(env):
    first = run(ImpossibleValuesTask(), env, scores(2))             # 5%
    [row] = first.raw_findings["impossible_values"]
    accept(env, "score_range", "impossible_value", row["observed_value"])

    assert run(ImpossibleValuesTask(), env, scores(4)).raw_findings["impossible_values"] == []  # 10%

    worse = run(ImpossibleValuesTask(), env, scores(8))             # 20%
    [row] = worse.raw_findings["impossible_values"]
    assert row["previously_accepted"]["status"] == "worse"
    assert "Previously accepted, now worse" in report_text(worse)


# ── categorical_cleaning: count measure ─────────────────────────────────────


def channels(groups: int) -> pd.DataFrame:
    words = ["Alpha", "Bravo", "Charlie", "Kilo", "Oscar", "Zulu"]
    values: list[str] = []
    for i, w in enumerate(words):
        values += [w] * 10 + ([w.lower()] * 10 if i < groups else [])
    return pd.DataFrame({"channel": values})


def test_categorical_lifecycle(env):
    first = run(CategoricalCleaningTask(), env, channels(1))
    [row] = first.raw_findings["categorical_findings"]
    assert row["observed_value"] == 1
    accept(env, "channel", "categorical_cleaning", row["observed_value"])

    assert run(CategoricalCleaningTask(), env, channels(3)).raw_findings["categorical_findings"] == []

    worse = run(CategoricalCleaningTask(), env, channels(5))
    [row] = worse.raw_findings["categorical_findings"]
    assert row["previously_accepted"]["accepted_value"] == 1
    assert row["previously_accepted"]["observed_value"] == 5


# ── data_dictionary: type-check failure rate ────────────────────────────────


def amounts(n_bad: int, total: int = 40) -> pd.DataFrame:
    return pd.DataFrame({"amount": ["abc"] * n_bad + ["12"] * (total - n_bad)})


def test_type_mismatch_lifecycle(env):
    first = run(DataDictionaryTask(), env, amounts(4))              # 10% non-numeric
    [row] = first.raw_findings["inconsistencies"]
    assert row["observed_value"] == pytest.approx(0.10)
    accept(env, "amount", "type_mismatch", row["observed_value"])

    assert run(DataDictionaryTask(), env, amounts(6)).raw_findings["inconsistencies"] == []

    worse = run(DataDictionaryTask(), env, amounts(12))             # 30%
    [row] = worse.raw_findings["inconsistencies"]
    assert row["previously_accepted"]["status"] == "worse"
    assert "Previously accepted, now worse" in row["notes"]


# ── Reviewer: stores the magnitude and re-asks resurfaced findings ──────────


def review(env, monkeypatch, answers: list[str], **kwargs) -> None:
    it = iter(answers)
    monkeypatch.setattr(builtins, "input", lambda *_: next(it))
    kb = KnowledgeBase.from_config(env["kb_path"], env["config"])
    with contextlib.redirect_stdout(io.StringIO()):
        reviewer._review_finding(
            kb=kb, index=1, total=1, task_name="missing_values", column="notes",
            issue_type="high_null", expected_type="—", detail="test", context={},
            **kwargs,
        )


def test_reviewer_records_magnitude(env, monkeypatch):
    review(env, monkeypatch, ["f", ""], observed_value=0.55)
    learning = KnowledgeBase(env["kb_path"]).latest("notes", "high_null")
    assert learning["observed_value"] == pytest.approx(0.55)
    assert learning["tolerance"] == pytest.approx(0.10)


def test_reviewer_asks_again_for_resurfaced_finding(env, monkeypatch):
    accept(env, "notes", "high_null", 0.55)
    prev = KnowledgeBase(env["kb_path"]).check("notes", "high_null", 0.80).finding_field()
    # No "Re-review? [y/N]" prompt: the first answer is the resolution itself.
    review(env, monkeypatch, ["f", ""], observed_value=0.80, previously_accepted=prev)
    kb = KnowledgeBase.from_config(env["kb_path"], env["config"])
    assert kb.latest("notes", "high_null")["observed_value"] == pytest.approx(0.80)
    assert kb.check("notes", "high_null", 0.85).status == "suppressed"
