"""Dashboard cards must read the keys tasks actually produce.

A card that reads a key the task never sets shows 0 and turns green while the
report underneath lists issues. These tests feed real task output to the cards.
"""
from __future__ import annotations

import pandas as pd

from agent.report.html_report import _card_metrics
from agent.tasks.data_dictionary import DataDictionaryTask
from agent.tasks.missing_values import MissingValuesTask
from tests.test_suppression_end_to_end import accept, amounts, env, run, with_nulls  # noqa: F401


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


def test_card_keys_exist_in_every_task_summary():
    """Every key a card reads must be one the task emits (CI-config run)."""
    import inspect
    import re

    import agent.report.html_report as html

    source = inspect.getsource(html._card_metrics)
    keys = set(re.findall(r'f\.get\("(\w+)"', source))
    emitted = set()
    for mod in ("data_dictionary", "missing_values", "data_types", "impossible_values",
                "invalid_entries", "outliers", "categorical_cleaning"):
        text = inspect.getsource(__import__(f"agent.tasks.{mod}", fromlist=["_"]))
        emitted |= set(re.findall(r'"(\w+)":', text))
    missing = sorted(keys - emitted)
    assert not missing, f"cards read keys no task emits: {missing}"
