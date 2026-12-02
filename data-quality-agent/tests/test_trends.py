"""Trend tracking across runs (backlog P2.2)."""
from __future__ import annotations

import contextlib
import copy
import io
import json
from pathlib import Path

import pandas as pd
import pytest
import yaml

from agent.report import trends as tr
from agent.report.json_report import SCHEMA_VERSION, latest_run_record, load_run_record
from agent.report.trend_chart import MAX_TILES, render_trends_html, sparkline
from agent.report.trends import Change, compare, trends_config
from agent.runner import main as run_agent

CFG = trends_config({})


def record(run_at="2026-12-01T09:00:00+00:00", null_rate=0.1, high_null=("notes",), columns=("id", "notes"),
           violation=None, types=None, config_hash="h1", sampling=None, csv="/d/x.csv") -> dict:
    tasks = {
        "data_dictionary": {"summary": {"missing_definition_count": 0},
                            "findings": {"csv_columns": list(columns), "missing_defs": [],
                                         "extra_dict_vars": [], "inconsistencies": []}},
        "missing_values": {"summary": {"high_null_count": len(high_null)},
                           "findings": {"null_profile": [{"column": c, "null_rate": null_rate if c == "notes" else 0.0}
                                                         for c in columns],
                                        "always_null": [],
                                        "high_null": [{"column": c, "null_rate": null_rate} for c in high_null]}},
        "data_types": {"summary": {}, "findings": {"profiles": [
            {"column": c, "semantic_type": (types or {}).get(c, "categorical"), "distinct_values": 3}
            for c in columns]}},
    }
    if violation is not None:
        tasks["impossible_values"] = {"summary": {"rules_with_violations": 1}, "findings": {"impossible_values": [
            {"label": "score_range", "rule_type": "range", "violation_rate": violation}]}}
    return {"schema_version": SCHEMA_VERSION, "run_at": run_at, "csv_path": csv, "config_hash": config_hash,
            "sampling": sampling or {"method": "random", "seed": 42, "sample_rows": 100}, "tasks": tasks}


# ── Metrics, findings, alert rule ───────────────────────────────────────────


def test_metrics_and_findings_of_a_record():
    r = record(violation=0.2)
    m = tr.metrics_of(r)
    assert m["missing_values.null_rate[notes]"] == 0.1
    assert m["missing_values.high_null_count"] == 1
    assert m["data_types.distinct_values[id]"] == 3
    assert m["impossible_values.violation_rate[score_range]"] == 0.2
    assert tr.findings_of(r) == {"missing_values.high_null[notes]", "impossible_values.range[score_range]"}
    assert tr.columns_of(r) == ["id", "notes"]


def test_non_numeric_and_non_finite_values_are_ignored():
    r = record()
    r["tasks"]["missing_values"]["summary"].update({"flag": True, "label": "x", "inf": float("inf")})
    m = tr.metrics_of(r)
    assert not {"missing_values.flag", "missing_values.label", "missing_values.inf"} & m.keys()


@pytest.mark.parametrize("key, kind", [
    ("missing_values.null_rate[a]", "rate"), ("outliers.numeric_outlier_rate[x]", "rate"),
    ("missing_values.high_null_count", "count"), ("categorical_cleaning.issue_count[c]", "count"),
    ("data_types.distinct_values[rate_col]", "count"),
])
def test_kind_of(key, kind):
    assert tr.kind_of(key) == kind


@pytest.mark.parametrize("key, before, after, alert", [
    ("t.null_rate[a]", 0.10, 0.15, True),     # +50%, +5 pts: both thresholds met exactly
    ("t.null_rate[a]", 0.10, 0.149, False),   # +49%
    ("t.null_rate[a]", 0.004, 0.008, False),  # +100% but under 1 pt
    ("t.null_rate[a]", 0.0, 0.01, True),      # from zero: absolute rule only
    ("t.null_rate[a]", 0.0, 0.009, False),
    ("t.null_rate[a]", 0.40, 0.10, True),     # improvements are flagged too
    ("t.x_count", 2, 3, True),                # +1, +50%
    ("t.x_count", 10, 11, False),             # +10%
])
def test_alert_rule(key, before, after, alert):
    assert Change(key, before, after).is_alert(CFG) is alert


