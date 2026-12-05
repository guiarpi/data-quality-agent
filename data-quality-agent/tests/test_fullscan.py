"""Full-file execution with DuckDB (backlog F4).

The central test: on a file no larger than the sample, every task must find
exactly the same with the DuckDB backend as with pandas, because the checks
run the same code on the same (complete) columns.
"""
from __future__ import annotations

import contextlib
import copy
import io
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
import yaml

pytest.importorskip("duckdb")

from agent import fullscan  # noqa: E402
from agent.fullscan import FullFrame, FullScanError, execution_config, load_data, open_full  # noqa: E402
from agent.runner import TASK_FACTORIES  # noqa: E402
from agent.runner import main as run_agent  # noqa: E402
from agent.sampling import load_columns, load_sample, read_kwargs, sampling_config  # noqa: E402
from agent.tasks.base_task import RunContext  # noqa: E402
from tests.fixtures import ADVERSARIAL_CSV, ADVERSARIAL_DICTIONARY, CLEAN_DICTIONARY, CLEAN_RULES, clean_dataset  # noqa: E402

TASKS = sorted(TASK_FACTORIES)


# ---------------------------------------------------------------------------
# Datasets with something for every check to find
# ---------------------------------------------------------------------------

def defects_dataset(n: int = 400) -> pd.DataFrame:
    df = clean_dataset(n, seed=3).astype(object)
    df.loc[0:29, "region"] = None                                   # nulls
    df.loc[30:31, "rating"] = 9                                     # out of range
    df.loc[32, "quantity"] = 5000                                   # outlier
    df.loc[33, "shipped_at"] = "2024-01-01 00:00:00"                # before created_at
    df.loc[34, "created_at"] = "1899-05-05 00:00:00"                # temporal outlier
    df.loc[35:36, "channel"] = "web"                                # case variant
    df.loc[37, "channel"] = "Webb"                                  # near-duplicate label
    df.loc[38, "channel"] = "N/A"                                   # placeholder
    df.loc[39, "region"] = " North"                                 # whitespace
    df.loc[40, "order_id"] = "ORD-1"                                # pattern
    df.loc[47, "is_gift"] = None
    df["customer_id"] = [f"C{i % 50:03d}" for i in range(n)]
    df.loc[48:50, "customer_id"] = "C999"                           # orphans
    df["blank"] = None                                              # always null
    df["zip"] = ["10001", "", "02134", "10001-1234"] * (n // 4)     # leading zeros, blanks
    df["nul_text"] = ["a\x00b" if i % 7 == 0 else "a\x00c" for i in range(n)]
    df.loc[41] = df.loc[42]                                         # exact duplicate
    df.loc[43] = df.loc[44]
    df.loc[43, "region"] = str(df.loc[44, "region"]).upper()        # near duplicate
    df.loc[45, "order_id"] = df.loc[46, "order_id"]                 # key duplicate
    return df


def customers() -> pd.DataFrame:
    ids = [f"C{i:03d}" for i in range(50)] + ["C007"]               # C007 twice: not unique
    return pd.DataFrame({"customer_id": ids, "segment": ["retail"] * len(ids)})


def full_config(tmp: Path, csv: Path, dictionary: str, **extra: Any) -> dict[str, Any]:
    (tmp / "dictionary.md").write_text(dictionary, encoding="utf-8")
    config: dict[str, Any] = {
        "data_dictionary": {"csv_path": str(csv), "dictionary_path": str(tmp / "dictionary.md"),
                            "reports_dir": str(tmp / "reports"),
                            "knowledge_base_path": str(tmp / "kb.json")},
        "sampling": {"sample_rows": 100_000},
        "impossible_values": {"rules": copy.deepcopy(CLEAN_RULES["impossible_values"])},
        "invalid_entries": {"rules": copy.deepcopy(CLEAN_RULES["invalid_entries"])
                            + [{"label": "zip_format", "column": "zip", "pattern": r"^\d{5}(-\d{4})?$"}]},
        "outliers": {"min_non_null_rows": 5},
        "duplicate_rows": {"ignore_columns": ["blank"],
                           "keys": [{"label": "order_key", "columns": ["order_id"]},
                                    {"label": "order_soon", "columns": ["channel"],
                                     "time_column": "created_at", "within_seconds": 3600}]},
    }
    for section in ("missing_values", "data_types", "impossible_values", "invalid_entries", "outliers",
                    "categorical_cleaning", "duplicate_rows", "referential_integrity"):
        config.setdefault(section, {})
        config[section]["reports_dir"] = str(tmp / "reports")
        config[section]["knowledge_base_path"] = str(tmp / "kb.json")
    config.update(copy.deepcopy(extra))
    return config


def strip(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: strip(v) for k, v in value.items() if k not in ("report_path", "kb_path", "dict_path")}
    if isinstance(value, list):
        return [strip(v) for v in value]
    return value


def report_body(path: Path | None) -> list[str]:
    if path is None:
        return []
    return [line for line in path.read_text(encoding="utf-8").splitlines()
            if "Sample:" not in line and "**CSV:**" not in line and "Sample " not in line]


def run_task(name: str, tmp: Path, config: dict[str, Any], frame: Any, info: Any,
             frames: dict[str, Any] | None = None) -> Any:
    ctx = RunContext(base_dir=tmp, config=config, sample_df=frame, sampling=info, frames=frames or {})
    with contextlib.redirect_stdout(io.StringIO()):
        result = TASK_FACTORIES[name]().run(ctx)
    assert result.ok, result.message
    return result


def both_backends(tmp: Path, config: dict[str, Any], name: str) -> tuple[Any, Any]:
    csv = Path(config["data_dictionary"]["csv_path"])
    datasets = {k: Path(v["csv_path"]) for k, v in (config.get("datasets") or {}).items()}
    sample, info = load_sample(csv, config)
    sample_frames = {k: load_sample(p, config)[0] for k, p in datasets.items()}
    full, full_info = open_full(csv, config)
    full_frames = {k: open_full(p, config)[0] for k, p in datasets.items()}
    assert info.rows_sampled == full_info.rows_sampled == len(full)      # the sample is every row
    return (run_task(name, tmp, config, sample, info, sample_frames),
            run_task(name, tmp, config, full, full_info, full_frames))


def write_defects(tmp: Path) -> dict[str, Any]:
    csv = tmp / "orders.csv"
    defects_dataset().to_csv(csv, index=False)
    parent = tmp / "customers.csv"
    customers().to_csv(parent, index=False)
    dictionary = CLEAN_DICTIONARY + "| customer_id | Customer | String/Text |\n"
    return full_config(
        tmp, csv, dictionary,
        datasets={"customers": {"csv_path": str(parent)}},
        referential_integrity={"reports_dir": str(tmp / "reports"), "knowledge_base_path": str(tmp / "kb.json"),
                               "relationships": [{"label": "order_customer", "child_columns": ["customer_id"],
                                                  "parent": "customers"}]})


def write_adversarial_data(tmp: Path) -> dict[str, Any]:
    csv = tmp / "adversarial.csv"
    csv.write_text(ADVERSARIAL_CSV, encoding="utf-8")
    return full_config(tmp, csv, ADVERSARIAL_DICTIONARY)


def write_clean(tmp: Path) -> dict[str, Any]:
    csv = tmp / "clean.csv"
    clean_dataset(300).to_csv(csv, index=False)
    return full_config(tmp, csv, CLEAN_DICTIONARY)


def write_parquet_of_defects(tmp: Path) -> dict[str, Any]:
    """The defects CSV turned into Parquet by DuckDB: Parquet is read as if
    exported to CSV, so it must give the CSV's findings."""
    config = write_defects(tmp)
    csv = Path(config["data_dictionary"]["csv_path"])
    parquet = tmp / "orders.parquet"
    write_parquet(parquet, f"SELECT * FROM read_csv('{csv}', all_varchar=true, header=true)")
    config["data_dictionary"]["csv_path"] = str(parquet)
    return config


DATASETS = {"defects": write_defects, "adversarial": write_adversarial_data, "clean": write_clean,
            "parquet": write_parquet_of_defects}


@pytest.mark.parametrize("dataset", sorted(DATASETS))
@pytest.mark.parametrize("name", TASKS)
def test_both_backends_find_exactly_the_same(tmp_path, dataset, name):
    config = DATASETS[dataset](tmp_path)
    sample, full = both_backends(tmp_path, config, name)
    assert strip(full.findings) == strip(sample.findings)
    assert strip(full.raw_findings) == strip(sample.raw_findings)
    assert report_body(full.report_path) == report_body(sample.report_path)


def test_the_defects_dataset_gives_every_check_something_to_find(tmp_path):
    config = write_defects(tmp_path)
    found = {}
    for name in TASKS:
        _, full = both_backends(tmp_path, config, name)
        found[name] = full.findings
    assert found["missing_values"]["always_null_count"] == 1
    assert found["impossible_values"]["rules_with_violations"] >= 2
    assert found["invalid_entries"]["columns_with_placeholders"] >= 1
    assert found["invalid_entries"]["columns_with_whitespace"] >= 1
    assert found["outliers"]["numeric_columns_with_outliers"] >= 1
    assert found["outliers"]["timestamp_columns_with_temporal_outliers"] == 1
    assert found["categorical_cleaning"]["columns_with_case_variants"] >= 1
    assert found["duplicate_rows"]["exact_duplicate_rows"] >= 1
    assert found["duplicate_rows"]["near_duplicate_rows"] >= 1
    assert found["duplicate_rows"]["key_rules_with_duplicates"] >= 1
    assert found["referential_integrity"]["relationships_with_orphans"] == 1


def test_parquet_gives_the_csv_findings(tmp_path):
    (tmp_path / "csv").mkdir()
    (tmp_path / "pq").mkdir()
    csv_cfg = write_defects(tmp_path / "csv")
    pq_cfg = write_parquet_of_defects(tmp_path / "pq")
    for name in TASKS:
        from_csv = both_backends(tmp_path / "csv", csv_cfg, name)[1]
        from_parquet = both_backends(tmp_path / "pq", pq_cfg, name)[1]
        assert strip(from_parquet.raw_findings) == strip(from_csv.raw_findings), name


# ---------------------------------------------------------------------------
# A file larger than the sample: the counts are for every row
# ---------------------------------------------------------------------------

def test_full_file_counts_every_row(tmp_path):
    n = 3000
    df = clean_dataset(n, seed=5)
    df = df.astype(object)
    df.loc[[7, 1500, 2999], "rating"] = 42            # 3 violations spread over the file
    df.loc[range(0, n, 100), "region"] = None         # 30 nulls
    csv = tmp_path / "big.csv"
    df.to_csv(csv, index=False)
    config = full_config(tmp_path, csv, CLEAN_DICTIONARY, sampling={"sample_rows": 200, "seed": 1})

    full, info = open_full(csv, config)
    assert (len(full), info.method, info.describe()) == (n, "full", "all 3,000 rows (full file, DuckDB backend)")
    iv = run_task("impossible_values", tmp_path, config, full, info).raw_findings["impossible_values"]
    rating = next(f for f in iv if f["label"] == "rating_range")
    assert (rating["violation_count"], rating["denominator"]) == (3, n)
    assert rating["sample_values"] == ["42", "42", "42"]
    mv = run_task("missing_values", tmp_path, config, full, info).raw_findings["null_profile"]
    assert next(r for r in mv if r["column"] == "region")["null_count"] == 30

    sample, sample_info = load_sample(csv, config)
    assert len(sample) == 200 and sample_info.method == "random"


# ---------------------------------------------------------------------------
# Typing: a column alone is typed as in a whole-file read
# ---------------------------------------------------------------------------

def test_columns_are_typed_as_a_whole_file_read(tmp_path):
    csv = tmp_path / "a.csv"
    csv.write_text(ADVERSARIAL_CSV, encoding="utf-8")
    config = {"sampling": {"na_values": ["TBD"]}}
    whole = pd.read_csv(csv, **read_kwargs(sampling_config(config)))
    full, _ = open_full(csv, config)
    for column in whole.columns:
        pd.testing.assert_series_equal(full[column], whole[column], check_names=True)


def test_awkward_columns(tmp_path):
    csv = tmp_path / "a.csv"
    pd.DataFrame({
        "empty": [None, None, None],                    # every cell empty
        "mostly_empty": [None, "x", None],
        "int_with_blank": [1, None, 3],                 # float in pandas
        "bool_with_blank": [True, None, False],         # object in pandas
        "multiline": ['a\nb', 'c "q"', 'd,e'],
        "quoted_blank": ["", "", "z"],
    }).to_csv(csv, index=False)
    whole = pd.read_csv(csv, **read_kwargs(sampling_config({})))
    full, _ = open_full(csv, {})
    assert len(full) == 3
    for column in whole.columns:
        pd.testing.assert_series_equal(full[column], whole[column])


def write_parquet(path: Path, select: str) -> None:
    """Parquet written by DuckDB, so the tests need no pyarrow.

    Uses its own connection, never duckdb.sql(): that shares one default
    connection per process, and a process forked after using it (mutmut runs
    each mutant in a fork) hangs on its next query."""
    import duckdb
    con = duckdb.connect()
    try:
        con.execute(f"COPY ({select}) TO {fullscan._literal(path)} (FORMAT parquet)")
    finally:
        con.close()


TYPED = """SELECT * FROM (VALUES
    (1::INTEGER, 1.5::DOUBLE, true, TIMESTAMP '2024-01-01 10:00:00', 'a'),
    (NULL, NULL, false, NULL, NULL),
    (3, -2.0, true, TIMESTAMP '2024-03-01 00:00:00', 'c')) AS t(i, f, b, t, s)"""


def test_typed_parquet_reads_as_its_csv_export(tmp_path):
    parquet = tmp_path / "t.parquet"
    write_parquet(parquet, TYPED)
    full, _ = open_full(parquet, {})
    sample, info = load_sample(parquet, {"sampling": {"method": "random"}})
    assert info.rows_in_file == 3
    for column in ("i", "f", "b", "t", "s"):
        pd.testing.assert_series_equal(full[column], sample[column])
    assert full["i"].tolist()[0] == 1 and pd.isna(full["i"][1])
    assert full["b"].dtype == bool and full["s"].isna().tolist() == [False, True, False]
    head, _ = load_sample(parquet, {"sampling": {"method": "head", "sample_rows": 2}})
    assert len(head) == 2
    strat, _ = load_sample(parquet, {"sampling": {"method": "stratified", "stratify_by": "s",
                                                  "stratify_unit": "value"}})
    assert len(strat) == 3
    keys = load_columns(parquet, ["S"], {})
    assert keys["s"].tolist()[0] == "a" and pd.isna(keys["s"].tolist()[1])


def test_parquet_without_duckdb_is_a_clear_error(tmp_path, monkeypatch):
    from agent.sampling import SamplingError
    parquet = tmp_path / "t.parquet"
    write_parquet(parquet, "SELECT 1 AS a")
    monkeypatch.setattr(fullscan, "duckdb_available", lambda: False)
    with pytest.raises(SamplingError, match="pip install duckdb"):
        load_sample(parquet, {})


# ---------------------------------------------------------------------------
# FullFrame
# ---------------------------------------------------------------------------

@pytest.fixture
def frame(tmp_path) -> FullFrame:
    csv = tmp_path / "f.csv"
    pd.DataFrame({"a": [1, 2, 3], "b": ["x", "y", "z"], "c": [1.5, None, 2.5]}).to_csv(csv, index=False)
    return open_full(csv, {"execution": {"cache_mb": 0}})[0]


def test_full_frame_answers_what_the_checks_use(frame):
    assert list(frame.columns) == ["a", "b", "c"] and len(frame) == 3 and frame.shape == (3, 3)
    assert not frame.empty and "a" in frame and list(frame) == ["a", "b", "c"]
    assert list(frame.index) == [0, 1, 2]
    assert frame["a"].tolist() == [1, 2, 3]
    sub = frame[["c", "a"]]
    assert isinstance(sub, pd.DataFrame) and list(sub.columns) == ["c", "a"]
    assert frame.take([2, 0])["b"].tolist() == ["z", "x"]
    assert frame.reset_index(drop=True) is frame
    view = frame.select(["b"])
    assert list(view.columns) == ["b"] and len(view) == 3
    assert frame[[]].shape == (3, 0)


def test_full_frame_refuses_everything_else(frame):
    with pytest.raises(AttributeError, match="full-file backend"):
        frame.iloc[0]
    with pytest.raises(AttributeError, match="full-file backend"):
        frame.groupby("a")
    with pytest.raises(KeyError):
        frame["nope"]
    with pytest.raises(KeyError):
        frame[["a", "nope"]]
    with pytest.raises(KeyError):
        frame.select(["nope"])
    with pytest.raises(TypeError):
        frame[0]
    with pytest.raises(TypeError):
        frame.reset_index(drop=False)


def test_full_frame_cache_keeps_only_the_last_column_without_a_budget(frame):
    frame["a"], frame["a"], frame["b"]           # a is kept until b arrives
    assert frame.loads == 2
    frame["b"], frame["a"]
    assert frame.loads == 3


def test_full_frame_cache_keeps_columns_within_the_budget(tmp_path):
    csv = tmp_path / "f.csv"
    pd.DataFrame({"a": range(1000), "b": range(1000), "c": range(1000)}).to_csv(csv, index=False)
    roomy = open_full(csv, {"execution": {"cache_mb": 1}})[0]       # 3 x 8 KB fit
    for _ in range(3):
        roomy["a"], roomy["b"], roomy["c"]
    assert roomy.loads == 3
    tight = open_full(csv, {"execution": {"cache_mb": 0.01}})[0]    # ~10 KB: one column at a time
    for _ in range(2):
        tight["a"], tight["b"], tight["c"]
    assert tight.loads == 6


def test_empty_file(tmp_path):
    csv = tmp_path / "e.csv"
    csv.write_text("a,b\n", encoding="utf-8")
    full, info = open_full(csv, {})
    assert len(full) == 0 and full.empty and info.rows_in_file == 0
    assert full["a"].tolist() == []


def test_temporary_database_is_removed(tmp_path):
    csv = tmp_path / "f.csv"
    csv.write_text("a\n1\n", encoding="utf-8")
    temp = tmp_path / "tmp"
    temp.mkdir()
    full, _ = open_full(csv, {"execution": {"temp_directory": str(temp), "memory_limit": "256MB"}})
    assert any(temp.iterdir())
    full._source.close()
    assert not any(temp.iterdir())


def test_unreadable_file_is_a_full_scan_error(tmp_path):
    bad = tmp_path / "x.parquet"
    bad.write_text("not parquet", encoding="utf-8")
    with pytest.raises(FullScanError, match="DuckDB could not read"):
        open_full(bad, {})


@pytest.mark.parametrize("cfg, message", [
    ({"backend": "spark"}, "execution.backend must be one of"),
    ({"cache_mb": -1}, "cache_mb"),
    ({"cache_mb": True}, "cache_mb"),
    ({"cache_mb": "lots"}, "cache_mb"),
])
def test_bad_execution_config(cfg, message):
    with pytest.raises(FullScanError, match=message):
        execution_config({"execution": cfg})


def test_default_backend_is_pandas():
    assert execution_config({})["backend"] == "pandas"


# ---------------------------------------------------------------------------
# Details found by mutation testing (F6)
# ---------------------------------------------------------------------------

def _setting(full: FullFrame, name: str) -> str:
    return full._source._con.execute(f"SELECT current_setting('{name}')").fetchone()[0]


def test_memory_limit_and_temp_directory_reach_duckdb(tmp_path):
    csv = tmp_path / "f.csv"
    csv.write_text("a\n1\n", encoding="utf-8")
    temp = tmp_path / "spill"
    temp.mkdir()
    full, _ = open_full(csv, {"execution": {"memory_limit": "100MB", "temp_directory": str(temp)}})
    default, _ = open_full(csv, {})
    assert _setting(full, "memory_limit") != _setting(default, "memory_limit")
    assert _setting(full, "memory_limit").startswith(("95", "100"))   # DuckDB reports MiB
    assert _setting(full, "temp_directory") == str(temp)
    # The copy of the file lives on disk in its own folder, so it can be larger than memory.
    folder = Path(full._source._dir)
    assert folder.parent == temp and folder.name.startswith("dq_fullscan_")
    assert (folder / "scan.duckdb").is_file()


def test_close_releases_everything_and_can_run_twice(tmp_path):
    csv = tmp_path / "f.csv"
    csv.write_text("a\n1\n", encoding="utf-8")
    source = open_full(csv, {})[0]._source
    folder = Path(source._dir)
    source.close()
    assert source._con is None and not folder.exists()
    source.close()                                   # nothing left: no error


def test_quotes_in_paths_and_column_names(tmp_path):
    folder = tmp_path / "it's here"
    folder.mkdir()
    csv = folder / "o'brien.csv"
    pd.DataFrame({'say "hi"': ["x", "y"], "plain": [1, 2]}).to_csv(csv, index=False)
    full, _ = open_full(csv, {})
    assert list(full.columns) == ['say "hi"', "plain"]
    assert full['say "hi"'].tolist() == ["x", "y"]
    assert full._source.typed(['say "hi"', "plain"]).values.tolist() == [["x", 1], ["y", 2]]
    parquet = folder / "it's.parquet"
    write_parquet(parquet, f"SELECT * FROM read_csv({fullscan._literal(csv)}, all_varchar=true)")
    chunks = list(fullscan.raw_chunks(parquet, 100, usecols=['say "hi"', "plain"]))
    assert pd.concat(chunks).values.tolist() == [["x", "1"], ["y", "2"]]


def test_a_single_row_file(tmp_path):
    csv = tmp_path / "one.csv"
    csv.write_text("a,b\n7,x\n", encoding="utf-8")
    full, info = open_full(csv, {})
    assert full["a"].tolist() == [7] and full["b"].tolist() == ["x"]
    assert (info.sample_rows, info.rows_sampled, info.rows_in_file) == (1, 1, 1)


def test_raw_chunks_of_a_header_only_file_keep_the_columns(tmp_path):
    parquet = tmp_path / "empty.parquet"
    write_parquet(parquet, "SELECT 1 AS a, 'x' AS b WHERE false")
    for usecols, names in ((None, ["a", "b"]), (["b"], ["b"])):
        chunks = list(fullscan.raw_chunks(parquet, 100, usecols=usecols))
        assert len(chunks) == 1 and chunks[0].empty
        assert list(chunks[0].columns) == names
        assert all(chunks[0][c].dtype == object for c in names)


def test_raw_chunks_come_in_blocks_of_2048_rows(tmp_path):
    parquet = tmp_path / "big.parquet"
    write_parquet(parquet, "SELECT range AS a FROM range(10000)")
    sizes = [len(c) for c in fullscan.raw_chunks(parquet, 5000)]    # 5000 rounds up to 3 x 2048
    assert sizes == [6144, 3856]
    sizes = [len(c) for c in fullscan.raw_chunks(parquet, 100)]     # at least one block
    assert sizes[0] == 2048 and sum(sizes) == 10000


def test_parse_text_returns_exactly_the_columns_given():
    raw = pd.DataFrame({"a": ["1", "2"], "b": ["x", ""]}, dtype=object)
    typed = fullscan.parse_text(raw, {})
    assert list(typed.columns) == ["a", "b"] and typed["a"].tolist() == [1, 2]


def test_a_view_shares_the_cache_of_its_frame(frame):
    frame["a"]
    view = frame.select(["a", "b"])
    view["a"]
    assert view.loads == 0                           # already loaded by the frame
    view["b"]
    assert frame["b"] is view["b"] and frame.loads == 1


def test_the_cache_measures_text_at_its_real_size(tmp_path):
    """String columns count their characters, not just their pointers, so a
    budget that fits the pointers but not the text keeps one column."""
    csv = tmp_path / "t.csv"
    text = pd.DataFrame({"a": ["x" * 200] * 2000, "b": ["y" * 200] * 2000})
    text.to_csv(csv, index=False)
    shallow = sum(int(text[c].memory_usage(index=False, deep=False)) for c in text)
    deep = sum(int(text[c].memory_usage(index=False, deep=True)) for c in text)
    assert shallow * 4 < deep
    full = open_full(csv, {"execution": {"cache_mb": (shallow * 2) / 1024 / 1024}})[0]
    full["a"], full["b"], full["a"]
    assert full.loads == 3


def test_reset_index_defaults_to_drop(frame):
    assert frame.reset_index() is frame


def test_duckdb_available_is_false_when_the_package_is_missing(monkeypatch):
    import sys
    assert fullscan.duckdb_available()
    monkeypatch.setitem(sys.modules, "duckdb", None)                 # import duckdb now fails
    assert not fullscan.duckdb_available()


# ---------------------------------------------------------------------------
# load_data and the runner
# ---------------------------------------------------------------------------

def test_load_data_falls_back_to_the_sample_without_duckdb(tmp_path, monkeypatch):
    csv = tmp_path / "d.csv"
    clean_dataset(50).to_csv(csv, index=False)
    monkeypatch.setattr(fullscan, "duckdb_available", lambda: False)
    frame, info, note = load_data(csv, {"execution": {"backend": "duckdb"}})
    assert isinstance(frame, pd.DataFrame) and info.method == "random"
    assert "duckdb package is not installed" in note
    frame, info, note = load_data(csv, {})
    assert isinstance(frame, pd.DataFrame) and note is None


def write_project(tmp: Path) -> Path:
    config = write_defects(tmp)
    config["review"] = {"mode": "off"}
    config["html_report"] = {"enabled": False}
    config["json_output"] = {"reports_dir": str(tmp / "reports")}
    path = tmp / "agent_config.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return path


def test_runner_backend_flag_and_compare_script(tmp_path, capsys, monkeypatch):
    from ci import compare_backends
    path = write_project(tmp_path)
    assert run_agent(["--config", str(path)]) == 0
    assert run_agent(["--config", str(path), "--backend", "duckdb"]) == 0
    out = capsys.readouterr().out
    assert "Sample: all 400 rows (full file, DuckDB backend)" in out
    records = sorted((tmp_path / "reports").rglob("data_quality_run_*.json"))
    methods = [json.loads(p.read_text())["sampling"]["method"] for p in records]
    assert sorted(methods) == ["full", "random"]
    assert compare_backends.main(["--reports-dir", str(records[0].parent)]) == 0
    assert "Backends agree on all 9 tasks" in capsys.readouterr().out


def test_compare_script_reports_a_difference(tmp_path, capsys):
    from ci import compare_backends
    base = {"sampling": {"method": "random", "rows_in_file": 10, "rows_sampled": 10},
            "tasks": {"t": {"summary": {"x": 1}, "report_path": "a"}}}
    other = {"sampling": {"method": "full"}, "tasks": {"t": {"summary": {"x": 2}, "report_path": "b"}}}
    assert compare_backends.compare(base, copy.deepcopy({**other, "tasks": {"t": {"summary": {"x": 1}}}})) == []
    assert compare_backends.compare(base, other) == ["t: differs in summary"]
    partial = {**base, "sampling": {"method": "random", "rows_in_file": 20, "rows_sampled": 10}}
    assert "read 10 of 20 rows" in compare_backends.compare(partial, other)[0]
    (tmp_path / "data_quality_run_1.json").write_text(json.dumps(base), encoding="utf-8")
    assert compare_backends.main(["--reports-dir", str(tmp_path)]) == 2
    (tmp_path / "data_quality_run_2.json").write_text(json.dumps(other), encoding="utf-8")
    assert compare_backends.main(["--reports-dir", str(tmp_path)]) == 1
    assert "Backends disagree" in capsys.readouterr().out


def test_runner_warns_and_uses_the_sample_without_duckdb(tmp_path, capsys, monkeypatch):
    path = write_project(tmp_path)
    monkeypatch.setattr(fullscan, "duckdb_available", lambda: False)
    assert run_agent(["--config", str(path), "--backend", "duckdb"]) == 0
    captured = capsys.readouterr()
    assert "WARNING: execution.backend is duckdb but the duckdb package is not installed" in captured.err
    assert "Sample: all 400 rows (file has no more than" in captured.out


def test_runner_rejects_a_bad_backend_in_config(tmp_path, capsys):
    path = write_project(tmp_path)
    config = yaml.safe_load(path.read_text())
    config["execution"] = {"backend": "spark"}
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    assert run_agent(["--config", str(path)]) == 1
    assert "execution.backend must be one of" in capsys.readouterr().err


def test_run_records_in_the_same_second_do_not_overwrite(tmp_path):
    from agent.report.json_report import run_record_path
    first = run_record_path(tmp_path, "20261203_120000")
    first.write_text("{}", encoding="utf-8")
    second = run_record_path(tmp_path, "20261203_120000")
    second.write_text("{}", encoding="utf-8")
    third = run_record_path(tmp_path, "20261203_120000")
    assert (first.name, second.name, third.name) == (
        "data_quality_run_20261203_120000.json", "data_quality_run_20261203_120000_2.json",
        "data_quality_run_20261203_120000_3.json")
    assert sorted([second.name, first.name]) == [first.name, second.name]     # newest sorts last
