"""Contracts of each task's run() (backlog P1.3).

Mutation testing showed that the detectors' helper functions were well tested
but the code that wires them together was not: a task could ignore its
configured threshold, stop at the first skipped column, pass the wrong size to
the knowledge base, or drop the note a reviewer wrote, and no test failed.

These tests pin down what every task promises to the runner, the review loop
and the dashboard:
  - it reads the CSV itself (through load_sample) when given no sample, and
    fails cleanly when the CSV is missing;
  - its documented defaults apply when its config section is absent, and its
    configured values replace them when present;
  - one skipped, passing or suppressed column never stops the others being
    checked;
  - suppression uses the right name, issue type and size, and a resurfaced
    finding carries the reviewer's note and the previous decision.
"""
from __future__ import annotations

import contextlib
import copy
import io
import re
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from agent.runner import TASK_FACTORIES
from agent.tasks.base_task import RunContext, TaskResult
from agent.tasks.categorical_cleaning import CategoricalCleaningTask
from agent.tasks.data_dictionary import DataDictionaryTask
from agent.tasks.data_types import DataTypesTask
from agent.tasks.dtypes import format_number
from agent.tasks.impossible_values import ImpossibleValuesTask
from agent.tasks.invalid_entries import InvalidEntriesTask
from agent.tasks.missing_values import MissingValuesTask
from agent.tasks.outliers import OutliersTask, _iqr_outliers, _zscore_outliers
from knowledge.knowledge_base import KnowledgeBase
from tests.helpers import report_text

TASK_NAMES = sorted(TASK_FACTORIES)
NOTE = "seasonal backlog, agreed with ops"


def execute(task, base_dir: Path, config: dict[str, Any], df: pd.DataFrame | None = None) -> TaskResult:
    ctx = RunContext(base_dir=base_dir, config=config, sample_df=df)
    with contextlib.redirect_stdout(io.StringIO()):
        return task.run(ctx)


def ok(task, base_dir: Path, config: dict[str, Any], df: pd.DataFrame) -> TaskResult:
    result = execute(task, base_dir, config, df)
    assert result.ok, result.message
    return result


def learn(kb_path: Path, config: dict[str, Any], name: str, issue_type: str,
          observed: float | None, note: str = "", tolerance: float | None = None) -> None:
    KnowledgeBase.from_config(kb_path, config).add_learning(
        column_name=name, issue_type=issue_type, expected_type="—", detail="test",
        resolution="false_positive", note=note, observed_value=observed, tolerance=tolerance,
    )


def minimal_config(tmp: Path, **sections: Any) -> dict[str, Any]:
    """Only the paths every task needs; every other setting is left to defaults."""
    dict_path = tmp / "dictionary.md"
    if not dict_path.exists():
        dict_path.write_text("| Variable | Definition | Data Type |\n| --- | --- | --- |\n"
                             "| amount | Amount | Integer/Number |\n", encoding="utf-8")
    return {"data_dictionary": {"csv_path": "data.csv", "dictionary_path": "dictionary.md"},
            **copy.deepcopy(sections)}


SMALL = pd.DataFrame({"amount": range(40), "score": [5] * 39 + [99]})


# ── Reading the CSV ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", TASK_NAMES)
def test_task_samples_the_csv_itself_when_given_no_sample(env, name):
    SMALL.to_csv(env["csv_path"], index=False)
    result = execute(TASK_FACTORIES[name](), env["tmp"], env["config"])
    assert result.ok, result.message
    assert "all 40 rows (file has no more than sample_rows = 1,000)" in report_text(result)


@pytest.mark.parametrize("name", TASK_NAMES)
def test_task_reports_a_missing_csv(env, name):
    result = execute(TASK_FACTORIES[name](), env["tmp"], env["config"])
    assert result.ok is False
    assert result.message == f"CSV not found: {env['csv_path'].resolve()}"


def test_data_dictionary_reports_a_missing_dictionary(env):
    SMALL.to_csv(env["csv_path"], index=False)
    env["config"]["data_dictionary"]["dictionary_path"] = "nowhere.md"
    result = execute(DataDictionaryTask(), env["tmp"], env["config"], SMALL)
    assert result.ok is False
    assert result.message == f"Dictionary not found: {(env['tmp'] / 'nowhere.md').resolve()}"


# ── Default paths ───────────────────────────────────────────────────────────

# impossible_values has no rules without its section, so it is given rules.
RULES = {"impossible_values": {"rules": [{"label": "score_range", "column": "score", "max": 10}]}}


@pytest.mark.parametrize("name", TASK_NAMES)
def test_default_report_and_knowledge_base_paths(tmp_path, name):
    SMALL.to_csv(tmp_path / "data.csv", index=False)
    result = ok(TASK_FACTORIES[name](), tmp_path, minimal_config(tmp_path, **RULES), SMALL)
    assert result.report_path.parent == (tmp_path / "outputs" / "reports").resolve()
    if "kb_path" in result.raw_findings:
        assert result.raw_findings["kb_path"] == str((tmp_path / "knowledge" / "learnings.json").resolve())


# missing_values does not fall back to data_dictionary.reports_dir.
OWN_REPORTS_DIR = {"missing_values": "outputs/reports", "data_dictionary": "dd_reports"}


