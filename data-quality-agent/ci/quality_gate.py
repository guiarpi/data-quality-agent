"""Quality gate — checks the agent's run against expected ranges.

Usage:
    python ci/quality_gate.py --reports-dir ci/outputs/reports
    python ci/quality_gate.py --run-json ci/outputs/reports/data_quality_run_20261202_120000.json
    python ci/quality_gate.py --max-trend-alerts 0      # also fail on changes since the last run

The gate reads the run record the agent writes next to its reports
(`data_quality_run_*.json`, the newest one by default) and checks each task's
summary count against a (min, max) range. The upper bound limits how much the
agent may find; the lower bound requires it to find at least what is planted
in the synthetic CI data (see ci/generate_ci_data.py and
ci/outputs/planted.json), so a detector that silently stops working fails the
build.

Values are read exactly from the JSON. The gate used to regex-match the
Markdown reports, and a pattern that stopped matching could hide a regression.

The gate checks totals; ci/check_recall.py checks each planted defect by name.

With --max-trend-alerts N it also fails when the run's trend comparison
(backlog P2.2) raised more than N alerts — metrics that moved by more than
the configured trends thresholds since the previous run of the same CSV. Use
it where runs accumulate history (a scheduled job); each CI run here starts
from a fresh CSV with no history, so CI does not pass it.

A missing run record, task or metric is a failure: with lower bounds in
place, a skipped check would hide a regression.

Exit codes:
    0 — all checks passed
    1 — a metric fell outside its range, or could not be read
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from agent.report.json_report import RunRecordError, latest_run_record, load_run_record  # noqa: E402

# ---------------------------------------------------------------------------
# Thresholds — edit these to tune the quality gate
# ---------------------------------------------------------------------------

# Each entry: task → {summary key: (min_allowed, max_allowed)}. Summary keys
# are the counts each task returns in TaskResult.findings (the JSON's
# tasks.<task>.summary). Minimums equal the number of planted columns for that
# metric. Where the base synthetic data is clean by construction, the maximum
# equals the minimum, so a detector that flags too much fails as well.
THRESHOLDS: dict[str, dict[str, tuple[int, int]]] = {
    "data_dictionary": {
        # 13 CSV columns are deliberately absent from the dictionary; allow up
        # to 20 before failing.
        "missing_definition_count": (13, 20),
        # CONTACT_ID, AGENT_ID and PREVIOUS_AGENT_ID are typed Integer in the
        # dictionary but hold prefixed strings; allow up to 5.
        "inconsistency_count": (3, 5),
    },
    "missing_values": {
        # Exactly one planted always-null column (AGENT_SITE); a second one
        # would mean a dropped or broken column.
        "always_null_count": (1, 1),
        "high_null_count": (4, 4),
    },
    "impossible_values": {
        # Three of the four rules have planted violations; the fourth
        # (handling time) must stay clean.
        "rules_with_violations": (3, 3),
    },
    "invalid_entries": {
        "rule_violations": (2, 2),
        "columns_with_placeholders": (1, 1),
        "columns_with_whitespace": (1, 1),
    },
    "outliers": {
        "numeric_columns_with_outliers": (1, 1),
        "timestamp_columns_with_temporal_outliers": (1, 1),
    },
    "categorical_cleaning": {
        # CHANNEL, AGENT_TEAM and DISPOSITION carry planted case variants.
        "columns_with_case_variants": (3, 3),
        # Planted pairs in DISPOSITION (Amend Booking), CONTACT_MONTH (2024/03)
        # and AGENT_TEAM (T1, found by semantic matching). ID look-alikes such
        # as AGT-021 / AGT-031 are dismissed, so the count is exact.
        "columns_with_fuzzy_pairs": (3, 3),
        "semantic_pairs": (1, 1),
        # AGENT_ID, PREVIOUS_AGENT_ID and CONTACT_MONTH give 1,050 digit-only
        # look-alike pairs (AGT-021 / AGT-031), plus Resolved / Unresolved;
        # far fewer means the matcher stopped dismissing them.
        "dismissed_lookalike_pairs": (1000, 1100),
        # Planted rare values in CHANNEL, CONTACT_MONTH and AGENT_TEAM (T1);
        # PREVIOUS_AGENT_ID also has a few rarely assigned agents.
        "columns_with_low_frequency": (4, 4),
    },
    "duplicate_rows": {
        # Planted in rows 130–138; the random base data has no duplicates, so
        # each count is exact.
        "exact_duplicate_rows": (3, 3),
        "near_duplicate_rows": (1, 1),
        "key_rules_with_duplicates": (1, 1),
    },
    "referential_integrity": {
        "relationships_checked": (2, 2),
        # AGT-049 and AGT-050 are missing from agents_ci.csv; both relationships
        # refer to them.
        "relationships_with_orphans": (2, 2),
        # AGT-007 is listed twice in agents_ci.csv, the parent of both.
        "relationships_with_cardinality_issues": (2, 2),
        # previous_agent is optional, so its nulls are not findings.
        "relationships_with_null_keys": (0, 0),
    },
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def check(record: dict, thresholds: dict[str, dict[str, tuple[int, int]]] = THRESHOLDS
          ) -> tuple[int, list[str]]:
    """Return (checks run, failures) for a run record."""
    failures: list[str] = []
    checked = 0
    tasks = record.get("tasks") or {}
    for task, metrics in thresholds.items():
        summary = (tasks.get(task) or {}).get("summary")
        if summary is None:
            print(f"  ❌ FAIL  {task}: not in the run record — task may not have run")
            failures.append(f"{task}: task not found in the run record")
            continue
        for key, (min_val, max_val) in metrics.items():
            checked += 1
            value = summary.get(key)
            if not isinstance(value, int) or isinstance(value, bool):
                print(f"  ❌ FAIL  {task}.{key}: missing or not a count ({value!r})")
                failures.append(f"{task}: summary has no count {key!r} (renamed?)")
                continue
            in_range = min_val <= value <= max_val
            status = "✅ PASS" if in_range else "❌ FAIL"
            print(f"  {status}  {task}.{key} = {value} (allowed: {min_val}–{max_val})")
            if value < min_val:
                failures.append(
                    f"{task}.{key} = {value} is below minimum {min_val} "
                    "— a detector may have stopped finding planted defects"
                )
            elif value > max_val:
                failures.append(f"{task}.{key} = {value} exceeds maximum {max_val}")
    return checked, failures


def check_trends(record: dict, max_alerts: int) -> list[str]:
    """Failures for a run whose trend comparison raised more than `max_alerts` alerts."""
    trends = record.get("trends")
    if trends is None:
        print("  ❌ FAIL  trends: not in the run record (trends.enabled is false?)")
        return ["trends: the run record has no trend comparison"]
    if trends.get("previous_run_at") is None:
        print("  ✅ PASS  trends: no earlier run to compare with")
        return []
    alerts = [c for c in trends.get("changes", []) if c.get("alert")]
    ok = len(alerts) <= max_alerts
    print(f"  {'✅ PASS' if ok else '❌ FAIL'}  trends: {len(alerts)} alert(s) since "
          f"{trends['previous_run_at']} (allowed: {max_alerts})")
    if ok:
        return []
    detail = ", ".join(f"{c['key']} {c['before']:g} → {c['after']:g}" for c in alerts[:10])
    return [f"trends: {len(alerts)} alert(s) exceed the maximum {max_alerts}: {detail}"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Data quality gate")
    parser.add_argument(
        "--reports-dir",
        type=Path,
        default=Path("ci/outputs/reports"),
        help="Directory holding the agent's data_quality_run_*.json (newest is used)",
    )
    parser.add_argument("--run-json", type=Path, help="A specific run record to check")
    parser.add_argument("--max-trend-alerts", type=int, default=None,
                        help="Fail if the run raised more trend alerts than this")
    args = parser.parse_args(argv)

    path = args.run_json or latest_run_record(args.reports_dir)
    if path is None:
        print(f"ERROR: no data_quality_run_*.json in {args.reports_dir} — run the agent "
              "with json_output enabled (the default).", file=sys.stderr)
        return 1
    try:
        record = load_run_record(path)
    except RunRecordError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"Run record: {path}")

    checked, failures = check(record)
    if args.max_trend_alerts is not None:
        checked += 1
        trend_failures = check_trends(record, args.max_trend_alerts)
        failures += trend_failures
    print()
    print(f"Quality gate: {checked} checks, {len(failures)} failure(s)")

    if failures:
        print("\nFailed checks:", file=sys.stderr)
        for f in failures:
            print(f"  - {f}", file=sys.stderr)
        print(
            "\nReview the uploaded report artifacts for details, or run the agent "
            "locally with: python -m agent.runner --config ci/ci_agent_config.yaml",
            file=sys.stderr,
        )
        return 1

    print("All quality gate checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
