"""Dashboard cards must read the keys tasks actually produce.

A card that reads a key the task never sets shows 0 and turns green while the
report underneath lists issues. These tests feed real task output to the cards.
"""
from __future__ import annotations

import pandas as pd

from agent.report.html_report import _card_metrics
from agent.tasks.categorical_cleaning import CategoricalCleaningTask
from agent.tasks.data_dictionary import DataDictionaryTask
from agent.tasks.data_types import DataTypesTask
from agent.tasks.impossible_values import ImpossibleValuesTask
from agent.tasks.invalid_entries import InvalidEntriesTask
from agent.tasks.missing_values import MissingValuesTask
from agent.tasks.outliers import OutliersTask
from tests.helpers import accept, run
from tests.test_suppression_end_to_end import amounts, with_nulls


def test_missing_values_card_counts_real_findings(env):
    result = run(MissingValuesTask(), env, with_nulls(15))
    metrics, status = _card_metrics("missing_values", result.findings, result.ok)
    assert dict(metrics)["high null"] == 1
    assert status == "warn"


def test_data_dictionary_card_counts_real_findings(env):
    df = amounts(10).assign(undocumented=1)
    result = run(DataDictionaryTask(), env, df)
    metrics, status = _card_metrics("data_dictionary", result.findings, result.ok)
    assert dict(metrics)["missing defs"] == 1
    assert dict(metrics)["type issues"] == 1
    assert status == "warn"


def test_card_shows_findings_that_got_worse(env):
    accept(env, "notes", "high_null", 0.55)
    result = run(MissingValuesTask(), env, with_nulls(16))   # 80%
    metrics, status = _card_metrics("missing_values", result.findings, result.ok)
    assert dict(metrics)["now worse"] == 1
    assert status == "warn"


TASKS = {
    "data_dictionary": DataDictionaryTask,
    "missing_values": MissingValuesTask,
    "data_types": DataTypesTask,
    "impossible_values": ImpossibleValuesTask,
    "invalid_entries": InvalidEntriesTask,
    "outliers": OutliersTask,
    "categorical_cleaning": CategoricalCleaningTask,
}


def test_every_card_metric_reads_a_real_summary_key(env):
    """Run each real task, set every key of its actual summary to a sentinel,
    and check no card metric falls back to 0 — i.e. reads a key that exists."""
    env["config"].update({
        "data_types": {"reports_dir": env["config"]["missing_values"]["reports_dir"]},
        "invalid_entries": {**env["config"]["missing_values"], "rules": []},
        "outliers": {**env["config"]["missing_values"], "min_non_null_rows": 5},
    })
    df = pd.DataFrame({
        "amount": ["12"] * 20,
        "notes": [None] * 15 + ["x"] * 5,
        "score": list(range(20)),
        "channel": ["Email", "email"] * 10,
    })
    for name, cls in TASKS.items():
        result = run(cls(), env, df)
        sentinel = {key: 7 for key in result.findings}
        metrics, _ = _card_metrics(name, sentinel, True)
        zeros = [label for label, value in metrics if value == 0]
        assert not zeros, f"{name} card reads keys its summary lacks: {zeros}"