def test_configured_thresholds_merge_with_defaults():
    cfg = trends_config({"trends": {"relative_threshold": 0.1, "min_absolute_change": {"count": 5}}})
    assert cfg["min_absolute_change"] == {"rate": 0.01, "count": 5}
    assert Change("t.x_count", 100, 104).is_alert(cfg) is False
    assert Change("t.x_count", 10, 15).is_alert(cfg) is True
    assert cfg["enabled"] is True and cfg["history"] == 10


# ── Comparison ──────────────────────────────────────────────────────────────


def test_no_previous_run():
    t = compare(record(), None, CFG)
    assert t["previous_run_at"] is None and t["changes"] == [] and t["alerts"] == 0


def test_compare_two_runs():
    before = record(null_rate=0.1, high_null=(), columns=("id", "notes", "old"), violation=0.2)
    after = record(run_at="2026-12-02T09:00:00+00:00", null_rate=0.6, high_null=("notes",),
                   columns=("id", "notes", "new"), types={"id": "identifier"}, config_hash="h2")
    before["tasks"]["missing_values"]["findings"]["high_null"].append({"column": "old", "null_rate": 0.9})
    t = compare(after, before, CFG)
    by_key = {c["key"]: c for c in t["changes"]}
    nr = by_key["missing_values.null_rate[notes]"]
    assert (nr["before"], nr["after"], nr["kind"], nr["alert"]) == (0.1, 0.6, "rate", True)
    assert nr["absolute"] == pytest.approx(0.5) and nr["relative"] == pytest.approx(5.0)
    assert "data_types.distinct_values[id]" not in by_key          # unchanged
    assert t["alerts"] == sum(c["alert"] for c in t["changes"])
    assert t["new_findings"] == ["missing_values.high_null[notes]"]
    # The violation is gone (resolved); the finding on the removed column is not "resolved".
    assert t["resolved_findings"] == ["impossible_values.range[score_range]"]
    assert (t["columns_added"], t["columns_removed"]) == (["new"], ["old"])
    assert t["type_changes"] == [{"column": "id", "before": "categorical", "after": "identifier"}]
    assert t["config_changed"] is True and t["sampling_changed"] is False
    assert t["previous_run_at"] == "2026-12-01T09:00:00+00:00"


def test_sampling_change_is_noted():
    t = compare(record(sampling={"method": "head"}), record(), CFG)
    assert t["sampling_changed"] is True and t["config_changed"] is False


def test_load_history(tmp_path):
    def put(stamp, rec):
        (tmp_path / f"data_quality_run_{stamp}.json").write_text(json.dumps(rec), encoding="utf-8")

    for day in range(1, 6):
        put(f"202612{day:02d}_090000", record(run_at=f"2026-12-{day:02d}T09:00:00+00:00"))
    put("20261206_090000", record(run_at="2026-12-06T09:00:00+00:00", csv="/other.csv"))
    put("20261207_090000", {"schema_version": 99})
    (tmp_path / "data_quality_run_20261208_090000.json").write_text("{broken", encoding="utf-8")
    history = tr.load_history(tmp_path, "/d/x.csv", limit=3)
    assert [r["run_at"][:10] for r in history] == ["2026-12-03", "2026-12-04", "2026-12-05"]
    assert len(tr.load_history(tmp_path, None, limit=10)) == 6
    assert tr.series(history, record(run_at="now", null_rate=0.5), "missing_values.null_rate[notes]") == \
        [0.1, 0.1, 0.1, 0.5]


# ── Markdown ────────────────────────────────────────────────────────────────


def test_markdown_section_without_history():
    text = tr.markdown_section(compare(record(), None, CFG), "missing_values")
    assert "## Changes since last run" in text and "_No earlier run of this CSV to compare with._" in text


