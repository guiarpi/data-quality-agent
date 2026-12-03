"""Recall check — fails CI when the agent misses a defect it is known to contain.

``ci/generate_ci_data.py`` writes ``ci/outputs/planted.json``, a manifest of
every defect in the synthetic CSV.  This script reads the run record the agent
wrote (``data_quality_run_*.json``, the newest in the reports folder by
default) and checks each planted defect against the tasks' structured findings
(not the Markdown reports, whose wording can change). Run the agent first.

The quality gate (``ci/quality_gate.py``) limits how much the agent finds; this
script is the other half: it requires the agent to find what is really there.

Usage (from the data-quality-agent/ directory):
    python ci/check_recall.py
    python ci/check_recall.py --run-json ci/outputs/reports/data_quality_run_20261202_120000.json

Exit codes:
    0 — every planted defect was detected
    1 — at least one planted defect was missed, or the inputs are unusable
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from agent.report.json_report import RunRecordError, latest_run_record, load_run_record  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _cf(value: Any) -> str:
    return str(value).casefold()


def _for_column(items: list[dict[str, Any]], column: str) -> list[dict[str, Any]]:
    return [i for i in items if _cf(i.get("column", "")) == _cf(column)]


def _count_check(
    items: list[dict[str, Any]], min_count: int, what: str
) -> tuple[bool, str]:
    if not items:
        return False, f"no {what} finding"
    count = max(int(i.get("violation_count", 0)) for i in items)
    if count < min_count:
        return False, f"{what} found {count}, expected at least {min_count}"
    return True, f"{what}: {count}"


# ---------------------------------------------------------------------------
# One checker per (task, defect) — each returns (detected, detail)
# ---------------------------------------------------------------------------

Checker = Callable[[dict[str, Any], dict[str, Any]], "tuple[bool, str]"]


def _missing_definition(raw: dict, d: dict) -> tuple[bool, str]:
    found = {_cf(c) for c in raw.get("missing_defs", [])}
    hit = _cf(d["column"]) in found
    return hit, "listed as missing a definition" if hit else "not listed as missing a definition"


def _type_inconsistency(raw: dict, d: dict) -> tuple[bool, str]:
    hits = _for_column(raw.get("inconsistencies", []), d["column"])
    return bool(hits), hits[0].get("notes", "") if hits else "no type inconsistency"


def _always_null(raw: dict, d: dict) -> tuple[bool, str]:
    found = {_cf(c) for c in raw.get("always_null", [])}
    hit = _cf(d["column"]) in found
    return hit, "listed as always-null" if hit else "not listed as always-null"


def _high_null(raw: dict, d: dict) -> tuple[bool, str]:
    hits = _for_column(raw.get("high_null", []), d["column"])
    if not hits:
        return False, "not listed as high-null"
    return True, f"null rate {hits[0].get('null_rate', 0):.1%}"


def _semantic_type(raw: dict, d: dict) -> tuple[bool, str]:
    hits = _for_column(raw.get("profiles", []), d["column"])
    if not hits:
        return False, "column not profiled"
    got = hits[0].get("semantic_type")
    want = d["expected"]["semantic_type"]
    return got == want, f"classified as {got!r} (expected {want!r})"


def _rule_violation(findings_key: str) -> Checker:
    def check(raw: dict, d: dict) -> tuple[bool, str]:
        rule = d["expected"]["rule"]
        hits = [f for f in raw.get(findings_key, []) if f.get("label") == rule]
        return _count_check(hits, d["expected"].get("min_count", 1), f"rule {rule!r}")

    return check


def _auto_check(rule_type: str) -> Checker:
    def check(raw: dict, d: dict) -> tuple[bool, str]:
        hits = [
            f
            for f in _for_column(raw.get("invalid_entries", []), d["column"])
            if f.get("rule_type") == rule_type
        ]
        return _count_check(hits, d["expected"].get("min_count", 1), rule_type)

    return check


def _outlier(check_type: str) -> Checker:
    def check(raw: dict, d: dict) -> tuple[bool, str]:
        hits = [
            f
            for f in _for_column(raw.get("outliers", []), d["column"])
            if f.get("check_type") == check_type
        ]
        return _count_check(hits, d["expected"].get("min_count", 1), f"{check_type} outlier")

    return check


def _case_variants(raw: dict, d: dict) -> tuple[bool, str]:
    want = set(d["expected"]["variants"])
    for f in _for_column(raw.get("categorical_findings", []), d["column"]):
        for group in f.get("case_variant_groups", []):
            if want <= set(group.get("variants", [])):
                return True, f"grouped {sorted(group['variants'])}"
    return False, f"no case-variant group containing {sorted(want)}"


def _fuzzy_pair(raw: dict, d: dict) -> tuple[bool, str]:
    want = set(d["expected"]["pair"])
    for f in _for_column(raw.get("categorical_findings", []), d["column"]):
        for pair in f.get("fuzzy_pairs", []):
            if {pair.get("a"), pair.get("b")} == want:
                return True, f"similarity {pair.get('similarity')}"
    return False, f"no fuzzy pair {sorted(want)}"


def _semantic_pair(raw: dict, d: dict) -> tuple[bool, str]:
    want = set(d["expected"]["pair"])
    for f in _for_column(raw.get("categorical_findings", []), d["column"]):
        for pair in f.get("fuzzy_pairs", []):
            if {pair.get("a"), pair.get("b")} == want and pair.get("match") == "semantic":
                return True, f"semantic: {pair.get('reason')}"
    return False, f"no semantic pair {sorted(want)}"


def _dismissed_pair(raw: dict, d: dict) -> tuple[bool, str]:
    want = set(d["expected"]["pair"])
    for f in _for_column(raw.get("categorical_findings", []), d["column"]):
        if any({p.get("a"), p.get("b")} == want for p in f.get("fuzzy_pairs", [])):
            return False, f"{sorted(want)} reported as a near-duplicate"
    for pair in _for_column(raw.get("dismissed_pairs", []), d["column"]):
        if {pair.get("a"), pair.get("b")} == want:
            return True, f"dismissed: {pair.get('reason')}"
    return False, f"{sorted(want)} not among the dismissed look-alike pairs"


def _low_frequency(raw: dict, d: dict) -> tuple[bool, str]:
    want = d["expected"]["value"]
    for f in _for_column(raw.get("categorical_findings", []), d["column"]):
        for item in f.get("low_frequency", []):
            if item.get("value") == want:
                return True, f"{want!r} count {item.get('count')}"
    return False, f"{want!r} not flagged as low-frequency"


def _duplicates(raw: dict, d: dict) -> tuple[bool, str]:
    label = d["expected"]["label"]
    hits = [f for f in raw.get("duplicate_rows", []) if f.get("label") == label]
    return _count_check(hits, d["expected"].get("min_count", 1), f"{label} duplicates")


def _relationship(raw: dict, d: dict) -> tuple[bool, str]:
    label, issue = d["expected"]["label"], d["defect"]
    hits = [f for f in raw.get("referential_integrity", [])
            if f.get("label") == label and f.get("issue") == issue]
    return _count_check(hits, d["expected"].get("min_count", 1), f"{label} {issue}")


CHECKERS: dict[tuple[str, str], Checker] = {
    ("data_dictionary", "missing_definition"): _missing_definition,
    ("data_dictionary", "type_inconsistency"): _type_inconsistency,
    ("missing_values", "always_null"): _always_null,
    ("missing_values", "high_null"): _high_null,
    ("data_types", "semantic_type"): _semantic_type,
    ("impossible_values", "rule_violation"): _rule_violation("impossible_values"),
    ("invalid_entries", "enum_violation"): _rule_violation("invalid_entries"),
    ("invalid_entries", "pattern_violation"): _rule_violation("invalid_entries"),
    ("invalid_entries", "placeholder"): _auto_check("placeholder"),
    ("invalid_entries", "whitespace"): _auto_check("whitespace"),
    ("outliers", "numeric_outlier"): _outlier("numeric"),
    ("outliers", "temporal_outlier"): _outlier("temporal"),
    ("categorical_cleaning", "case_variants"): _case_variants,
    ("categorical_cleaning", "fuzzy_pair"): _fuzzy_pair,
    ("categorical_cleaning", "low_frequency"): _low_frequency,
    ("categorical_cleaning", "semantic_pair"): _semantic_pair,
    ("categorical_cleaning", "dismissed_pair"): _dismissed_pair,
    ("duplicate_rows", "exact_duplicates"): _duplicates,
    ("duplicate_rows", "near_duplicates"): _duplicates,
    ("duplicate_rows", "key_duplicates"): _duplicates,
    ("referential_integrity", "orphan_key"): _relationship,
    ("referential_integrity", "parent_key_not_unique"): _relationship,
}


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the agent detects every planted defect")
    parser.add_argument("--reports-dir", type=Path, default=Path("ci/outputs/reports"),
                        help="Directory holding the agent's data_quality_run_*.json (newest is used)")
    parser.add_argument("--run-json", type=Path, help="A specific run record to check")
    parser.add_argument("--manifest", type=Path, default=Path("ci/outputs/planted.json"))
    args = parser.parse_args(argv)

    if not args.manifest.is_file():
        print(
            f"ERROR: manifest not found: {args.manifest}\n"
            "  Run: python ci/generate_ci_data.py",
            file=sys.stderr,
        )
        return 1
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    defects: list[dict[str, Any]] = manifest.get("defects", [])
    if not defects:
        print("ERROR: manifest lists no planted defects", file=sys.stderr)
        return 1

    unknown = sorted({(d["task"], d["defect"]) for d in defects} - CHECKERS.keys())
    if unknown:
        print(f"ERROR: no checker for defect type(s): {unknown}", file=sys.stderr)
        return 1

    path = args.run_json or latest_run_record(args.reports_dir)
    if path is None:
        print(f"ERROR: no data_quality_run_*.json in {args.reports_dir}\n"
              "  Run: python -m agent.runner --config ci/ci_agent_config.yaml", file=sys.stderr)
        return 1
    try:
        record = load_run_record(path)
    except RunRecordError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"Run record: {path}")

    # A run on a different CSV than the manifest describes would make every result meaningless.
    rows = (record.get("sampling") or {}).get("rows_in_file")
    if rows != manifest.get("rows"):
        print(
            f"ERROR: the run read a CSV of {rows} rows but the manifest describes "
            f"{manifest.get('rows')}. Regenerate with ci/generate_ci_data.py and rerun the agent.",
            file=sys.stderr,
        )
        return 1

    tasks = record.get("tasks") or {}
    absent = sorted({d["task"] for d in defects} - tasks.keys())
    if absent:
        print(f"ERROR: task(s) not in the run record: {absent}", file=sys.stderr)
        return 1
    raw = {name: task.get("findings") or {} for name, task in tasks.items()}

    missed: list[str] = []
    for d in defects:
        detected, detail = CHECKERS[(d["task"], d["defect"])](raw[d["task"]], d)
        mark = "✅ FOUND " if detected else "❌ MISSED"
        print(f"  {mark}  {d['id']}  — {detail}")
        if not detected:
            missed.append(f"{d['id']}: {detail}" + (f" ({d['note']})" if d.get("note") else ""))

    found = len(defects) - len(missed)
    print()
    print(f"Recall check: {found}/{len(defects)} planted defects detected")

    if missed:
        sys.stdout.flush()
        print("\nMissed planted defects:", file=sys.stderr)
        for m in missed:
            print(f"  - {m}", file=sys.stderr)
        return 1

    print("All planted defects detected.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