@pytest.mark.parametrize("name", TASK_NAMES)
def test_reports_dir_falls_back_to_the_data_dictionary_setting(tmp_path, name):
    SMALL.to_csv(tmp_path / "data.csv", index=False)
    config = minimal_config(tmp_path, **RULES)
    config["data_dictionary"]["reports_dir"] = "dd_reports"
    result = ok(TASK_FACTORIES[name](), tmp_path, config, SMALL)
    assert result.report_path.parent == (tmp_path / OWN_REPORTS_DIR.get(name, "dd_reports")).resolve()


@pytest.mark.parametrize("name", [n for n in TASK_NAMES if n != "data_types"])
def test_configured_knowledge_base_path_is_the_one_used(tmp_path, name):
    SMALL.to_csv(tmp_path / "data.csv", index=False)
    config = minimal_config(tmp_path, **RULES)
    config.setdefault(name, {})["knowledge_base_path"] = "kb/custom.json"
    result = ok(TASK_FACTORIES[name](), tmp_path, config, SMALL)
    assert result.raw_findings["kb_path"] == str((tmp_path / "kb" / "custom.json").resolve())


def test_impossible_values_without_rules_skips_cleanly(tmp_path):
    result = ok(ImpossibleValuesTask(), tmp_path, minimal_config(tmp_path), SMALL)
    assert result.message == ("No rules configured — skipping impossible values check. "
                              "Add rules under impossible_values.rules in agent_config.yaml.")
    assert result.findings == {"rules_evaluated": 0}
    assert result.report_path is None


# ── missing_values ──────────────────────────────────────────────────────────


def nulls(n: int, total: int = 20) -> list:
    return [None] * n + ["x"] * (total - n)


def test_missing_values_defaults(tmp_path):
    df = pd.DataFrame({"empty": nulls(20), "half": nulls(10), "some": nulls(9), "full": nulls(0)})
    result = ok(MissingValuesTask(), tmp_path, minimal_config(tmp_path), df)
    raw = result.raw_findings
    assert raw["always_null"] == ["empty"]
    assert [r["column"] for r in raw["high_null"]] == ["half"]          # 50% ≥ 0.50; 45% is not
    assert raw["high_null"][0]["null_rate"] == raw["high_null"][0]["observed_value"] == 0.5
    assert [p["column"] for p in raw["null_profile"]] == ["empty", "half", "some", "full"]
    assert [p["null_count"] for p in raw["null_profile"]] == [20, 10, 9, 0]
    assert result.findings == {"columns_profiled": 4, "always_null_count": 1, "high_null_count": 1,
                               "suppressed_by_learnings_count": 0, "resurfaced_count": 0}


def test_missing_values_configured_thresholds(tmp_path):
    df = pd.DataFrame({"mostly": nulls(19), "third": nulls(7), "few": nulls(5)})
    config = minimal_config(tmp_path, missing_values={"high_null_threshold": 0.3,
                                                      "always_null_threshold": 0.9})
    raw = ok(MissingValuesTask(), tmp_path, config, df).raw_findings
    assert raw["always_null"] == ["mostly"]                              # 95% ≥ 0.9
    assert [r["column"] for r in raw["high_null"]] == ["third"]          # 35% ≥ 0.3, 25% is not


def test_missing_values_report_sorts_by_null_rate(tmp_path):
    df = pd.DataFrame({"low": nulls(2), "high": nulls(15), "mid": nulls(11), "top": nulls(17)})
    result = ok(MissingValuesTask(), tmp_path, minimal_config(tmp_path), df)
    text = report_text(result)
    profile = text.split("## Null profile")[1].split("## Always-null")[0]
    high = text.split("## High-null columns")[1].split("## Suppressed")[0]
    for section in (profile, high):
        assert section.index("top") < section.index("high") < section.index("mid")
    assert profile.index("mid") < profile.index("low")


def test_missing_values_suppression_contract(tmp_path):
    config = minimal_config(tmp_path)
    kb_path = tmp_path / "knowledge" / "learnings.json"
    df = pd.DataFrame({"gone": nulls(20), "dead": nulls(20), "a": nulls(12), "b": nulls(16)})
    learn(kb_path, config, "gone", "always_null", None)
    learn(kb_path, config, "a", "high_null", 0.6)
    learn(kb_path, config, "b", "high_null", 0.5, note=NOTE)              # 80% is worse
    result = ok(MissingValuesTask(), tmp_path, config, df)
    raw = result.raw_findings
    assert raw["always_null"] == ["dead"]
    [row] = raw["high_null"]
    assert row["column"] == "b" and row["note"] == NOTE
    assert row["previously_accepted"]["status"] == "worse"
    assert result.findings["suppressed_by_learnings_count"] == 2
    assert result.findings["resurfaced_count"] == 1
    text = report_text(result)
    assert "`gone`" in text and "`a`" in text


# ── outliers ────────────────────────────────────────────────────────────────

N = 30
BASE = list(range(29))


