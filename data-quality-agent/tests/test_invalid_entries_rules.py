"""Enum and pattern rules on code columns that pandas reads as float.

A ZIP or ID column with blank cells is parsed as float64, so 11236 becomes
11236.0. Rules must compare the code, not its float rendering.
"""
from __future__ import annotations

import math

import pandas as pd

from agent.tasks.invalid_entries import _eval_enum, _eval_pattern

ZIP_RULE = {"label": "zip_format", "column": "zip", "pattern": r"^\d{5}(-\d{4})?$"}


def test_pattern_accepts_whole_number_floats():
    df = pd.DataFrame({"zip": [11236.0, 10128.0, math.nan, 10002.0]})
    result = _eval_pattern(df, ZIP_RULE)
    assert result["violation_count"] == 0
    assert result["denominator"] == 3


def test_pattern_still_flags_real_violations_in_float_columns():
    df = pd.DataFrame({"zip": [11236.0, 123.0, 10002.5, math.inf]})
    result = _eval_pattern(df, ZIP_RULE)
    assert result["violation_count"] == 3
    assert "123" in result["sample_values"] and "10002.5" in result["sample_values"]


def test_enum_matches_whole_number_float_codes():
    df = pd.DataFrame({"code": [1.0, 2.0, math.nan, 3.0]})
    rule = {"label": "code_enum", "column": "code", "allowed": [1, 2]}
    result = _eval_enum(df, rule)
    assert result["violation_count"] == 1
    assert result["sample_values"] == ["3"]


def test_text_columns_are_unchanged():
    df = pd.DataFrame({"zip": ["11236", "No", None]})
    assert _eval_pattern(df, ZIP_RULE)["violation_count"] == 1