def test_markdown_section_with_changes():
    t = compare(record(run_at="2026-12-02T10:30:00+00:00", null_rate=0.25, config_hash="h2"),
                record(null_rate=0.1, high_null=()), CFG)
    text = tr.markdown_section(t, "missing_values")
    assert "Compared with the run of 2026-12-01 09:00 UTC — note: the configuration has changed since then." in text
    assert "| null rate — `notes` | 10.0% | 25.0% | +15.0 pts (+150%) | ⚠ |" in text
    assert "| high null count | 0 | 1 | +1 (new from 0) | ⚠ |" in text
    assert "**New findings:** high null — `notes`" in text
    assert "_No changes._" in tr.markdown_section(t, "outliers")


def test_markdown_structure_changes():
    t = compare(record(columns=("id", "new"), types={"id": "identifier"}), record(columns=("id", "old")), CFG)
    dd = tr.markdown_section(t, "data_dictionary")
    assert "**Columns added to the CSV:** `new`" in dd and "**Columns removed from the CSV:** `old`" in dd
    assert "**Detected type changed:** `id` categorical → identifier" in tr.markdown_section(t, "data_types")


@pytest.mark.parametrize("change, text", [
    ({"key": "t.null_rate[a]", "kind": "rate", "absolute": -0.05, "relative": -0.5}, "−5.0 pts (−50%)"),
    ({"key": "t.x_count", "kind": "count", "absolute": 3.0, "relative": None}, "+3 (new from 0)"),
    ({"key": "t.x_count", "kind": "count", "absolute": 1.5, "relative": 0.25}, "+1.50 (+25%)"),
])
def test_fmt_change(change, text):
    assert tr.fmt_change(change) == text


def test_append_to_reports(tmp_path):
    report = tmp_path / "r.md"
    report.write_text("# Report\n", encoding="utf-8")
    holder = type("R", (), {"report_path": report})()
    tr.append_to_reports(compare(record(), None, CFG), [("missing_values", holder), ("x", object())])
    assert report.read_text(encoding="utf-8").startswith("# Report\n\n## Changes since last run")


# ── Dashboard ───────────────────────────────────────────────────────────────


def test_sparkline_draws_lines_points_and_gaps():
    svg = sparkline([0.1, None, 0.2, 0.3], ["r1", "r2", "r3", "r4"], "t.null_rate[a]")
    [line] = [s for s in svg.split("<polyline")[1:]]
    assert line.count(",") == 2                         # r3–r4 only: the gap isolates r1
    assert svg.count("<circle") == 3
    assert svg.count('class="now"') == 1 and "<title>r4: 30.0%</title>" in svg
    assert 'aria-label="null rate — `a` over the last 4 runs: 10.0%, —, 20.0%, 30.0%"' in svg
    split = sparkline([1, 2, None, 3, 4], list("abcde"), "t.x_count")
    assert split.count("<polyline") == 2
    assert sparkline([None, None], ["a", "b"], "t.x_count") == ""
    flat = sparkline([2, 2], ["a", "b"], "t.x_count")
    assert 'cy="20.0"' in flat                           # flat series sits mid-height


def test_trends_html():
    assert render_trends_html(record(), [], CFG) == ""                     # trends not computed
    first = record()
    first["trends"] = compare(first, None, CFG)
    assert "Trends appear from the second run." in render_trends_html(first, [], CFG)

    prev = record(columns=("id", "notes", "<b>x</b>"))
    now = record(run_at="2026-12-02T09:00:00+00:00", null_rate=0.5)
    now["trends"] = compare(now, prev, CFG)
    page = render_trends_html(now, [prev], CFG)
    assert 'id="trends"' in page and "⚠</span> alert" in page
    assert "Column removed: &lt;b&gt;x&lt;/b&gt;" in page and "<b>x</b>" not in page
    assert "Lines show the last 2 runs." in page


def test_trends_html_caps_the_tiles():
    prev, now = record(), record(run_at="2026-12-02T09:00:00+00:00")
    for i in range(MAX_TILES + 5):
        prev["tasks"]["missing_values"]["summary"][f"m{i}_count"] = 1
        now["tasks"]["missing_values"]["summary"][f"m{i}_count"] = 2
    now["trends"] = compare(now, prev, CFG)
    page = render_trends_html(now, [prev], CFG)
    assert page.count('class="trend-tile"') == MAX_TILES
    assert f"Showing the {MAX_TILES} largest changes" in page


# ── Through the runner ──────────────────────────────────────────────────────


