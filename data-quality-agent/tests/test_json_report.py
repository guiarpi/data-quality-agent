"""The JSON run record and the CI checks that read it (backlog P2.1)."""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from agent.report.json_report import (
    SCHEMA_VERSION, RunRecordError, build_run_record, config_hash, latest_run_record,
    load_run_record, to_jsonable, write_run_record,
)
from agent.runner import TASK_FACTORIES
from agent.runner import main as run_agent
from agent.sampling import SampleInfo
from agent.tasks.base_task import TaskResult
from tests.fixtures import write_adversarial
from tests.helpers import run_all

RUN_AT = dt.datetime(2026, 12, 2, 12, 0, 0, tzinfo=dt.timezone.utc)


# ── Conversion to strict JSON ───────────────────────────────────────────────


@pytest.mark.parametrize("value, expected", [
    (np.int64(7), 7),
    (np.float32(0.5), 0.5),
    (np.bool_(True), True),
    (float("nan"), None),
    (np.float64("nan"), None),
    (float("inf"), "Infinity"),
    (-np.inf, "-Infinity"),
    (pd.NaT, None),
    (pd.NA, None),
    (pd.Timestamp("2024-01-05 10:00", tz="UTC"), "2024-01-05T10:00:00+00:00"),
    (dt.date(2024, 1, 5), "2024-01-05"),
    (pd.Timedelta(hours=1), "0 days 01:00:00"),
    (Path("a/b.csv"), "a/b.csv"),
    ({"b", "a"}, ["a", "b"]),
    ((1, np.int8(2)), [1, 2]),
    (np.array([1.5, np.nan]), [1.5, None]),
    (pd.Series([1, 2]), [1, 2]),
    ({1: {"x": np.float64(2.0)}}, {"1": {"x": 2.0}}),
    (True, True),
    ("café ☕", "café ☕"),
    (None, None),
])
def test_to_jsonable(value, expected):
    out = to_jsonable(value)
    assert out == expected and type(out) is type(expected)
    json.dumps(out, allow_nan=False)


def test_dataclasses_and_unknown_objects():
    info = SampleInfo("random", 42, 100, 100, 250)
    assert to_jsonable(info)["rows_in_file"] == 250
    assert to_jsonable(object.__new__(type("Odd", (), {"__str__": lambda s: "odd"}))) == "odd"


def test_config_hash_ignores_key_order_but_not_values():
    a = {"x": {"p": 1, "q": [1, 2]}, "y": "z"}
    b = {"y": "z", "x": {"q": [1, 2], "p": 1}}
    assert config_hash(a) == config_hash(b)
    assert len(config_hash(a)) == 64
    assert config_hash(a) != config_hash({**a, "y": "w"})


# ── The record ──────────────────────────────────────────────────────────────


def fake_results() -> list[tuple[str, TaskResult]]:
    return [
        ("missing_values", TaskResult(
            ok=True, message="done", report_path=Path("/r/mv.md"),
            findings={"high_null_count": 1, "suppressed_by_learnings_count": 2, "resurfaced_count": 1},
            raw_findings={"high_null": [{"column": "a", "null_rate": np.float64(0.6)}]})),
        ("data_types", TaskResult(ok=True, findings={"columns_profiled": 3}, raw_findings={})),
    ]


def test_record_layout():
    info = SampleInfo("random", 42, 10, 10, 50)
    record = build_run_record(task_results=fake_results(), config={"a": 1}, sample_info=info,
                              run_at=RUN_AT, csv_path=Path("/d/x.csv"), config_path=Path("/c/cfg.yaml"))
    assert record["schema_version"] == SCHEMA_VERSION == 1
    assert record["run_at"] == "2026-12-02T12:00:00+00:00"
    assert record["config_hash"] == config_hash({"a": 1})
    assert record["config_path"] == "/c/cfg.yaml" and record["csv_path"] == "/d/x.csv"
    assert record["sampling"] == {"method": "random", "seed": 42, "sample_rows": 10, "rows_sampled": 10,
                                  "rows_in_file": 50, "stratify_by": None, "stratify_unit": None,
                                  "strata": None, "description": info.describe()}
    assert record["task_order"] == ["missing_values", "data_types"]
    mv = record["tasks"]["missing_values"]
    assert mv == {"ok": True, "message": "done", "report_path": "/r/mv.md",
                  "summary": {"high_null_count": 1, "suppressed_by_learnings_count": 2,
                              "resurfaced_count": 1},
                  "suppressed": 2, "resurfaced": 1,
                  "findings": {"high_null": [{"column": "a", "null_rate": 0.6}]}}
    dt_task = record["tasks"]["data_types"]
    assert (dt_task["suppressed"], dt_task["resurfaced"], dt_task["report_path"]) == (0, 0, None)


def test_run_at_is_written_in_utc():
    local = RUN_AT.astimezone(dt.timezone(dt.timedelta(hours=-5)))
    record = build_run_record(task_results=[], config={}, sample_info=None, run_at=local)
    assert record["run_at"] == "2026-12-02T12:00:00+00:00"
    assert record["sampling"] is None and record["tasks"] == {}


