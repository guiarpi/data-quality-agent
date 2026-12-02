"""Precision: a clean, correct dataset must produce no findings.

Recall (ci/check_recall.py) shows the agent finds planted defects; this shows
it does not invent them. Every count below must be zero.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.fixtures import CLEAN_DICTIONARY, CLEAN_RULES, clean_dataset
from tests.helpers import run_all

# Finding counts that must be zero on clean data, per task summary.
ZERO_FINDINGS = {
    "data_dictionary": ["missing_definition_count", "dictionary_only_count", "inconsistency_count"],
    "missing_values": ["always_null_count", "high_null_count"],
    "impossible_values": ["rules_with_violations"],
    "invalid_entries": ["rule_violations", "columns_with_placeholders", "columns_with_whitespace"],
    "outliers": ["numeric_columns_with_outliers", "timestamp_columns_with_temporal_outliers"],
    "categorical_cleaning": ["columns_with_case_variants", "columns_with_fuzzy_pairs",
                             "columns_with_low_frequency"],
    "duplicate_rows": ["exact_duplicate_rows", "near_duplicate_rows", "key_rules_with_duplicates"],
}

# order_id is a surrogate key: unique, and left out of the row comparisons.
CLEAN_DUPLICATES = {"ignore_columns": ["order_id"],
                    "keys": [{"label": "order_id_unique", "columns": ["order_id"]}]}


@pytest.fixture
def clean(env) -> tuple[Path, Path]:
    csv_path = env["tmp"] / "clean.csv"
    dict_path = env["tmp"] / "clean_dictionary.md"
    clean_dataset().to_csv(csv_path, index=False)
    dict_path.write_text(CLEAN_DICTIONARY, encoding="utf-8")
    return csv_path, dict_path


@pytest.mark.parametrize("method", ["random", "head", "stratified"])
def test_clean_data_produces_no_findings(env, clean, method):
    extra = {"stratify_by": "created_at"} if method == "stratified" else {}
    env["config"]["duplicate_rows"] = {**env["config"]["duplicate_rows"], **CLEAN_DUPLICATES}
    results = run_all(env, *clean, rules=CLEAN_RULES, method=method, **extra)
    false_alarms = {
        f"{task}.{key}": results[task].findings[key]
        for task, keys in ZERO_FINDINGS.items()
        for key in keys
        if results[task].findings[key] != 0
    }
    assert not false_alarms, f"clean data produced findings: {false_alarms}"


def test_clean_data_rules_were_actually_evaluated(env, clean):
    """Zero findings only means something if the rules ran."""
    results = run_all(env, *clean, rules=CLEAN_RULES)
    assert results["impossible_values"].findings["rules_evaluated"] == 4
    assert results["invalid_entries"].findings["rules_evaluated"] == 2
    # rules_evaluated counts configured rules; a rule whose column is missing
    # is skipped silently, so check the reports list none as skipped.
    for task in ("impossible_values", "invalid_entries"):
        text = Path(results[task].report_path).read_text(encoding="utf-8")
        assert "| Rules skipped (column absent or unknown type) | 0 |" in text, task
    assert results["data_types"].findings["columns_profiled"] == 8