def project(env, **extra) -> Path:
    config = {**env["config"], "review": {"mode": "off"}, **extra}
    path = env["tmp"] / "agent_config.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return path


def write_csv(env, n_null: int) -> None:
    pd.DataFrame({"amount": range(40), "notes": [None] * n_null + ["x"] * (40 - n_null),
                  "score": [5] * 40}).to_csv(env["csv_path"], index=False)


def agent(config_path: Path) -> str:
    with contextlib.redirect_stdout(io.StringIO()) as out:
        assert run_agent(["--config", str(config_path)]) == 0
    return out.getvalue()


def test_runner_compares_with_the_previous_run(env, monkeypatch):
    config_path = project(env)
    write_csv(env, 4)
    assert "[trends] No earlier run of this CSV to compare with." in agent(config_path)
    first = latest_run_record(env["tmp"] / "reports")

    # Distinct file names: runs within one second would share a stamp.
    first.rename(first.with_name("data_quality_run_20000101_000000.json"))
    write_csv(env, 6)                       # notes: 10% → 15% null
    agent(config_path)
    second_path = latest_run_record(env["tmp"] / "reports")
    second = second_path.rename(second_path.with_name("data_quality_run_20000102_000000.json"))

    write_csv(env, 24)                      # notes: 15% → 60% null
    out = agent(config_path)
    rec = load_run_record(latest_run_record(env["tmp"] / "reports"))
    t = rec["trends"]
    assert t["previous_run_at"] == load_run_record(second)["run_at"]        # the latest, not the oldest
    by_key = {c["key"]: c for c in t["changes"]}
    assert by_key["missing_values.null_rate[notes]"]["alert"] is True
    assert "missing_values.high_null[notes]" in t["new_findings"]
    assert f"[trends] Since {t['previous_run_at']}:" in out
    mv_report = Path(rec["tasks"]["missing_values"]["report_path"]).read_text(encoding="utf-8")
    assert "| null rate — `notes` | 15.0% | 60.0% |" in mv_report
    dashboards = sorted((env["tmp"] / "reports").glob("data_quality_dashboard_*.html"))
    assert 'id="trends"' in dashboards[-1].read_text(encoding="utf-8")


def test_runner_without_trends(env):
    config_path = project(env, trends={"enabled": False})
    write_csv(env, 4)
    out = agent(config_path)
    rec = load_run_record(latest_run_record(env["tmp"] / "reports"))
    assert "trends" not in rec and "[trends]" not in out
    report = Path(rec["tasks"]["missing_values"]["report_path"]).read_text(encoding="utf-8")
    assert "Changes since last run" not in report


# ── Quality gate on trends ──────────────────────────────────────────────────


def test_gate_trend_alerts():
    from ci.quality_gate import check_trends

    with contextlib.redirect_stdout(io.StringIO()):
        assert check_trends({}, 0) == ["trends: the run record has no trend comparison"]
        assert check_trends({"trends": {"previous_run_at": None}}, 0) == []
        rec = record(null_rate=0.6)
        rec["trends"] = compare(rec, record(null_rate=0.1), CFG)
        assert check_trends(rec, 5) == []
        [failure] = check_trends(rec, 0)
    assert failure.startswith("trends: ") and "missing_values.null_rate[notes] 0.1 → 0.6" in failure


def test_gate_cli_with_trend_alerts(tmp_path):
    from ci import quality_gate
    from ci.quality_gate import THRESHOLDS

    rec = copy.deepcopy(record(null_rate=0.6))
    rec["trends"] = compare(rec, record(null_rate=0.1), CFG)
    for task, metrics in THRESHOLDS.items():
        rec["tasks"].setdefault(task, {}).setdefault("summary", {}).update(
            {key: lo for key, (lo, _) in metrics.items()})
    path = tmp_path / "run.json"
    path.write_text(json.dumps(rec), encoding="utf-8")
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        assert quality_gate.main(["--run-json", str(path)]) == 0
        assert quality_gate.main(["--run-json", str(path), "--max-trend-alerts", "0"]) == 1
        assert quality_gate.main(["--run-json", str(path), "--max-trend-alerts", "10"]) == 0