def outlier_frame() -> pd.DataFrame:
    """Columns in an order where every early one must be passed over."""
    return pd.DataFrame({
        "sparse": [float(v) for v in BASE[:28]] + [1000.0, np.nan],    # 29 non-null
        "flat": [5.0] * N,
        "flag": [True, False] * (N // 2),
        "fine_when": ["2024-06-01"] * N,
        "label": ["a"] * N,
        "when": ["2024-06-01"] * 26 + ["1999-12-31", "2000-01-01", "2035-12-31", "2036-01-01"],
        "both": [float(v) for v in BASE + [100]],
        "iqr_only": [float(v) for v in BASE + [45]],
        "z_only": [0.0] * 14 + [10.0] * 15 + [24.0],
    })


def test_outlier_fixture_preconditions():
    df = outlier_frame()
    assert (_iqr_outliers(df["iqr_only"], 1.5)["total"], _zscore_outliers(df["iqr_only"], 3.0)["total"]) == (1, 0)
    assert (_iqr_outliers(df["z_only"], 1.5)["total"], _zscore_outliers(df["z_only"], 3.0)["total"]) == (0, 1)
    assert (_iqr_outliers(df["both"], 1.5)["total"], _zscore_outliers(df["both"], 3.0)["total"]) == (1, 1)


def test_outliers_defaults(tmp_path):
    result = ok(OutliersTask(), tmp_path, minimal_config(tmp_path), outlier_frame())
    by_col = {f["column"]: f for f in result.raw_findings["outliers"]}
    assert list(by_col) == ["when", "both", "iqr_only", "z_only"]

    when = by_col["when"]                      # 2000–2035 inclusive
    assert when["check_type"] == "temporal"
    assert when["violation_count"] == 2
    assert when["violation_rate"] == when["observed_value"] == 2 / N
    assert when["sample_values"] == ["1999-12-31 00:00:00+00:00", "2036-01-01 00:00:00+00:00"]
    assert when["detail"].startswith("2 timestamp(s) outside 2000–2035; examples: 1999-12-31")
    assert when["previously_accepted"] is None

    both = by_col["both"]
    q1, q3 = pd.Series(BASE + [100.0]).quantile([0.25, 0.75])
    assert both["iqr"]["fence_high"] == format_number(q3 + 1.5 * (q3 - q1))
    assert both["zscore"]["threshold"] == 3.0
    assert both["violation_count"] == 1
    assert both["violation_rate"] == both["observed_value"] == 1 / N
    assert both["detail"].startswith("IQR: 1 outlier(s)")
    assert "; Z-score: 1 outlier(s) (|z| > 3.0," in both["detail"]
    assert both["sample_values"] == ["100"]
    assert "Z-score" not in by_col["iqr_only"]["detail"]
    assert by_col["z_only"]["detail"].startswith("Z-score: 1 outlier(s)")

    assert result.findings == {"numeric_columns_with_outliers": 3,
                               "timestamp_columns_with_temporal_outliers": 1,
                               "suppressed_by_learnings": 0, "resurfaced_count": 0}
    text = report_text(result)
    assert "sparse (too few non-null values: 29)" in text
    assert "- **Min non-null rows to evaluate:** 30" in text


def test_outliers_configured(tmp_path):
    config = minimal_config(tmp_path, outliers={
        "iqr_multiplier": 3.0, "zscore_threshold": 2.0, "min_non_null_rows": 3,
        "temporal_min_year": 1990, "temporal_max_year": 2040, "columns_exclude": ["BOTH"],
        "reports_dir": "ol_reports",
    })
    config["data_dictionary"]["reports_dir"] = "dd_reports"
    df = outlier_frame()
    # 1995 and 2038 are outliers only under the default 2000–2035 range.
    df["when"] = ["2024-06-01"] * 26 + ["1995-06-01", "2038-01-01", "1989-12-31", "2041-01-01"]
    df["tiny"] = [1.0, 2.0, 3.0] + [np.nan] * (N - 3)
    result = ok(OutliersTask(), tmp_path, config, df)
    by_col = {f["column"]: f for f in result.raw_findings["outliers"]}
    assert "both" not in by_col
    assert by_col["when"]["violation_count"] == 2
    assert by_col["when"]["detail"] == ("2 timestamp(s) outside 1990–2040; examples: "
                                        "1989-12-31 00:00:00+00:00, 2041-01-01 00:00:00+00:00")
    assert by_col["sparse"]["iqr"]["fence_high"] == format_number(
        (lambda q: q[0.75] + 3.0 * (q[0.75] - q[0.25]))(df["sparse"].dropna().quantile([0.25, 0.75])))
    assert by_col["sparse"]["zscore"]["threshold"] == 2.0
    assert "tiny" not in by_col                                        # evaluated, nothing flagged
    assert result.message == "Outliers report written"
    assert result.report_path.parent == (tmp_path / "ol_reports").resolve()
    assert re.fullmatch(r"outliers_report_\d{8}_\d{6}\.md", result.report_path.name)
    text = report_text(result)
    assert "both (excluded)" in text
    assert "too few non-null values" not in text
    assert f"- **CSV:** `{(tmp_path / 'data.csv').resolve()}`" in text
    assert "- **IQR multiplier:** 3.0 (fences: Q1 − 3.0×IQR, Q3 + 3.0×IQR)" in text
    assert "- **Z-score threshold:** ±2.0" in text


def test_outliers_reports_dir_falls_back_to_the_dictionary_setting(tmp_path):
    config = minimal_config(tmp_path)
    config["data_dictionary"]["reports_dir"] = "dd_reports"
    result = ok(OutliersTask(), tmp_path, config, outlier_frame())
    assert result.report_path.parent == (tmp_path / "dd_reports").resolve()


def test_outliers_temporal_needs_min_non_null(tmp_path):
    df = pd.DataFrame({"when": ["1950-01-01"] * 5 + [None] * 25, "n": [1.0] * (N - 1) + [99.0]})
    result = ok(OutliersTask(), tmp_path, minimal_config(tmp_path), df)
    assert [f["column"] for f in result.raw_findings["outliers"]] == ["n"]   # the next column is still checked
    assert "when (too few non-null values: 5)" in report_text(result)


def test_outliers_suppression_contract(tmp_path):
    config = minimal_config(tmp_path)
    kb_path = tmp_path / "knowledge" / "learnings.json"
    df = outlier_frame()
    df["when2"] = df["when"]
    learn(kb_path, config, "when", "outlier_temporal", 2 / N)
    learn(kb_path, config, "both", "outlier", 1 / N)
    learn(kb_path, config, "when2", "outlier_temporal", 0.0, note=NOTE)  # 6.7% > 0 + 5 pts
    learn(kb_path, config, "iqr_only", "outlier", 0.0, note=NOTE, tolerance=0.01)  # 3.3% > 0 + 1 pt
    result = ok(OutliersTask(), tmp_path, config, df)
    raw = result.raw_findings
    assert raw["suppressed"] == [{"column": "when", "issue_type": "outlier_temporal"},
                                 {"column": "both", "issue_type": "outlier"}]
    by_col = {f["column"]: f for f in raw["outliers"]}
    assert list(by_col) == ["iqr_only", "z_only", "when2"]
    for col in ("when2", "iqr_only"):
        assert by_col[col]["prior_note"] == NOTE
        assert by_col[col]["previously_accepted"]["status"] == "worse"
    assert "prior_note" not in by_col["z_only"]
    assert result.findings["suppressed_by_learnings"] == 2
    assert result.findings["resurfaced_count"] == 2


# ── impossible_values ───────────────────────────────────────────────────────


def score_frame() -> pd.DataFrame:
    return pd.DataFrame({"score": [5] * 39 + [99], "qty": [1] * 36 + [-1] * 4})


SKIPPED_FIRST = [
    {"label": "weird", "type": "bogus", "column": "score"},
    {"label": "ghost", "column": "no_such_column", "max": 1},
    {"label": "passes", "column": "score", "min": 0, "max": 100},
]


def test_impossible_values_default_min_rate_reports_any_violation(tmp_path):
    rules = SKIPPED_FIRST + [{"column": "score", "max": 10}]
    config = minimal_config(tmp_path, impossible_values={"rules": rules})
    result = ok(ImpossibleValuesTask(), tmp_path, config, score_frame())
    [row] = result.raw_findings["impossible_values"]
    assert row["label"] == "unnamed"
    assert row["violation_rate"] == row["observed_value"] == 1 / 40
    assert result.findings == {"rules_evaluated": 4, "rules_with_violations": 1,
                               "suppressed_by_learnings": 0, "resurfaced_count": 0}
    text = report_text(result)
    assert "weird (unknown type: bogus)" in text
    assert "ghost (column not in CSV)" in text


def test_impossible_values_configured_min_rate(tmp_path):
    rules = [{"label": "score_range", "column": "score", "max": 10},       # 2.5%
             {"label": "qty_positive", "column": "qty", "min": 0}]          # 10%
    config = minimal_config(tmp_path, impossible_values={"rules": rules, "min_violation_rate": 0.05})
    raw = ok(ImpossibleValuesTask(), tmp_path, config, score_frame()).raw_findings
    assert [r["label"] for r in raw["impossible_values"]] == ["qty_positive"]


def test_impossible_values_suppression_contract(tmp_path):
    rules = [{"label": "score_range", "column": "score", "max": 10},
             {"label": "qty_positive", "column": "qty", "min": 0}]
    config = minimal_config(tmp_path, impossible_values={"rules": rules})
    kb_path = tmp_path / "knowledge" / "learnings.json"
    learn(kb_path, config, "score_range", "impossible_value", 1 / 40)
    learn(kb_path, config, "qty_positive", "impossible_value", 0.0, note=NOTE)   # 10% > 0 + 5 pts
    result = ok(ImpossibleValuesTask(), tmp_path, config, score_frame())
    raw = result.raw_findings
    assert raw["suppressed"] == [{"label": "score_range", "issue_type": "impossible_value"}]
    [row] = raw["impossible_values"]
    assert row["label"] == "qty_positive" and row["prior_note"] == NOTE
    assert row["observed_value"] == 0.1
    assert row["previously_accepted"]["status"] == "worse"
    assert result.findings["resurfaced_count"] == 1


# ── invalid_entries ─────────────────────────────────────────────────────────


def entries_frame() -> pd.DataFrame:
    return pd.DataFrame({
        "channel": ["Web"] * 36 + ["Fax"] * 4,                  # 10% off-enum
        "code": ["AB-1"] * 39 + ["bad"],                        # 2.5% off-pattern
        "note": ["ok"] * 30 + ["N/A"] * 10,                     # 25% placeholder
        "pad": ["x"] * 32 + [" x"] * 8,                         # 20% whitespace
        "note2": ["ok"] * 30 + ["TBD"] * 10,
        "pad2": ["x"] * 32 + ["x  y"] * 8,
    })


ENTRY_RULES = [
    {"label": "weird", "type": "bogus", "column": "channel"},
    {"label": "ghost", "allowed": ["a"], "column": "no_such_column"},
    {"label": "fine", "allowed": ["Web", "Fax"], "column": "channel"},
    {"label": "code_format", "pattern": r"^[A-Z]{2}-\d$", "column": "code"},
    {"label": "channel_enum", "allowed": ["Web", "Store"], "column": "channel"},
]


def test_invalid_entries_defaults(tmp_path):
    result = ok(InvalidEntriesTask(), tmp_path, minimal_config(tmp_path), entries_frame())
    found = [(f["rule_type"], f["label"]) for f in result.raw_findings["invalid_entries"]]
    assert found == [("placeholder", "note"), ("placeholder", "note2"),
                     ("whitespace", "pad"), ("whitespace", "pad2")]
    note = result.raw_findings["invalid_entries"][0]
    assert note["violation_rate"] == note["observed_value"] == 0.25
    assert note["denominator"] == 40 and note["sample_values"] == ["N/A"]
    assert result.findings == {"rules_evaluated": 0, "rule_violations": 0, "columns_with_placeholders": 2,
                               "columns_with_whitespace": 2, "suppressed_by_learnings": 0,
                               "resurfaced_count": 0}


def test_invalid_entries_rules_and_switches(tmp_path):
    config = minimal_config(tmp_path, invalid_entries={
        "rules": ENTRY_RULES, "check_placeholders": False, "check_whitespace": False})
    result = ok(InvalidEntriesTask(), tmp_path, config, entries_frame())
    rows = result.raw_findings["invalid_entries"]
    assert [r["label"] for r in rows] == ["code_format", "channel_enum"]
    assert [r["violation_rate"] for r in rows] == [1 / 40, 0.1]
    assert all(r["observed_value"] == r["violation_rate"] for r in rows)
    text = report_text(result)
    assert "weird (unknown type: bogus)" in text and "ghost (column not in CSV)" in text


def test_invalid_entries_min_rate_is_inclusive(tmp_path):
    config = minimal_config(tmp_path, invalid_entries={"rules": ENTRY_RULES, "min_violation_rate": 0.1})
    rows = ok(InvalidEntriesTask(), tmp_path, config, entries_frame()).raw_findings["invalid_entries"]
    assert [r["label"] for r in rows] == ["channel_enum", "note", "note2", "pad", "pad2"]


def test_invalid_entries_suppression_contract(tmp_path):
    config = minimal_config(tmp_path, invalid_entries={"rules": ENTRY_RULES})
    kb_path = tmp_path / "knowledge" / "learnings.json"
    learn(kb_path, config, "code_format", "invalid_entry", 1 / 40)
    learn(kb_path, config, "note", "placeholder_value", 0.25)
    learn(kb_path, config, "pad", "whitespace_anomaly", 0.2)
    learn(kb_path, config, "channel_enum", "invalid_entry", 0.0, note=NOTE)
    learn(kb_path, config, "note2", "placeholder_value", 0.0, note=NOTE)
    learn(kb_path, config, "pad2", "whitespace_anomaly", 0.0, note=NOTE)
    result = ok(InvalidEntriesTask(), tmp_path, config, entries_frame())
    raw = result.raw_findings
    assert raw["suppressed"] == [{"label": "code_format", "issue_type": "invalid_entry"},
                                 {"column": "note", "issue_type": "placeholder_value"},
                                 {"column": "pad", "issue_type": "whitespace_anomaly"}]
    rows = raw["invalid_entries"]
    assert [r["label"] for r in rows] == ["channel_enum", "note2", "pad2"]
    for row in rows:
        assert row["prior_note"] == NOTE
        assert row["previously_accepted"]["status"] == "worse"
    assert result.findings["suppressed_by_learnings"] == 3
    assert result.findings["resurfaced_count"] == 3


# ── categorical_cleaning ────────────────────────────────────────────────────

ROWS = 200


def categorical_frame() -> pd.DataFrame:
    fifty = [f"v{i:02d}" for i in range(49)] + ["V00"]               # 50 distinct, one case variant
    return pd.DataFrame({
        "blank": [None] * ROWS,
        "num": range(ROWS),
        "one": ["same"] * ROWS,
        "wide": [f"w{i % 51}" for i in range(ROWS)],                 # 51 distinct
        "fifty": [fifty[i % 50] for i in range(ROWS)],
        "cat": ["Electronics"] * 120 + ["Electronic"] * 77 + ["Toys"] * 2 + ["Garden"],
    })


def test_categorical_defaults(tmp_path):
    result = ok(CategoricalCleaningTask(), tmp_path, minimal_config(tmp_path), categorical_frame())
    by_col = {f["column"]: f for f in result.raw_findings["categorical_findings"]}
    assert list(by_col) == ["fifty", "cat"]
    fifty = by_col["fifty"]
    assert fifty["distinct_values"] == 50
    assert fifty["case_variant_groups"] == [{"canonical": "v00", "variants": ["v00", "V00"],
                                             "total_count": 8}]
    cat = by_col["cat"]
    assert [(p["a"], p["b"]) for p in cat["fuzzy_pairs"]] == [("Electronics", "Electronic")]
    assert cat["low_frequency"] == [{"value": "Garden", "count": 1, "rate": 1 / ROWS}]   # 1% is not < 1%
    assert cat["observed_value"] == 2
    assert (cat["has_case_variants"], cat["has_fuzzy_pairs"], cat["has_low_frequency"]) == (False, True, True)
    assert cat["value_counts"] == {"Electronics": 120, "Electronic": 77, "Toys": 2, "Garden": 1}
    assert result.findings == {"columns_analysed": 2, "columns_with_case_variants": 1,
                               "columns_with_fuzzy_pairs": 1, "semantic_pairs": 0,
                               "dismissed_lookalike_pairs": 0, "columns_with_low_frequency": 1,
                               "suppressed_by_learnings": 0, "resurfaced_count": 0}
    assert cat["fuzzy_pairs"][0]["match"] == "string"
    assert cat["fuzzy_pairs"][0]["reason"] == "singular and plural"
    assert "wide (cardinality 51 > max 50)" in report_text(result)


def test_categorical_semantic_matching_off(tmp_path):
    config = minimal_config(tmp_path, categorical_cleaning={
        "similarity_threshold": 0.99, "semantic_matching": False})
    result = ok(CategoricalCleaningTask(), tmp_path, config, categorical_frame())
    cat = {f["column"]: f for f in result.raw_findings["categorical_findings"]}["cat"]
    assert cat["fuzzy_pairs"] == [] and cat["dismissed_pairs"] == []
    assert "**Semantic matching:** off" in report_text(result)


def test_categorical_configured(tmp_path):
    config = minimal_config(tmp_path, categorical_cleaning={
        "max_cardinality": 60, "similarity_threshold": 0.99, "low_frequency_threshold": 0.02,
        "columns_exclude": ["FIFTY"]})
    result = ok(CategoricalCleaningTask(), tmp_path, config, categorical_frame())
    by_col = {f["column"]: f for f in result.raw_findings["categorical_findings"]}
    assert list(by_col) == ["wide", "cat"]               # wide is now evaluated: rare values at 2%
    assert by_col["wide"]["low_frequency"] and not by_col["wide"]["fuzzy_pairs"]
    # Below the 0.99 threshold, the semantic matcher still finds singular / plural.
    assert [(p["a"], p["b"], p["match"], p["reason"]) for p in by_col["cat"]["fuzzy_pairs"]] == [
        ("Electronics", "Electronic", "semantic", "singular and plural")]
    assert [r["value"] for r in by_col["cat"]["low_frequency"]] == ["Garden", "Toys"]
    text = report_text(result)
    assert "fifty (excluded)" in text
    assert "> max 60)" not in text


def test_categorical_include_list(tmp_path):
    config = minimal_config(tmp_path, categorical_cleaning={"columns_include": ["CAT"]})
    result = ok(CategoricalCleaningTask(), tmp_path, config, categorical_frame())
    assert [f["column"] for f in result.raw_findings["categorical_findings"]] == ["cat"]


def test_categorical_suppression_contract(tmp_path):
    config = minimal_config(tmp_path)
    kb_path = tmp_path / "knowledge" / "learnings.json"
    df = categorical_frame()
    df["cat2"] = ["Books"] * 100 + ["books"] * 50 + ["Book"] * 47 + ["Pens", "Ink", "Paper"]
    learn(kb_path, config, "fifty", "categorical_cleaning", 1)
    learn(kb_path, config, "cat2", "categorical_cleaning", 1, note=NOTE)     # 4 issues > 1 + 2
    result = ok(CategoricalCleaningTask(), tmp_path, config, df)
    raw = result.raw_findings
    assert raw["suppressed"] == [{"column": "fifty", "issue_type": "categorical_cleaning"}]
    by_col = {f["column"]: f for f in raw["categorical_findings"]}
    assert list(by_col) == ["cat", "cat2"]
    assert by_col["cat2"]["observed_value"] == 4         # Books/books + 3 rare values
    assert by_col["cat2"]["prior_note"] == NOTE
    assert by_col["cat2"]["previously_accepted"]["status"] == "worse"
    assert "prior_note" not in by_col["cat"]
    assert result.findings["columns_analysed"] == 3
    assert result.findings["resurfaced_count"] == 1


# ── data_dictionary ─────────────────────────────────────────────────────────

DICTIONARY = """\
| Variable | Definition | Data Type |
| --- | --- | --- |
| Amount | Order amount | Integer/Number |
| qty | Units | Integer/Number |
| blob | Raw payload | Binary |
| blob2 | Raw payload | Binary |
| legacy | Retired | String/Text |
| legacy2 | Retired | String/Text |
"""


def dictionary_frame() -> pd.DataFrame:
    return pd.DataFrame({
        "extra": ["a"] * 40, "extra2": ["a"] * 40,
        "amount": ["1"] * 39 + ["x"],               # 2.5% non-integer: within the default 5%
        "qty": ["1"] * 36 + ["x"] * 4,              # 10%
        "blob": ["b"] * 40, "blob2": ["b"] * 40,
    })


def dictionary_config(tmp_path: Path, **dd: Any) -> dict[str, Any]:
    config = minimal_config(tmp_path)
    (tmp_path / "dictionary.md").write_text(DICTIONARY, encoding="utf-8")
    dictionary_frame().to_csv(tmp_path / "data.csv", index=False)
    config["data_dictionary"].update(dd)
    return config


def test_data_dictionary_defaults(tmp_path):
    result = ok(DataDictionaryTask(), tmp_path, dictionary_config(tmp_path), dictionary_frame())
    raw = result.raw_findings
    assert raw["missing_defs"] == ["extra", "extra2"]                # "amount" matches "Amount"
    assert raw["extra_dict_vars"] == ["legacy", "legacy2"]
    rows = {r["column"]: r for r in raw["inconsistencies"]}
    assert list(rows) == ["qty", "blob", "blob2"]
    assert rows["qty"]["observed_value"] == 0.1 and rows["qty"]["category"] == "integer"
    assert rows["blob"]["ok"] is None and rows["blob"]["category"] is None
    assert rows["blob"]["expected_type"] == "Binary"
    assert raw["dict_variables"] == ["Amount", "qty", "blob", "blob2", "legacy", "legacy2"]
    assert raw["csv_columns"] == list(dictionary_frame().columns)


def test_data_dictionary_configured(tmp_path):
    config = dictionary_config(tmp_path, case_insensitive_column_match=False, inconsistency_threshold=0.2)
    raw = ok(DataDictionaryTask(), tmp_path, config, dictionary_frame()).raw_findings
    assert "amount" in raw["missing_defs"] and "Amount" in raw["extra_dict_vars"]
    assert [r["column"] for r in raw["inconsistencies"]] == ["blob", "blob2"]   # 10% within 0.2


def test_data_dictionary_suppression_contract(tmp_path):
    config = dictionary_config(tmp_path)
    kb_path = tmp_path / "knowledge" / "learnings.json"
    learn(kb_path, config, "extra", "missing_definition", None)
    learn(kb_path, config, "legacy", "dictionary_only", None)
    learn(kb_path, config, "blob", "unmappable_type", None)
    learn(kb_path, config, "blob2", "unmappable_type", None)  # suppressed too: no size
    learn(kb_path, config, "qty", "type_mismatch", 0.0, note=NOTE)   # 10% > 0 + 5 pts
    result = ok(DataDictionaryTask(), tmp_path, config, dictionary_frame())
    raw = result.raw_findings
    assert raw["missing_defs"] == ["extra2"]
    assert raw["extra_dict_vars"] == ["legacy2"]
    [row] = raw["inconsistencies"]
    assert row["column"] == "qty"
    assert row["previously_accepted"]["status"] == "worse"
    assert row["notes"].startswith("**⚠ Previously accepted, now worse: accepted at 0.0%")
    assert row["notes"].endswith(f" [Prior note: {NOTE}]")
    assert result.findings["suppressed_by_learnings_count"] == 4
    assert result.findings["resurfaced_count"] == 1


def test_data_dictionary_unmappable_type_carries_the_note(tmp_path):
    config = dictionary_config(tmp_path)
    KnowledgeBase.from_config(tmp_path / "knowledge" / "learnings.json", config).add_learning(
        column_name="blob", issue_type="unmappable_type", expected_type="—", detail="test",
        resolution="confirmed_issue", note=NOTE)
    raw = ok(DataDictionaryTask(), tmp_path, config, dictionary_frame()).raw_findings
    blob = next(r for r in raw["inconsistencies"] if r["column"] == "blob")
    assert blob["notes"] == ("Could not map dictionary Data Type to boolean/integer/timestamp/string"
                             f" [Prior note: {NOTE}]")


# ── data_types ──────────────────────────────────────────────────────────────


def test_data_types_defaults_and_counts(tmp_path):
    df = pd.DataFrame({
        "id": [f"id-{i}" for i in range(100)],
        "seven": [f"s{i % 7}" for i in range(100)],
        "n": range(100),
        "m": [i * 2 for i in range(100)],
    })
    result = ok(DataTypesTask(), tmp_path, minimal_config(tmp_path), df)
    profiles = {p["column"]: p for p in result.raw_findings["profiles"]}
    assert len(profiles["seven"]["sample_values"]) == 5
    counts = result.raw_findings["type_counts"]
    assert counts == {"identifier": 3, "categorical": 1}
    assert result.findings == {"columns_profiled": 4, **{f"semantic_{k}": v for k, v in counts.items()}}


def test_data_types_configured_sample_count(tmp_path):
    df = pd.DataFrame({"seven": [f"s{i % 7}" for i in range(100)]})
    config = minimal_config(tmp_path, data_types={"sample_values_count": 2})
    [profile] = ok(DataTypesTask(), tmp_path, config, df).raw_findings["profiles"]
    assert profile["sample_values"] == ["s0", "s1"]


def test_data_types_configured_thresholds_and_report(tmp_path):
    """Each data_types setting is read under its own name and reaches the report."""
    df = pd.DataFrame({"n": [i % 8 for i in range(40)],             # 8 distinct
                       "u": [f"u{i}" for i in range(39)] + [None]})  # 39 of 40 unique
    config = minimal_config(tmp_path, data_types={
        "categorical_cardinality_max": 8, "uniqueness_id_threshold": 0.975,
        "reports_dir": "dt_reports"})
    config["data_dictionary"]["reports_dir"] = "dd_reports"
    result = ok(DataTypesTask(), tmp_path, config, df)
    assert result.message == "Data types report written"
    profiles = {p["column"]: p for p in result.raw_findings["profiles"]}
    assert profiles["n"]["semantic_type"] == "categorical"       # 8 distinct, max 8
    assert profiles["u"]["semantic_type"] == "identifier"        # 39/40 = 97.5% >= 97.5%
    assert profiles["u"]["null_rate"] == 1 / 40                  # rates use the row count
    assert result.report_path.parent == (tmp_path / "dt_reports").resolve()
    assert re.fullmatch(r"data_types_report_\d{8}_\d{6}\.md", result.report_path.name)
    text = result.report_path.read_text(encoding="utf-8")
    assert f"- **CSV:** `{(tmp_path / 'data.csv').resolve()}`" in text
    assert "- **Categorical cardinality max:** 8" in text
    assert "- **Identifier uniqueness threshold:** 98%" in text
    assert "| 97.5% | 2.5% |" in text


def test_data_types_categorical_max_setting_is_used(tmp_path):
    """categorical_cardinality_max 3 turns a 5-value column from categorical into integer."""
    df = pd.DataFrame({"n": [i % 5 for i in range(40)]})
    config = minimal_config(tmp_path, data_types={"categorical_cardinality_max": 3})
    [profile] = ok(DataTypesTask(), tmp_path, config, df).raw_findings["profiles"]
    assert profile["semantic_type"] == "integer"


def test_data_types_reports_dir_falls_back_to_the_dictionary_setting(tmp_path):
    config = minimal_config(tmp_path)
    config["data_dictionary"]["reports_dir"] = "dd_reports"
    result = ok(DataTypesTask(), tmp_path, config, SMALL)
    assert result.report_path.parent == (tmp_path / "dd_reports").resolve()


@pytest.mark.parametrize("task, section, rule", [
    (ImpossibleValuesTask, "impossible_values", {"column": "score", "max": 10}),
    (InvalidEntriesTask, "invalid_entries", {"column": "score", "allowed": [5]}),
])
def test_a_rule_without_a_label_is_reported_as_unnamed(tmp_path, task, section, rule):
    """Both tasks fall back to "unnamed"; building the finding used to raise
    KeyError: 'label' and fail the whole task."""
    result = ok(task(), tmp_path, minimal_config(tmp_path, **{section: {"rules": [rule]}}), SMALL)
    [row] = result.raw_findings[section]
    assert row["label"] == "unnamed"


# ── Shared helpers ──────────────────────────────────────────────────────────


def test_skipped_section_lists_each_reason():
    from agent.tasks.base_task import skipped_section

    assert skipped_section([]) == []
    assert skipped_section(["a (excluded)", "b (too few non-null values: 3)"]) == [
        "## Skipped", "", "- a (excluded)", "- b (too few non-null values: 3)", ""]


@pytest.mark.parametrize("value, text", [
    (1e15 - 1, "999999999999999"),          # last whole number written out
    (1e15, "1e+15"),                        # scientific from 1e15 inclusive
    (-1e15, "-1e+15"),
    (1.23456, "1.2346"),                    # four decimals
    (2.0, "2"),
])
def test_format_number_boundaries(value, text):
    assert format_number(value) == text


def test_to_utc_datetime_converts_datetime_columns_to_utc():
    from agent.tasks.dtypes import to_utc_datetime

    out = to_utc_datetime(pd.Series(pd.to_datetime(["2024-01-01 10:00", None])))
    assert str(out.dt.tz) == "UTC"
    assert out.iloc[0] == pd.Timestamp("2024-01-01 10:00", tz="UTC")
    assert out.isna().iloc[1]


def test_to_utc_datetime_falls_back_when_format_mixed_is_unsupported(monkeypatch):
    """Older pandas rejects format="mixed"; the fallback still coerces to UTC."""
    from agent.tasks import dtypes

    real = pd.to_datetime

    def old_pandas(arg, *args, **kwargs):
        if kwargs.get("format") == "mixed":
            raise ValueError("format='mixed' not supported")
        return real(arg, *args, **kwargs)

    monkeypatch.setattr(dtypes.pd, "to_datetime", old_pandas)
    out = dtypes.to_utc_datetime(pd.Series(["2024-01-01T10:00:00+02:00", "nonsense", None]))
    assert out.iloc[0] == pd.Timestamp("2024-01-01 08:00", tz="UTC")
    assert out.isna().iloc[1] and out.isna().iloc[2]
