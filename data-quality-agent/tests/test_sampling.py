"""Tests for representative sampling (backlog P0.3)."""
from __future__ import annotations

import contextlib
import io
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from agent.sampling import SamplingError, _allocate, load_sample
from agent.tasks.base_task import RunContext
from agent.tasks.invalid_entries import InvalidEntriesTask
from agent.tasks.missing_values import MissingValuesTask
from tests.test_suppression_end_to_end import env  # noqa: F401

N_FILE = 12_000


@pytest.fixture
def sorted_csv(tmp_path: Path) -> Path:
    """A file sorted by date — the case `head` sampling gets wrong."""
    path = tmp_path / "sorted.csv"
    pd.DataFrame({
        "id": range(N_FILE),
        "created_date": pd.date_range("2025-01-01", periods=N_FILE, freq="43min").astype(str),
        "region": np.where(np.arange(N_FILE) < N_FILE // 2, "north", "south"),
    }).to_csv(path, index=False)
    return path


def cfg(method: str = "random", n: int = 1_200, **sampling) -> dict:
    return {"data_dictionary": {"sample_rows": n}, "sampling": {"method": method, **sampling}}


def months(df: pd.DataFrame) -> pd.Series:
    return pd.to_datetime(df["created_date"]).dt.strftime("%Y-%m").value_counts().sort_index()


# ── head: the old behaviour, kept as an option ──────────────────────────────


def test_head_reads_the_first_rows_and_is_skewed(sorted_csv):
    df, info = load_sample(sorted_csv, cfg("head"))
    assert df["id"].tolist() == list(range(1_200))
    assert len(months(df)) <= 2          # a date-sorted file gives one or two months
    assert info.rows_in_file is None     # the file was not read to the end
    assert "head" in info.describe()


# ── random ──────────────────────────────────────────────────────────────────


def test_random_is_uniform_over_a_sorted_file(sorted_csv):
    df, info = load_sample(sorted_csv, cfg("random"))
    assert len(df) == 1_200
    assert df["id"].is_unique
    # Every tenth of the file is represented roughly equally (expected 120 each).
    deciles = (df["id"] // (N_FILE // 10)).value_counts()
    assert len(deciles) == 10 and deciles.min() > 80 and deciles.max() < 160
    assert set(df["region"]) == {"north", "south"}
    assert info.rows_in_file == N_FILE and info.rows_sampled == 1_200


def test_random_keeps_file_order(sorted_csv):
    df, _ = load_sample(sorted_csv, cfg("random"))
    assert df["id"].is_monotonic_increasing


def test_random_is_reproducible_and_seed_dependent(sorted_csv):
    a, _ = load_sample(sorted_csv, cfg("random", seed=7))
    b, _ = load_sample(sorted_csv, cfg("random", seed=7))
    c, _ = load_sample(sorted_csv, cfg("random", seed=8))
    assert a["id"].tolist() == b["id"].tolist()
    assert a["id"].tolist() != c["id"].tolist()


def test_random_does_not_depend_on_chunk_size(sorted_csv):
    a, _ = load_sample(sorted_csv, cfg("random", chunk_size=100_000))
    b, _ = load_sample(sorted_csv, cfg("random", chunk_size=777))
    assert a["id"].tolist() == b["id"].tolist()


def test_small_file_returns_every_row_unchanged(tmp_path):
    path = tmp_path / "small.csv"
    original = pd.DataFrame({"a": [1, 2, 3], "b": ["x", "y", None], "c": [True, False, True]})
    original.to_csv(path, index=False)
    for method in ("random", "stratified", "head"):
        extra = {"stratify_by": "a", "stratify_unit": "value"} if method == "stratified" else {}
        df, info = load_sample(path, cfg(method, n=100, **extra))
        pd.testing.assert_frame_equal(df, pd.read_csv(path))
        assert info.describe().startswith("all 3 rows")


def test_sampled_dtypes_match_a_plain_read(tmp_path):
    """Selection happens on raw strings and the rows are re-parsed, so a
    column is inferred from the sampled rows as a whole — never as a mix of
    per-chunk dtypes (ints in one chunk, strings in another)."""
    path = tmp_path / "mixed.csv"
    values = [str(i) for i in range(999)] + ["oops"]
    pd.DataFrame({"v": values, "n": range(1000)}).to_csv(path, index=False)
    df, _ = load_sample(path, cfg("random", n=1000, chunk_size=100))
    assert df["v"].map(type).eq(str).all()
    assert pd.api.types.is_integer_dtype(df["n"])


# ── stratified ──────────────────────────────────────────────────────────────


def test_stratified_gives_each_month_an_equal_share(sorted_csv):
    df, info = load_sample(sorted_csv, cfg("stratified", stratify_by="created_date"))
    counts = months(df)
    assert len(counts) == info.strata
    assert counts.max() - counts.min() <= 1
    assert counts.sum() == 1_200


def test_stratified_redistributes_shortfall_from_small_strata(tmp_path):
    path = tmp_path / "uneven.csv"
    pd.DataFrame({"g": ["rare"] * 5 + ["a"] * 1000 + ["b"] * 1000, "x": range(2005)}).to_csv(path, index=False)
    df, _ = load_sample(path, cfg("stratified", n=300, stratify_by="g", stratify_unit="value"))
    counts = df["g"].value_counts()
    assert counts["rare"] == 5
    assert counts["a"] + counts["b"] == 295 and abs(counts["a"] - counts["b"]) <= 1


def test_stratified_column_match_ignores_case(sorted_csv):
    _, info = load_sample(sorted_csv, cfg("stratified", stratify_by="CREATED_DATE"))
    assert info.stratify_by == "created_date"


def test_allocate_is_exact():
    assert _allocate({"a": 100, "b": 100, "c": 2}, 50) == {"a": 24, "b": 24, "c": 2}
    assert sum(_allocate({"a": 10, "b": 10}, 100).values()) == 20


# ── configuration errors ────────────────────────────────────────────────────


@pytest.mark.parametrize("bad", [
    {"method": "sideways"},
    {"method": "stratified"},                              # no stratify_by
    {"method": "stratified", "stratify_by": "nope"},       # column absent
    {"method": "random", "stratify_unit": "week"},
])
def test_invalid_config_raises(sorted_csv, bad):
    with pytest.raises(SamplingError):
        load_sample(sorted_csv, {"data_dictionary": {"sample_rows": 10}, "sampling": bad})


def test_sample_rows_defaults_to_data_dictionary_setting(sorted_csv):
    df, _ = load_sample(sorted_csv, {"data_dictionary": {"sample_rows": 321}})
    assert len(df) == 321


# ── null handling ───────────────────────────────────────────────────────────


@pytest.fixture
def placeholder_csv(tmp_path: Path) -> Path:
    path = tmp_path / "placeholders.csv"
    path.write_text("facility,score\nN/A,1\nNULL,2\nPark,\n,4\nNone,5\n", encoding="utf-8")
    return path


def test_only_empty_cells_are_null_by_default(placeholder_csv):
    df, _ = load_sample(placeholder_csv, cfg("random", n=100))
    assert df["facility"].tolist()[:3] == ["N/A", "NULL", "Park"]
    assert df["facility"].isna().sum() == 1     # the empty cell only
    assert df["score"].isna().sum() == 1
    assert pd.api.types.is_numeric_dtype(df["score"])


def test_na_values_opts_strings_back_in(placeholder_csv):
    df, _ = load_sample(placeholder_csv, cfg("random", n=100, na_values=["N/A", "NULL"]))
    assert df["facility"].isna().sum() == 3
    assert "None" in df["facility"].tolist()


def test_placeholder_check_now_sees_na_strings(env, placeholder_csv):
    """Before P0.3, read_csv turned N/A into NaN and the check never saw it."""
    env["config"].update({"invalid_entries": {**env["config"]["missing_values"], "rules": []}})
    df, info = load_sample(placeholder_csv, {**env["config"], **cfg("random", n=100)})
    ctx = RunContext(base_dir=env["tmp"], config=env["config"], sample_df=df, sampling=info)
    with contextlib.redirect_stdout(io.StringIO()):
        result = InvalidEntriesTask().run(ctx)
    [finding] = [f for f in result.raw_findings["invalid_entries"] if f["rule_type"] == "placeholder"]
    assert finding["column"] == "facility"
    assert finding["violation_count"] == 3       # N/A, NULL, None


# ── reports state how the sample was drawn ──────────────────────────────────


def test_report_header_states_sampling(env, sorted_csv):
    df, info = load_sample(sorted_csv, cfg("random", seed=42))
    ctx = RunContext(base_dir=env["tmp"], config=env["config"], sample_df=df, sampling=info)
    with contextlib.redirect_stdout(io.StringIO()):
        result = MissingValuesTask().run(ctx)
    text = Path(result.report_path).read_text(encoding="utf-8")
    assert f"- **Sample:** random sample (seed 42): 1,200 of {N_FILE:,} rows" in text


# ── the CLI entry point uses the configured sampling ────────────────────────


def test_runner_samples_the_whole_file_representatively(env, sorted_csv, capsys):
    import yaml

    from agent.runner import main

    config = {**env["config"], "sampling": {"method": "random", "seed": 42}}
    config["data_dictionary"] = {**env["config"]["data_dictionary"], "csv_path": str(sorted_csv),
                                 "sample_rows": 1_200}
    config_path = env["tmp"] / "agent_config.yaml"
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")

    assert main(["--config", str(config_path)]) == 0
    out = capsys.readouterr().out
    assert f"Sample: random sample (seed 42): 1,200 of {N_FILE:,} rows" in out
    reports = Path(config["missing_values"]["reports_dir"])
    [dashboard] = reports.glob("data_quality_dashboard_*.html")
    # The header line specifically — the embedded Markdown reports also mention it.
    header = f"🔢 Sample: random sample (seed 42): 1,200 of {N_FILE:,} rows"
    assert header in dashboard.read_text(encoding="utf-8")
