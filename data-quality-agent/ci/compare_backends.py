"""Fail if the pandas and DuckDB backends disagree on the same data (F4).

From the data-quality-agent/ directory, after running the agent once with
each backend on a file no larger than sample_rows (so the pandas "sample" is
every row):
    python ci/compare_backends.py --reports-dir ci/outputs/reports

Takes the newest run record of each backend (sampling.method "full" for
DuckDB) and compares every task's summary and findings. Only report and
knowledge-base paths may differ. Exit 0 when they agree, 1 otherwise.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

IGNORED = ("report_path", "kb_path")


def strip(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: strip(v) for k, v in value.items() if k not in IGNORED}
    if isinstance(value, list):
        return [strip(v) for v in value]
    return value


def newest(reports_dir: Path) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    pandas = duckdb = None
    for path in sorted(reports_dir.glob("data_quality_run_*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if (record.get("sampling") or {}).get("method") == "full":
            duckdb = record
        else:
            pandas = record
    return pandas, duckdb


def compare(pandas: dict[str, Any], duckdb: dict[str, Any]) -> list[str]:
    problems = []
    rows = (pandas.get("sampling") or {}).get("rows_in_file")
    sampled = (pandas.get("sampling") or {}).get("rows_sampled")
    if rows is None or sampled != rows:
        problems.append(f"the pandas run read {sampled} of {rows} rows: compare on a file no larger "
                        "than sample_rows, or the backends cannot agree")
    for task in sorted(set(pandas["tasks"]) | set(duckdb["tasks"])):
        a, b = strip(pandas["tasks"].get(task)), strip(duckdb["tasks"].get(task))
        if a != b:
            keys = sorted(k for k in set(a or {}) | set(b or {}) if (a or {}).get(k) != (b or {}).get(k))
            problems.append(f"{task}: differs in {', '.join(keys) or 'presence'}")
    return problems


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--reports-dir", type=Path, default=Path("ci/outputs/reports"))
    args = p.parse_args(argv)
    pandas, duckdb = newest(args.reports_dir)
    if pandas is None or duckdb is None:
        print(f"ERROR: need a run record from each backend in {args.reports_dir}", file=sys.stderr)
        return 2
    problems = compare(pandas, duckdb)
    for problem in problems:
        print(f"  ❌ {problem}")
    if problems:
        print(f"Backends disagree: {len(problems)} problem(s).")
        return 1
    print(f"Backends agree on all {len(pandas['tasks'])} tasks.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