def test_write_and_load_round_trip(tmp_path):
    record = build_run_record(task_results=fake_results(), config={}, sample_info=None, run_at=RUN_AT)
    path = write_run_record(tmp_path / "nested" / "data_quality_run_20261202_120000.json", record)
    assert load_run_record(path) == record
    assert path.read_text(encoding="utf-8").endswith("}\n")


def test_load_rejects_other_files(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(RunRecordError, match="cannot read run record"):
        load_run_record(bad)
    bad.write_text(json.dumps({"schema_version": 99}), encoding="utf-8")
    with pytest.raises(RunRecordError, match="schema_version 99, expected 1"):
        load_run_record(bad)
    bad.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(RunRecordError, match="schema_version None"):
        load_run_record(bad)
    with pytest.raises(RunRecordError):
        load_run_record(tmp_path / "missing.json")


def test_latest_run_record_picks_the_newest(tmp_path):
    assert latest_run_record(tmp_path) is None
    for stamp in ("20261202_090000", "20261202_120000", "20261201_235959"):
        (tmp_path / f"data_quality_run_{stamp}.json").write_text("{}", encoding="utf-8")
    (tmp_path / "data_quality_dashboard_20261203_000000.html").write_text("", encoding="utf-8")
    assert latest_run_record(tmp_path).name == "data_quality_run_20261202_120000.json"


def test_real_tasks_on_hostile_data_give_strict_json(env, tmp_path):
    """Infinities, 1e308, NaN, unicode and mixed dates all survive serialisation."""
    csv_path, dict_path = write_adversarial(tmp_path)
    results = run_all(env, csv_path, dict_path)
    record = build_run_record(task_results=list(results.items()), config=env["config"],
                              sample_info=None, run_at=RUN_AT)
    text = json.dumps(record, allow_nan=False, ensure_ascii=False)
    assert "Infinity" in text and "北京" in text
    for name, result in results.items():
        assert record["tasks"][name]["summary"] == to_jsonable(result.findings)


# ── Through the runner ──────────────────────────────────────────────────────


def write_project(env, **extra) -> Path:
    tmp = env["tmp"]
    pd.DataFrame({"amount": range(40), "score": [5] * 38 + [99, 98]}).to_csv(env["csv_path"], index=False)
    config = {**env["config"], "review": {"mode": "off"}, "html_report": {"enabled": False}, **extra}
    config_path = tmp / "agent_config.yaml"
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return config_path


def test_runner_writes_the_run_record(env):
    config_path = write_project(env)
    with contextlib.redirect_stdout(io.StringIO()) as out:
        assert run_agent(["--config", str(config_path)]) == 0
    path = latest_run_record(env["tmp"] / "reports")
    assert f"[json_output] Run record: {path}" in out.getvalue()
    record = load_run_record(path)
    assert record["config_path"] == str(config_path.resolve())
    assert record["csv_path"] == str(env["csv_path"].resolve())
    assert record["config_hash"] == config_hash(yaml.safe_load(config_path.read_text()))
    assert record["sampling"]["rows_in_file"] == 40
    assert record["task_order"] == list(TASK_FACTORIES) and set(record["tasks"]) == set(record["task_order"])
    iv = record["tasks"]["impossible_values"]
    assert iv["summary"]["rules_with_violations"] == 1
    [row] = iv["findings"]["impossible_values"]
    assert (row["label"], row["violation_count"], row["violation_rate"]) == ("score_range", 2, 0.05)
    assert path.name == f"data_quality_run_{record['run_at'][:19].replace('-', '').replace(':', '').replace('T', '_')}.json"


def test_runner_skips_the_record_when_disabled(env):
    config_path = write_project(env, json_output={"enabled": False})
    with contextlib.redirect_stdout(io.StringIO()) as out:
        assert run_agent(["--config", str(config_path)]) == 0
    assert latest_run_record(env["tmp"] / "reports") is None
    assert "[json_output]" not in out.getvalue()


def test_run_reports_dir_falls_back_to_the_data_dictionary_setting(tmp_path):
    from agent.runner import _run_reports_dir

    no_reports = [("x", TaskResult(ok=True))]
    got = _run_reports_dir(no_reports, {"data_dictionary": {"reports_dir": "out/r"}}, tmp_path)
    assert got == (tmp_path / "out" / "r").resolve() and got.is_dir()
    assert _run_reports_dir(no_reports, {}, tmp_path) == (tmp_path / "outputs" / "reports").resolve()
    with_report = [("x", TaskResult(ok=True)), ("y", TaskResult(ok=True, report_path=tmp_path / "a" / "r.md"))]
    assert _run_reports_dir(with_report, {}, tmp_path) == tmp_path / "a"


# ── The quality gate reads the record ───────────────────────────────────────


def gate_record(**overrides) -> dict:
    from ci.quality_gate import THRESHOLDS

    tasks = {task: {"summary": {key: lo for key, (lo, _) in metrics.items()}}
             for task, metrics in THRESHOLDS.items()}
    for dotted, value in overrides.items():
        task, key = dotted.split("__")
        if value is None:
            tasks[task]["summary"].pop(key)
        else:
            tasks[task]["summary"][key] = value
    return {"schema_version": SCHEMA_VERSION, "tasks": tasks}


def gate(record) -> tuple[int, list[str]]:
    from ci.quality_gate import check

    with contextlib.redirect_stdout(io.StringIO()):
        return check(record)


def test_gate_passes_at_the_minimums():
    from ci.quality_gate import THRESHOLDS

    checked, failures = gate(gate_record())
    assert (checked, failures) == (sum(len(m) for m in THRESHOLDS.values()), [])


@pytest.mark.parametrize("override, message", [
    ({"missing_values__always_null_count": 0}, "missing_values.always_null_count = 0 is below minimum 1"),
    ({"missing_values__always_null_count": 2}, "missing_values.always_null_count = 2 exceeds maximum 1"),
    ({"outliers__numeric_columns_with_outliers": None}, "outliers: summary has no count 'numeric_columns_with_outliers'"),
    ({"outliers__numeric_columns_with_outliers": True}, "outliers: summary has no count"),
    ({"outliers__numeric_columns_with_outliers": "1"}, "outliers: summary has no count"),
])
def test_gate_failures(override, message):
    _, failures = gate(gate_record(**override))
    assert len(failures) == 1 and failures[0].startswith(message)


def test_gate_fails_when_a_task_is_missing():
    record = gate_record()
    del record["tasks"]["outliers"]
    checked, failures = gate(record)
    from ci.quality_gate import THRESHOLDS

    assert failures == ["outliers: task not found in the run record"]
    assert checked == sum(len(m) for task, m in THRESHOLDS.items() if task != "outliers")


def test_gate_cli(tmp_path, capsys):
    from ci import quality_gate

    assert quality_gate.main(["--reports-dir", str(tmp_path)]) == 1
    assert "no data_quality_run_*.json" in capsys.readouterr().err
    path = tmp_path / "data_quality_run_20261202_120000.json"
    path.write_text(json.dumps(gate_record()), encoding="utf-8")
    assert quality_gate.main(["--reports-dir", str(tmp_path)]) == 0
    path.write_text(json.dumps(gate_record(missing_values__high_null_count=0)), encoding="utf-8")
    assert quality_gate.main(["--run-json", str(path)]) == 1
    path.write_text(json.dumps({"schema_version": 2}), encoding="utf-8")
    assert quality_gate.main(["--run-json", str(path)]) == 1
    assert "expected 1" in capsys.readouterr().err


# ── The recall check reads the record ───────────────────────────────────────


def recall(tmp_path, record: dict, defects: list[dict], rows: int = 40) -> tuple[int, str]:
    from ci import check_recall

    manifest = tmp_path / "planted.json"
    manifest.write_text(json.dumps({"rows": rows, "defects": defects}), encoding="utf-8")
    run = tmp_path / "run.json"
    run.write_text(json.dumps(record), encoding="utf-8")
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = check_recall.main(["--manifest", str(manifest), "--run-json", str(run)])
    return code, out.getvalue() + err.getvalue()


RECALL_RECORD = {
    "schema_version": SCHEMA_VERSION,
    "sampling": {"rows_in_file": 40},
    "tasks": {"missing_values": {"findings": {"always_null": ["GONE"], "high_null": []}}},
}
ALWAYS_NULL = {"id": "mv-1", "task": "missing_values", "defect": "always_null", "column": "gone"}
HIGH_NULL = {"id": "mv-2", "task": "missing_values", "defect": "high_null", "column": "half"}


def test_recall_reads_findings_from_the_record(tmp_path):
    code, out = recall(tmp_path, RECALL_RECORD, [ALWAYS_NULL])
    assert code == 0 and "1/1 planted defects detected" in out
    code, out = recall(tmp_path, RECALL_RECORD, [ALWAYS_NULL, HIGH_NULL])
    assert code == 1 and "❌ MISSED  mv-2" in out and "1/2 planted defects detected" in out


def test_recall_rejects_a_run_on_another_csv(tmp_path):
    code, out = recall(tmp_path, RECALL_RECORD, [ALWAYS_NULL], rows=2000)
    assert code == 1 and "a CSV of 40 rows but the manifest describes 2000" in out


def test_recall_requires_every_task_in_the_record(tmp_path):
    defect = {"id": "o-1", "task": "outliers", "defect": "numeric_outlier", "column": "x"}
    code, out = recall(tmp_path, RECALL_RECORD, [defect])
    assert code == 1 and "task(s) not in the run record: ['outliers']" in out


def test_recall_without_a_record(tmp_path):
    from ci import check_recall

    manifest = tmp_path / "planted.json"
    manifest.write_text(json.dumps({"rows": 1, "defects": [ALWAYS_NULL]}), encoding="utf-8")
    err = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
        assert check_recall.main(["--manifest", str(manifest), "--reports-dir", str(tmp_path)]) == 1
    assert "no data_quality_run_*.json" in err.getvalue()
