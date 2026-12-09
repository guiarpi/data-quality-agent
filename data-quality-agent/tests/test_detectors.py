"""Unit tests for each task's detection logic: every branch and boundary.

A failure here names the function that broke, where an end-to-end failure
only says that something did.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from agent.tasks import categorical_cleaning as cc
from agent.tasks import data_types as dt
from agent.tasks import data_dictionary as dd
from agent.tasks import impossible_values as iv
from agent.tasks import invalid_entries as ie
from agent.tasks import outliers as ol
from agent.tasks.categorical_cleaning import CategoricalCleaningTask
from agent.tasks.data_dictionary import DataDictionaryTask
from agent.tasks.data_types import _infer_semantic_type
from agent.tasks.impossible_values import ImpossibleValuesTask
from agent.tasks.invalid_entries import InvalidEntriesTask
from agent.tasks.missing_values import MissingValuesTask
from agent.tasks.outliers import OutliersTask
from tests.helpers import run


def configure(env, section: str, **settings) -> None:
    env["config"][section] = {**env["config"].get(section, {}), **settings}


# ═══ data_dictionary ════════════════════════════════════════════════════════


def write_dictionary(env, rows: list[tuple[str, str]]) -> None:
    lines = ["| Variable | Definition | Data Type |", "| --- | --- | --- |"]
    lines += [f"| {name} | Something | {dtype} |" for name, dtype in rows]
    Path(env["config"]["data_dictionary"]["dictionary_path"]).write_text("\n".join(lines) + "\n")


def test_parse_dictionary_skips_header_and_separator(tmp_path):
    path = tmp_path / "d.md"
    path.write_text("# Title\n\n| Variable | Definition | Data Type |\n| --- | --- | --- |\n"
                    "| **amount** | Total | Integer |\n| note | Text, free | String |\n")
    entries = dd.parse_markdown_dictionary(path)
    assert set(entries) == {"amount", "note"}
    assert entries["amount"]["data_type"] == "Integer"


def test_coverage_gaps_in_both_directions(env):
    write_dictionary(env, [("kept", "String"), ("dict_only", "String")])
    r = run(DataDictionaryTask(), env, pd.DataFrame({"kept": ["a"], "csv_only": ["b"]}))
    assert r.raw_findings["missing_defs"] == ["csv_only"]
    assert r.raw_findings["extra_dict_vars"] == ["dict_only"]


@pytest.mark.parametrize("case_insensitive, expected_missing", [(True, []), (False, ["AMOUNT"])])
def test_case_insensitive_column_match(env, case_insensitive, expected_missing):
    write_dictionary(env, [("amount", "Integer")])
    configure(env, "data_dictionary", case_insensitive_column_match=case_insensitive)
    r = run(DataDictionaryTask(), env, pd.DataFrame({"AMOUNT": [1, 2]}))
    assert r.raw_findings["missing_defs"] == expected_missing


def test_unmappable_dictionary_type_is_reported(env):
    write_dictionary(env, [("blob", "Geometry")])
    r = run(DataDictionaryTask(), env, pd.DataFrame({"blob": ["POINT(1 2)"]}))
    [row] = r.raw_findings["inconsistencies"]
    assert row["category"] is None


@pytest.mark.parametrize("check, values, ok, rate", [
    (dd._check_boolean, ["true", "False", "1", "0", "yes"], True, 0.0),
    (dd._check_boolean, ["true", "maybe", "false", "perhaps"], False, 0.5),
    (dd._check_integer, [1, 2, 3], True, 0.0),
    (dd._check_integer, [1.0, 2.0, 3.0], True, 0.0),
    (dd._check_integer, [1.5, 2.5, 3.0, 4.0], False, 0.5),
    (dd._check_integer, ["12", "x", "14", "15"], False, 0.25),
    (dd._check_timestamp, ["2024-01-01", "2024-02-03 10:00:00+02:00"], True, 0.0),
    (dd._check_timestamp, ["2024-01-01", "not a date"], False, 0.5),
    (dd._check_string, ["anything", "goes"], True, 0.0),
])
def test_type_checks(check, values, ok, rate):
    args = (pd.Series(values),) if check is dd._check_string else (pd.Series(values), 0.05)
    got_ok, _, got_rate = check(*args)
    assert got_ok is ok
    assert got_rate == pytest.approx(rate)


def test_type_checks_accept_all_null_columns():
    for check in (dd._check_boolean, dd._check_integer, dd._check_timestamp):
        assert check(pd.Series([None, None]), 0.05)[0] is True


def test_inconsistency_threshold_boundary():
    four_bad_in_hundred = pd.Series(["x"] * 4 + ["1"] * 96)
    assert dd._check_integer(four_bad_in_hundred, 0.05)[0] is True     # 4% < 5%
    assert dd._check_integer(four_bad_in_hundred, 0.04)[0] is False    # 4% >= 4%


# ═══ missing_values ═════════════════════════════════════════════════════════


def test_null_rate_maths_and_thresholds(env):
    df = pd.DataFrame({
        "half": [None] * 5 + ["x"] * 5,         # 0.5 — exactly at the threshold
        "below": [None] * 4 + ["x"] * 6,        # 0.4
        "always": [None] * 10,
        "full": ["x"] * 10,
    })
    r = run(MissingValuesTask(), env, df)
    rates = {p["column"]: p["null_rate"] for p in r.raw_findings["null_profile"]}
    assert rates == {"half": 0.5, "below": 0.4, "always": 1.0, "full": 0.0}
    assert [h["column"] for h in r.raw_findings["high_null"]] == ["half"]   # >= threshold
    assert r.raw_findings["always_null"] == ["always"]                      # not also high-null


# ═══ data_types: every branch of _infer_semantic_type ═══════════════════════


def infer(values, dtype=None):
    return _infer_semantic_type(pd.Series(values, dtype=dtype), categorical_max=5, id_threshold=0.99)


@pytest.mark.parametrize("values, dtype, expected", [
    ([None, None], "float64", "unknown"),
    (pd.date_range("2024-01-01", periods=3), None, "timestamp"),
    (list(range(100)), None, "identifier"),
    ([0, 1, 0, 1, 1], None, "boolean_like"),
    ([1, 2, 3, 1, 2, 3], None, "categorical"),
    ([i % 10 for i in range(100)], None, "integer"),
    ([float(i % 10) for i in range(100)], None, "integer"),           # whole-number floats
    ([i % 10 + 0.5 for i in range(100)], None, "decimal"),
    ([None, None], object, "unknown"),
    (["2024-01-01", "2024-02-01", "2024-03-01"], None, "timestamp"),
    ([f"ID-{i}" for i in range(100)], None, "identifier"),
    (["yes", "no", "yes"], None, "boolean_like"),
    (["a", "b", "c", "a"], None, "categorical"),
    ([str(i % 10) for i in range(100)], None, "integer"),             # numeric strings
    ([f"{i % 10}.5" for i in range(100)], None, "decimal"),
    ([f"word{i % 10} text" for i in range(100)], None, "free_text"),
])
def test_infer_semantic_type_branches(values, dtype, expected):
    assert infer(values, dtype) == expected


def test_date_strings_are_timestamps_before_identifier():
    unique_dates = pd.date_range("2024-01-01", periods=100).strftime("%Y-%m-%d").tolist()
    assert infer(unique_dates) == "timestamp"


def infer_with(values, *, categorical_max=5, id_threshold=0.99, dtype=None):
    return _infer_semantic_type(pd.Series(values, dtype=dtype),
                                categorical_max=categorical_max, id_threshold=id_threshold)


@pytest.mark.parametrize("values", [list(range(10)), [f"v{i}" for i in range(10)]])
def test_identifier_threshold_is_inclusive(values):
    """A unique rate equal to the threshold is an identifier (numbers and text)."""
    assert infer_with(values, id_threshold=1.0) == "identifier"


@pytest.mark.parametrize("values", [list(range(5)), [f"v{i}" for i in range(5)]])
def test_identifier_needs_more_distinct_values_than_categorical_max(values):
    """Five unique values with categorical_max 5 are categorical, not an identifier."""
    assert infer_with(values) == "categorical"


@pytest.mark.parametrize("values", [[i % 5 for i in range(100)], [f"v{i % 5}" for i in range(100)]])
def test_categorical_max_is_inclusive(values):
    assert infer_with(values) == "categorical"


def test_timestamp_parse_threshold_is_inclusive():
    """Exactly 80% of values parse as dates: timestamp. 10% does not."""
    eight_of_ten = [f"2024-01-0{i + 1}" for i in range(8)] + ["xx a", "yy b"]
    assert infer_with(eight_of_ten * 10) == "timestamp"
    one_of_ten = ["2024-01-01"] + [f"w{i} t" for i in range(9)]
    assert infer_with(one_of_ten * 10) == "free_text"


def test_numeric_parse_threshold_is_inclusive():
    """Exactly 95% of text values parse as numbers: numeric. 5% does not."""
    nineteen_of_twenty = [f"{i}.5" for i in range(19)] + ["abc"]
    assert infer_with(nineteen_of_twenty * 2) == "decimal"
    one_of_twenty = ["7"] + [f"w{i} t" for i in range(19)]
    assert infer_with(one_of_twenty * 2) == "free_text"


# ═══ data_types: column statistics and profiles ═════════════════════════════


def test_numeric_stats_round_the_mean_to_four_places():
    stats = dt._column_stats(pd.Series([1, 2, 2]), "integer", 5)
    assert stats == {"min": "1", "max": "2", "mean": "1.6667", "sample_values": ["1", "2"]}


def test_numeric_stats_mean_near_a_whole_number_shows_as_whole():
    """Rounded to 4 places first, so 2.00002 shows as "2" (format_number alone gives "2.0")."""
    assert dt._column_stats(pd.Series([2.00001, 2.00003]), "decimal", 5)["mean"] == "2"


def test_numeric_stats_skip_text_in_a_mostly_numeric_column():
    values = ["1", "2", "x"] + [str(i) for i in range(30)]
    stats = dt._column_stats(pd.Series(values), "decimal", 2)
    assert stats == {"min": "0", "max": "29", "mean": "13.6875", "sample_values": ["1", "2"]}


def test_numeric_stats_overflowing_mean_is_infinity_without_warning():
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        stats = dt._column_stats(pd.Series([1e308, 1e308]), "decimal", 5)
    assert stats["mean"] == "Infinity"


def test_timestamp_stats_parse_mixed_formats_and_offsets_in_utc():
    """Mixed formats and offsets are compared in UTC; an unparseable value is skipped."""
    values = ["2024-01-05", "01/02/2024 10:00", "2024-03-01T00:00:00+02:00", "bad"]
    stats = dt._column_stats(pd.Series(values), "timestamp", 5)
    assert stats["min"] == "2024-01-02 10:00:00+00:00"
    assert stats["max"] == "2024-02-29 22:00:00+00:00"


@pytest.mark.parametrize("semantic_type", ["categorical", "free_text", "identifier"])
def test_other_types_get_sample_values_only(semantic_type):
    stats = dt._column_stats(pd.Series(["b", "a", "b"]), semantic_type, 5)
    assert stats == {"sample_values": ["b", "a"]}


def profile(values, total_rows=None, dtype=None):
    series = pd.Series(values, dtype=dtype)
    return dt._profile_column("c", series, categorical_max=5, id_threshold=0.99, sample_count=5,
                              total_rows=len(series) if total_rows is None else total_rows)


def test_profile_counts_nulls_and_distinct_values():
    p = profile([1.0, None, 1.0, 2.0])
    assert (p["column"], p["pandas_dtype"], p["semantic_type"]) == ("c", "float64", "boolean_like")
    assert (p["null_count"], p["null_rate"]) == (1, 0.25)
    assert (p["distinct_values"], p["unique_rate"]) == (2, 0.5)


def test_profile_of_an_empty_column_has_zero_rates():
    p = profile([], dtype="float64")
    assert (p["null_count"], p["null_rate"], p["distinct_values"], p["unique_rate"]) == (0, 0.0, 0, 0.0)
    assert p["semantic_type"] == "unknown"


# ═══ impossible_values ══════════════════════════════════════════════════════


def test_range_bounds_are_inclusive():
    df = pd.DataFrame({"score": [0, 10, -1, 11, None]})
    result = iv._eval_range(df, {"label": "r", "column": "score", "min": 0, "max": 10})
    assert result["violation_count"] == 2
    assert sorted(result["sample_values"]) == ["-1.0", "11.0"]


def test_range_with_only_one_bound():
    df = pd.DataFrame({"x": [-5, 0, 5]})
    assert iv._eval_range(df, {"label": "r", "column": "x", "min": 0})["violation_count"] == 1
    assert iv._eval_range(df, {"label": "r", "column": "x", "max": 0})["violation_count"] == 1


def test_date_order_counts_only_rows_with_both_dates():
    df = pd.DataFrame({"a": ["2024-01-02", "2024-01-01", None, "2024-01-05"],
                       "b": ["2024-01-01", "2024-01-01", "2024-01-03", None]})
    result = iv._eval_date_order(df, {"label": "o", "earlier": "a", "later": "b"})
    assert (result["violation_count"], result["denominator"]) == (1, 2)    # equal dates pass


@pytest.mark.parametrize("when_value, when, expected", [
    (True, ["true", "false", "TRUE", "yes"], 3),
    (None, [None, "x", None, "y"], 2),
    ("open", ["open", "closed", "open", "open"], 3),
])
def test_not_null_if_condition_types(when_value, when, expected):
    df = pd.DataFrame({"when": when, "then": [None, None, None, None]})
    rule = {"label": "n", "when_column": "when", "when_value": when_value, "then_column": "then"}
    assert iv._eval_not_null_if(df, rule)["violation_count"] == expected


def test_rule_with_missing_column_is_skipped():
    df = pd.DataFrame({"x": [1]})
    assert iv._eval_range(df, {"label": "r", "column": "absent", "min": 0}) is None
    assert iv._eval_date_order(df, {"label": "o", "earlier": "x", "later": "absent"}) is None


@pytest.mark.parametrize("rule, expected", [
    ({"type": "range"}, "range"),
    ({"earlier": "a", "later": "b"}, "date_order"),
    ({"when_column": "a", "then_column": "b"}, "not_null_if"),
    ({"column": "a", "min": 0}, "range"),
])
def test_rule_type_detection(rule, expected):
    assert iv._detect_rule_type(rule) == expected


@pytest.mark.parametrize("min_rate, reported", [(0.10, True), (0.11, False)])
def test_min_violation_rate_boundary(env, min_rate, reported):
    configure(env, "impossible_values", min_violation_rate=min_rate,
              rules=[{"label": "r", "column": "x", "min": 0}])
    df = pd.DataFrame({"x": [-1] + [1] * 9})                                 # rate 0.10
    r = run(ImpossibleValuesTask(), env, df)
    assert bool(r.raw_findings["impossible_values"]) is reported


# ═══ invalid_entries ════════════════════════════════════════════════════════


def test_enum_is_case_insensitive_by_default():
    df = pd.DataFrame({"c": ["Email", "EMAIL", "email"]})
    assert ie._eval_enum(df, {"label": "e", "column": "c", "allowed": ["email"]})["violation_count"] == 0


@pytest.mark.parametrize("case_insensitive, expected", [(True, 0), (False, 2)])
def test_enum_case_sensitivity(case_insensitive, expected):
    df = pd.DataFrame({"c": ["Email", "EMAIL", "email"]})
    rule = {"label": "e", "column": "c", "allowed": ["email"], "case_insensitive": case_insensitive}
    assert ie._eval_enum(df, rule)["violation_count"] == expected


def test_pattern_is_a_regex_match():
    df = pd.DataFrame({"m": ["2024-01", "2024/01", "24-01", None]})
    result = ie._eval_pattern(df, {"label": "p", "column": "m", "pattern": r"^\d{4}-\d{2}$"})
    assert (result["violation_count"], result["denominator"]) == (2, 3)


def test_placeholders_are_matched_after_trim_and_casefold():
    df = pd.DataFrame({"t": ["  N/A ", "unknown", "TBD", "real value", "None", "nan", "-"]})
    findings, _ = ie._check_placeholders(df, _empty_kb(), 0.0)
    assert findings[0]["violation_count"] == 6


def test_whitespace_detects_edges_and_double_spaces_only():
    df = pd.DataFrame({"t": [" lead", "trail ", "dou  ble", "single space", "ok"]})
    findings, _ = ie._check_whitespace(df, _empty_kb(), 0.0)
    assert findings[0]["violation_count"] == 3


def test_automatic_checks_ignore_numeric_columns():
    df = pd.DataFrame({"n": [0, 0, 1]})
    assert ie._check_placeholders(df, _empty_kb(), 0.0)[0] == []


def test_invalid_entries_min_violation_rate(env):
    configure(env, "invalid_entries", min_violation_rate=0.5)
    r = run(InvalidEntriesTask(), env, pd.DataFrame({"t": ["N/A", "a", "b"]}))   # rate 1/3
    assert r.raw_findings["invalid_entries"] == []


def _empty_kb(tmp=None):
    import tempfile

    from knowledge.knowledge_base import KnowledgeBase
    return KnowledgeBase(Path(tempfile.mkdtemp()) / "kb.json")


# ═══ outliers ═══════════════════════════════════════════════════════════════


def test_iqr_and_zscore_can_disagree():
    # Masking: four outliers together inflate the standard deviation so much
    # that none of them reaches |z| > 3, while IQR still flags all four.
    s = pd.Series([float(i % 11) for i in range(20)] + [100.0] * 4)
    iqr = ol._iqr_outliers(s, 1.5)
    z = ol._zscore_outliers(s, 3.0)
    assert iqr["high_count"] == 4
    assert z["total"] == 0


def test_constant_column_has_no_outliers():
    s = pd.Series([5.0] * 50)
    assert ol._iqr_outliers(s, 1.5)["total"] == 0
    assert ol._zscore_outliers(s, 3.0)["total"] == 0


NO_IQR = {"low_count": 0, "high_count": 0, "total": 0, "rate": 0.0, "sample_low": [], "sample_high": []}


def test_iqr_fences_are_not_outliers_and_text_is_ignored():
    """Values exactly on a fence are kept; text is coerced away, not an error."""
    s = pd.Series([2.0, 2, 2, 4, 6, 6, 6, -4, 12, 12.5, -4.5, "x"], dtype=object)
    assert ol._iqr_outliers(s, 1.5) == {
        "fence_low": "-4", "fence_high": "12", "low_count": 1, "high_count": 1, "total": 2,
        "rate": 2 / 11, "sample_low": ["-4.5"], "sample_high": ["12.5"]}


def test_iqr_samples_at_most_five_values():
    s = pd.Series([0.0] * 20 + [1.0] * 20 + [100.0 + i for i in range(7)])
    assert ol._iqr_outliers(s, 1.5) == {
        "fence_low": "-1.5", "fence_high": "2.5", "low_count": 0, "high_count": 7, "total": 7,
        "rate": 7 / 47, "sample_low": [], "sample_high": ["100", "101", "102", "103", "104"]}


@pytest.mark.parametrize("values", [
    ["a", None],                                            # nothing numeric
    [-1.7e308, -1.7e308, 1.7e308, 1.7e308],                 # q3 - q1 overflows
])
def test_iqr_without_usable_quartiles_has_no_fences(values):
    assert ol._iqr_outliers(pd.Series(values, dtype=object), 1.5) == {
        "fence_low": "—", "fence_high": "—", **NO_IQR}


def test_iqr_of_a_constant_column_reports_the_value_as_both_fences():
    assert ol._iqr_outliers(pd.Series([5.0] * 10), 1.5) == {
        "fence_low": 5.0, "fence_high": 5.0, **NO_IQR}


def no_z(threshold, mean, std):
    return {"threshold": threshold, "mean": mean, "std": std, "low_count": 0, "high_count": 0,
            "total": 0, "rate": 0.0, "sample_low": [], "sample_high": []}


@pytest.mark.parametrize("values, expected", [
    (["a"], no_z(3.0, "NaN", "NaN")),                       # nothing numeric
    ([1.0], no_z(3.0, "1", "NaN")),                         # one value: no std
    ([1.0, 3.0], no_z(3.0, "2", "1.4142")),                 # two values: std, no outlier
    ([5.0] * 4, no_z(3.0, "5", "0")),                       # constant
])
def test_zscore_without_outliers_reports_mean_and_std(values, expected):
    assert ol._zscore_outliers(pd.Series(values, dtype=object), 3.0) == expected


def test_zscore_with_std_of_exactly_one_and_text_ignored():
    s = pd.Series([0.0, 1.0, 2.0, "x"], dtype=object)
    assert ol._zscore_outliers(s, 0.5) == {
        "threshold": 0.5, "mean": "1", "std": "1", "low_count": 1, "high_count": 1, "total": 2,
        "rate": 2 / 3, "sample_low": ["0"], "sample_high": ["2"]}


def test_zscore_samples_at_most_five_values():
    s = pd.Series([0.0] * 200 + [100.0 + i for i in range(7)])
    result = ol._zscore_outliers(s, 3.0)
    assert (result["mean"], result["std"], result["high_count"], result["rate"]) == (
        "3.4831", "18.6667", 7, 7 / 207)
    assert result["sample_high"] == ["100", "101", "102", "103", "104"]


def test_temporal_outliers_rate_uses_parsed_values_and_samples_five():
    s = pd.Series([f"1990-01-0{i}" for i in range(1, 8)] + ["2024-01-01", "bad"])
    result = ol._temporal_outliers(s, 2000, 2035)
    assert (result["min_year"], result["max_year"], result["total"], result["rate"]) == (2000, 2035, 7, 7 / 8)
    assert result["sample"] == [f"1990-01-0{i} 00:00:00+00:00" for i in range(1, 6)]


def test_temporal_outliers_of_unparseable_values_is_empty():
    assert ol._temporal_outliers(pd.Series(["bad", None]), 2000, 2035) == {
        "total": 0, "rate": 0.0, "sample": []}


@pytest.mark.parametrize("values, expected", [
    (["2024-01-01"] * 8 + ["x", "y"], True),                # 80% parse: inclusive
    (["2024-01-01"] * 7 + ["x", "y", "z"], False),
    ([None, None], False),
    ([1, 2], False),                                         # numbers are not timestamps
    (["x"] * 10 + ["2024-01-01"] * 40 + ["x"] * 100, True),  # only the first 50 values are tried
])
def test_is_timestamp_col(values, expected):
    assert ol._is_timestamp_col(pd.Series(values, dtype=object if values[0] is None else None)) == expected


def test_is_timestamp_col_accepts_datetime_dtype():
    assert ol._is_timestamp_col(pd.Series(pd.date_range("2024-01-01", periods=3)))


def test_temporal_range_is_inclusive_by_year():
    s = pd.Series(["2019-12-31", "2020-01-01", "2035-12-31", "2036-01-01"])
    result = ol._temporal_outliers(s, 2020, 2035)
    assert result["total"] == 2


def test_outlier_task_skips_booleans_excluded_and_sparse_columns(env):
    configure(env, "outliers", columns_exclude=["skip_me"], min_non_null_rows=30)
    df = pd.DataFrame({
        "flag": [True] * 39 + [False],
        "skip_me": [1.0] * 39 + [1e9],
        "sparse": [1.0] * 5 + [1e9] + [None] * 34,
        "real": [1.0] * 39 + [1e9],
    })
    r = run(OutliersTask(), env, df)
    assert [f["column"] for f in r.raw_findings["outliers"]] == ["real"]


# ═══ categorical_cleaning ═══════════════════════════════════════════════════


def test_case_variants_group_with_most_frequent_as_canonical():
    groups = cc._case_variant_groups(Counter({"Email": 5, "email": 9, " EMAIL ": 1, "chat": 3}))
    [g] = groups
    assert g["canonical"] == "email" and g["total_count"] == 15
    assert set(g["variants"]) == {"Email", "email", " EMAIL "}


def test_fuzzy_threshold_boundary():
    counts = Counter({"Amend Booking": 10, "Amend a Booking": 2})
    ratio = cc.difflib.SequenceMatcher(None, "amend booking", "amend a booking").ratio()
    assert cc._fuzzy_pairs(counts, ratio, set()) != []
    assert cc._fuzzy_pairs(counts, ratio + 0.001, set()) == []


def test_fuzzy_skips_values_already_grouped_as_case_variants():
    counts = Counter({"Cancel": 5, "cancel": 5, "Cancels": 1})
    assert cc._fuzzy_pairs(counts, 0.5, {"cancel"}) == []


def test_low_frequency_cutoff_is_strict():
    counts = Counter({"common": 99, "rare": 1})
    assert [r["value"] for r in cc._low_frequency(counts, 100, 0.01)] == []        # 1% is not < 1%
    assert [r["value"] for r in cc._low_frequency(counts, 100, 0.011)] == ["rare"]


def test_categorical_task_respects_cardinality_and_type(env):
    configure(env, "categorical_cleaning", max_cardinality=3)
    df = pd.DataFrame({
        "wide": [f"v{i}" for i in range(20)],                  # cardinality > 3: skipped
        "numeric": list(range(20)),                            # not text: ignored
        "narrow": ["Yes", "yes"] * 10,
    })
    r = run(CategoricalCleaningTask(), env, df)
    assert [f["column"] for f in r.raw_findings["categorical_findings"]] == ["narrow"]


# ═══ Regressions for bugs found by the property tests ═══════════════════════


def test_iqr_and_zscore_flag_infinities_instead_of_going_blind():
    """Quartiles/std over inf gave NaN fences and a non-finite std, so
    neither method flagged anything — not even the infinities."""
    # Over a quarter of the values infinite: the old quartiles were -inf and
    # inf, so the fences became NaN.
    s = pd.Series([float(i % 10) for i in range(20)] + [np.inf] * 12 + [-np.inf] * 12)
    with np.errstate(invalid="ignore"):                                 # the bug's precondition:
        assert not np.isfinite(s.quantile(0.75) - s.quantile(0.25))     # quartiles over inf give NaN
    iqr = _assert_no_warnings(ol._iqr_outliers, s, 1.5)
    z = _assert_no_warnings(ol._zscore_outliers, s, 3.0)
    assert (iqr["low_count"], iqr["high_count"]) == (12, 12)
    assert (z["low_count"], z["high_count"]) == (12, 12)


def test_iqr_of_only_infinities_is_empty():
    assert ol._iqr_outliers(pd.Series([np.inf, -np.inf]), 1.5)["total"] == 0


def _assert_no_warnings(fn, *args):
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        return fn(*args)


def test_date_rules_read_numbers_as_text_not_epoch_nanoseconds():
    """pd.to_datetime(5) is 1970-01-01 00:00:00.000000005; dates must come
    from text, and huge or infinite floats must not warn or overflow."""
    df = pd.DataFrame({"a": [5.0, 9.223372e18, np.inf, 2.0], "b": [1.0, 1.0, 1.0, 1.0]})
    result = _assert_no_warnings(iv._eval_date_order, df, {"label": "o", "earlier": "a", "later": "b"})
    assert result is None or result["violation_count"] == 0


def test_timestamp_type_check_on_a_numeric_column_does_not_warn():
    ok, _, rate = _assert_no_warnings(dd._check_timestamp, pd.Series([9.223372e18, np.inf, 1.5]), 0.05)
    assert ok is False and rate == 1.0


def test_iqr_survives_quartiles_at_the_float_limit():
    """Found by the property test: interpolating quartiles between 1e308 and
    -8e307 overflowed (a RuntimeWarning, an error under -W error)."""
    import warnings
    from agent.tasks.outliers import _iqr_outliers
    series = pd.Series([float("nan"), 1e308, -7.976931e307, -7.976931e307])   # q3 lies between them
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        result = _iqr_outliers(series, 1.5)
    assert result["total"] == 0
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        huge = _iqr_outliers(pd.Series([-1.7e308, -1.7e308, 1.7e308, 1.7e308]), 1.5)  # q3 - q1 overflows
    assert huge["total"] == 0 and huge["fence_low"] == "—"
