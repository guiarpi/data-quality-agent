"""Quality gate — evaluates generated reports and exits non-zero on failures.

Usage:
    python ci/quality_gate.py --reports-dir ci/outputs/reports

The gate reads the most recent Markdown report for each task and checks each
metric against a (min, max) range.  The upper bound limits how much the agent
may find; the lower bound requires it to find at least what is planted in the
synthetic CI data (see ci/generate_ci_data.py and ci/outputs/planted.json), so
a detector that silently stops working fails the build.

The gate checks totals; ci/check_recall.py checks each planted defect by name.

A report that is missing, or a metric line that no longer matches, is a
failure: with lower bounds in place, a skipped check would hide a regression.

Exit codes:
    0 — all checks passed
    1 — a metric fell outside its range, or could not be read
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Thresholds — edit these to tune the quality gate
# ---------------------------------------------------------------------------

# Each entry: task_report_prefix → {metric_pattern: (min_allowed, max_allowed)}
# metric_pattern is a regex matched against lines like "| Always-null columns | 1 |".
# Minimums equal the number of planted columns for that metric. Where the base
# synthetic data is clean by construction, the maximum equals the minimum, so
# a detector that flags too much fails as well.
THRESHOLDS: dict[str, dict[str, tuple[int, int]]] = {
    "data_dictionary_report": {
        # 13 CSV columns are deliberately absent from the dictionary; allow up
        # to 20 before failing.
        r"CSV columns missing a dictionary definition\s*\|\s*(\d+)": (13, 20),
        # CONTACT_ID, AGENT_ID and PREVIOUS_AGENT_ID are typed Integer in the
        # dictionary but hold prefixed strings; allow up to 5.
        r"Columns with type/data inconsistencies\s*\|\s*(\d+)": (3, 5),
    },
    "missing_values_report": {
        # Exactly one planted always-null column (AGENT_SITE); a second one
        # would mean a dropped or broken column.
        r"Always-null columns\s*\|\s*(\d+)": (1, 1),
        r"High-null columns\s*\|\s*(\d+)": (4, 4),
    },
    "impossible_values_report": {
        # Three of the four rules have planted violations; the fourth
        # (handling time) must stay clean.
        r"Rules with violations\s*\|\s*(\d+)": (3, 3),
    },
    "invalid_entries_report": {
        r"Configured rules with violations\s*\|\s*(\d+)": (2, 2),
        r"Columns with placeholder values\s*\|\s*(\d+)": (1, 1),
        r"Columns with whitespace anomalies\s*\|\s*(\d+)": (1, 1),
    },
    "outliers_report": {
        r"Numeric columns with outliers\s*\|\s*(\d+)": (1, 1),
        r"Timestamp columns with temporal outliers\s*\|\s*(\d+)": (1, 1),
    },
    "categorical_cleaning_report": {
        # CHANNEL, AGENT_TEAM and DISPOSITION carry planted case variants.
        r"Columns with case / whitespace variants\s*\|\s*(\d+)": (3, 3),
        # One planted fuzzy pair (DISPOSITION); ID columns such as AGENT_ID
        # also produce look-alike pairs, so allow up to 4.
        r"Columns with fuzzy near-duplicate pairs\s*\|\s*(\d+)": (1, 4),
        # Planted rare values in CHANNEL and CONTACT_MONTH; AGENT_ID also has
        # a few rarely assigned agents.
        r"Columns with low-frequency categories\s*\|\s*(\d+)": (2, 3),
    },
}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _latest_report(reports_dir: Path, prefix: str) -> Path | None:
    candidates = sorted(reports_dir.glob(f"{prefix}_*.md"), reverse=True)
    return candidates[0] if candidates else None


def _extract_metric(text: str, pattern: str) -> int | None:
    """Return the first integer captured by `pattern` in `text`, or None."""
    m = re.search(pattern, text, re.IGNORECASE)
    if m:
        return int(m.group(1))
    return None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Data quality gate")
    parser.add_argument(
        "--reports-dir",
        type=Path,
        default=Path("ci/outputs/reports"),
        help="Directory containing the generated Markdown reports",
    )
    args = parser.parse_args(argv)

    reports_dir: Path = args.reports_dir
    if not reports_dir.is_dir():
        print(f"ERROR: reports dir not found: {reports_dir}", file=sys.stderr)
        return 1

    failures: list[str] = []
    checked = 0

    for prefix, metrics in THRESHOLDS.items():
        report = _latest_report(reports_dir, prefix)
        if report is None:
            print(f"  ❌ FAIL  No {prefix} report found — task may not have run")
            failures.append(f"{prefix}: report not found in {reports_dir}")
            continue

        text = report.read_text(encoding="utf-8")
        for pattern, (min_val, max_val) in metrics.items():
            checked += 1
            value = _extract_metric(text, pattern)
            if value is None:
                print(f"  ❌ FAIL  {prefix}: pattern not found: {pattern!r}")
                failures.append(
                    f"{prefix}: metric pattern {pattern!r} not found in {report.name} "
                    "(report wording changed?)"
                )
                continue
            in_range = min_val <= value <= max_val
            status = "✅ PASS" if in_range else "❌ FAIL"
            print(f"  {status}  {prefix}: {pattern!r} = {value} (allowed: {min_val}–{max_val})")
            if value < min_val:
                failures.append(
                    f"{prefix}: metric matched by {pattern!r} = {value} is below minimum "
                    f"{min_val} — a detector may have stopped finding planted defects"
                )
            elif value > max_val:
                failures.append(
                    f"{prefix}: metric matched by {pattern!r} = {value} exceeds maximum {max_val}"
                )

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
