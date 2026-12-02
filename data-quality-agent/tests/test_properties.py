"""Property-based tests: random messy tables must never crash the agent.

hypothesis generates tables mixing integers with gaps, floats with NaN,
infinity and 1e308, booleans, unicode text with commas, quotes, newlines,
padding and placeholders, dates in mixed formats and offsets, and constant
columns — plus a random dictionary and random rules. Each table goes through
the real path: written to CSV, read by load_sample, then all seven tasks.
No task may raise, return ok=False, or emit a warning.

Profiles (HYPOTHESIS_PROFILE): "ci" (default) is derandomized so CI is
reproducible; "dev" runs many more examples for local bug-hunting.
"""
from __future__ import annotations

import contextlib
import io
import tempfile
import warnings
from pathlib import Path

import pandas as pd
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from agent.runner import TASK_FACTORIES
from agent.sampling import load_sample
from agent.tasks.base_task import RunContext

PLACEHOLDERS = ["N/A", "NULL", "None", "nan", "Unspecified", "TBD", "-", "0", ""]
DATES = ["2024-01-05 10:00:00", "2024-01-05T10:00:00+05:00", "05/01/2024", "2024-01-06 11:30:00Z",
         "1970-01-01", "2099-12-31", "not a date", "2024-02-29 23:59:59-08:00", "1900-01-01"]
FLOAT_EDGES = [float("nan"), float("inf"), float("-inf"), 1e308, -1e308, -0.0, 5e-324]

ints = st.lists(st.one_of(st.none(), st.integers(-10**12, 10**12)))
floats = st.lists(st.one_of(st.none(), st.floats(allow_nan=True, allow_infinity=True),
                            st.sampled_from(FLOAT_EDGES)))
bools = st.lists(st.one_of(st.none(), st.booleans()))
texts = st.lists(st.one_of(st.none(), st.sampled_from(PLACEHOLDERS),
                           st.text(st.characters(blacklist_categories=("Cs",)), max_size=12),
                           st.sampled_from(["a, b", 'say "hi"', "line\nbreak", "  pad  ", "dou  ble",
                                            "Café", "CAFÉ", "北京"])))
dates = st.lists(st.one_of(st.none(), st.sampled_from(DATES)))
constants = st.integers(0, 3).map(lambda v: [v])
KINDS = {"int": ints, "float": floats, "bool": bools, "text": texts, "date": dates, "const": constants}
DICT_TYPES = ["Integer/Number", "Boolean", "Timestamp", "String/Text", "Geometry"]


@st.composite
def tables(draw):
    n_rows = draw(st.integers(1, 40))
    n_cols = draw(st.integers(1, 6))
    names = draw(st.lists(st.from_regex(r"[a-z][a-z0-9_]{0,7}", fullmatch=True),
                          min_size=n_cols, max_size=n_cols, unique=True))
    columns, kinds = {}, {}
    for name in names:
        kind = draw(st.sampled_from(sorted(KINDS)))
        values = draw(KINDS[kind])
        columns[name] = (values * (n_rows // max(len(values), 1) + 1))[:n_rows] if values else [None] * n_rows
        kinds[name] = kind
    df = pd.DataFrame(columns)
    documented = draw(st.lists(st.sampled_from(names), unique=True))
    dictionary = {name: draw(st.sampled_from(DICT_TYPES)) for name in documented}
    dictionary[draw(st.from_regex(r"x_[a-z]{1,5}", fullmatch=True))] = "String/Text"  # dictionary-only
    pick = lambda: draw(st.sampled_from(names))  # noqa: E731
    rules = {
        "impossible_values": [
            {"label": "r1", "column": pick(), "min": draw(st.integers(-5, 5)), "max": draw(st.integers(5, 50))},
            {"label": "r2", "earlier": pick(), "later": pick()},
            {"label": "r3", "when_column": pick(), "when_value": draw(st.sampled_from([True, None, "x", 1])),
             "then_column": pick()},
        ],
        "invalid_entries": [
            {"label": "e1", "type": "enum", "column": pick(), "allowed": ["a", "1", "True"],
             "case_insensitive": draw(st.booleans())},
            {"label": "p1", "type": "pattern", "column": pick(), "pattern": r"^\d+$"},
        ],
    }
    sampling = draw(st.sampled_from([
        {"method": "random"}, {"method": "head"},
        {"method": "stratified", "stratify_by": pick(), "stratify_unit": "value"},
        {"method": "stratified", "stratify_by": pick(), "stratify_unit": "month"},
    ]))
    sample_rows = draw(st.integers(1, 50))
    return df, dictionary, rules, sampling, sample_rows


def config_for(tmp: Path, csv_path: Path, dict_path: Path, rules, sampling, sample_rows) -> dict:
    common = {"reports_dir": str(tmp / "reports"), "knowledge_base_path": str(tmp / "kb.json")}
    return {
        "data_dictionary": {**common, "csv_path": str(csv_path), "dictionary_path": str(dict_path),
                            "sample_rows": sample_rows},
        "missing_values": common,
        "data_types": {"reports_dir": common["reports_dir"]},
        "impossible_values": {**common, "rules": rules["impossible_values"]},
        "invalid_entries": {**common, "rules": rules["invalid_entries"]},
        "outliers": {**common, "min_non_null_rows": 3},
        "categorical_cleaning": {**common, "low_frequency_threshold": 0.2},
        "llm_dedup": {"enabled": False},
        "sampling": {"seed": 0, "chunk_size": 7, **sampling},
    }


@settings(suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
@given(tables())
def test_random_tables_never_crash_any_task(table):
    df, dictionary, rules, sampling, sample_rows = table
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        csv_path, dict_path = tmp / "data.csv", tmp / "dictionary.md"
        df.to_csv(csv_path, index=False)
        dict_path.write_text(
            "| Variable | Definition | Data Type |\n| --- | --- | --- |\n"
            + "".join(f"| {k} | d | {v} |\n" for k, v in dictionary.items()),
            encoding="utf-8",
        )
        config = config_for(tmp, csv_path, dict_path, rules, sampling, sample_rows)
        with warnings.catch_warnings():
            warnings.simplefilter("error")      # any warning fails the example
            sample, info = load_sample(csv_path, config)
            ctx = RunContext(base_dir=tmp, config=config, sample_df=sample, sampling=info)
            for name, factory in TASK_FACTORIES.items():
                with contextlib.redirect_stdout(io.StringIO()):
                    result = factory().run(ctx)
                assert result.ok, f"{name}: {result.message}"
