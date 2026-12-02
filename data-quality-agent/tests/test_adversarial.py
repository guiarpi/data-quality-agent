"""Hostile inputs must never crash the agent, and known defects in them must
still be found. Covers the two crashes found before release (mixed UTC offsets
breaking .dt, int() on infinity) and the one this suite found (data_types
formatting infinity)."""
from __future__ import annotations

import contextlib
import io
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from agent.tasks.base_task import RunContext
from agent.tasks.data_types import DataTypesTask
from agent.tasks.dtypes import format_number
from tests.fixtures import write_adversarial
from tests.helpers import run_all


@pytest.fixture
def adversarial(env):
    return write_adversarial(env["tmp"])


@pytest.mark.parametrize("sampling", [
    {"method": "random"},
    {"method": "head"},
    {"method": "stratified", "stratify_by": "event_at"},   # includes an unparseable date
    {"method": "stratified", "stratify_by": "label", "stratify_unit": "value"},
])
def test_every_task_survives_hostile_input(env, adversarial, sampling):
    run_all(env, *adversarial, **sampling)   # run_all asserts every task is ok


def test_hostile_input_defects_are_still_found(env, adversarial):
    r = run_all(env, *adversarial)
    assert r["missing_values"].raw_findings["always_null"] == ["all_null"]

    invalid = {(f["column"], f["rule_type"]): f for f in r["invalid_entries"].raw_findings["invalid_entries"]}
    assert set(invalid[("note", "placeholder")]["sample_values"]) == {"N/A", "Unspecified", "TBD"}
    assert invalid[("amount", "placeholder")]["sample_values"] == ["0", "nan"]
    assert invalid[("note", "whitespace")]["violation_count"] == 2

    outliers = {(f["column"], f["check_type"]): f for f in r["outliers"].raw_findings["outliers"]}
    assert outliers[("event_at", "temporal")]["violation_count"] == 2       # 1970 and 2099
    extreme = outliers[("extreme", "numeric")]
    assert "Infinity" in extreme["sample_values"] and "-Infinity" in extreme["sample_values"]
    assert all(len(v) < 20 for v in extreme["sample_values"]), "1e308 must not print 309 digits"

    variants = {f["column"]: f["case_variant_groups"] for f in r["categorical_cleaning"].raw_findings["categorical_findings"]}
    assert ["ÜBER", "über"] in [sorted(g["variants"]) for g in variants["label"]]

    types = {p["column"]: p["semantic_type"] for p in r["data_types"].raw_findings["profiles"]}
    assert types["event_at"] == "timestamp" and types["all_null"] == "unknown"


def test_hostile_input_raises_no_warnings(env, adversarial):
    with _no_warnings():
        run_all(env, *adversarial)


@contextlib.contextmanager
def _no_warnings():
    import warnings
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        yield
    messages = [f"{w.category.__name__}: {w.message}" for w in caught]
    assert not messages, messages


# ── Regressions for specific crashes ────────────────────────────────────────


@pytest.mark.parametrize("value, text", [
    (float("inf"), "Infinity"), (float("-inf"), "-Infinity"), (float("nan"), "NaN"),
    (1e308, "1e+308"), (3.0, "3"), (2.25, "2.25"), (7, "7"), (True, "True"), ("x", "x"),
])
def test_format_number_never_calls_int_on_non_finite(value, text):
    assert format_number(value) == text


def test_data_types_survives_infinity_in_a_decimal_column(tmp_path):
    """Crashed with OverflowError before P1.1: _fmt called int(inf)."""
    df = pd.DataFrame({"x": [float(i % 25) + 0.5 for i in range(100)] + [np.inf, -np.inf]})
    ctx = RunContext(base_dir=tmp_path, sample_df=df, config={
        "data_dictionary": {"csv_path": "x.csv"}, "data_types": {"reports_dir": str(tmp_path)}})
    with contextlib.redirect_stdout(io.StringIO()), _no_warnings():
        result = DataTypesTask().run(ctx)
    [profile] = result.raw_findings["profiles"]
    assert profile["semantic_type"] == "decimal"
    assert (profile["min"], profile["max"]) == ("-Infinity", "Infinity")


def test_mixed_utc_offsets_parse_as_timestamps(env, adversarial):
    """Without utc=True, mixed offsets give object dtype and .dt crashes."""
    r = run_all(env, *adversarial)
    temporal = [f for f in r["outliers"].raw_findings["outliers"] if f["check_type"] == "temporal"]
    assert temporal and temporal[0]["column"] == "event_at"
