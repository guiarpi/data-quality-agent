"""Human review of findings, and recording the decisions as learnings.

Decisions come from a ReviewSource:
  TerminalReviewSource  interactive prompts (the original behaviour)
  ScriptedReviewSource  decisions supplied in code, for tests
  file-based review     see agent/review/file_review.py — findings are written
                        to pending_review.yaml and decisions applied next run

Whatever the source, apply_decision() is the one place a decision becomes a
learning in the knowledge base.
"""
from __future__ import annotations

import difflib
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from knowledge.knowledge_base import KnowledgeBase, describe_previously_accepted

# Maps short single-character inputs to resolution labels.
_RESOLUTION_KEYS = {
    "f": "false_positive",
    "c": "confirmed_issue",
    "k": "known_exception",
}

_DIVIDER = "─" * 60


def _find_close_matches(
    name: str, candidates: list[str], n: int = 3, cutoff: float = 0.7
) -> list[tuple[str, float]]:
    """Return up to n candidates that are similar to name, with scores.

    Matching is case-insensitive. Results are returned with the original
    (un-normalised) candidate string so the display matches the source.
    """
    name_cf = name.casefold()
    cf_map = {c.casefold(): c for c in candidates}
    close = difflib.get_close_matches(name_cf, list(cf_map.keys()), n=n, cutoff=cutoff)
    return [
        (cf_map[m], difflib.SequenceMatcher(None, name_cf, m).ratio())
        for m in close
    ]


def _apply_dictionary_fix(dict_path: Path, old_name: str, new_name: str) -> bool:
    """Rename a variable entry in the markdown dictionary file.

    Finds the pipe-table row whose first cell matches old_name (case-insensitive),
    replaces just that cell with new_name, and writes the file back.
    Everything else — definition, data type, whitespace padding — is preserved.

    Returns True if a change was made, False if the entry was not found.
    """
    text = dict_path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    new_lines = []
    changed = False

    for line in lines:
        if line.strip().startswith("|"):
            cells = line.split("|")
            if len(cells) > 1:
                cell = cells[1]
                # Strip bold markers and whitespace to get the bare name.
                cell_name = cell.strip().strip("*").strip()
                if cell_name.casefold() == old_name.casefold():
                    # Replace only the name, preserving surrounding whitespace.
                    cells[1] = cell.replace(cell_name, new_name)
                    line = "|".join(cells)
                    changed = True

        new_lines.append(line)

    if changed:
        dict_path.write_text("".join(new_lines), encoding="utf-8")

    return changed


def _prompt_resolution(*, show_fix_option: bool, fix_label: str = "") -> str | None:
    """Ask the user to pick a resolution.

    Returns a resolution string, 'skip', 'fix_dictionary', or None to quit.
    The [m] fix-dictionary option is only shown when show_fix_option is True.
    """
    print()
    print("  Resolution:")
    print("    [f] false positive   — suppress in future runs")
    print("    [c] confirmed issue  — real problem, keep flagging")
    print("    [k] known exception  — quirk to document, not suppressed")
    if show_fix_option:
        print(f"    [m] fix dictionary   — {fix_label}")
    print("    [s] skip             — decide later")
    print("    [q] quit review      — stop here, save progress so far")
    print()

    valid = set(_RESOLUTION_KEYS) | {"s", "q"}
    if show_fix_option:
        valid.add("m")

    while True:
        try:
            raw = input("  Your choice: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if raw == "q":
            return None
        if raw == "s":
            return "skip"
        if raw == "m" and show_fix_option:
            return "fix_dictionary"
        if raw in _RESOLUTION_KEYS:
            return _RESOLUTION_KEYS[raw]
        print(f"  Please enter one of: {', '.join(sorted(valid))}.")


def _prompt_note() -> str:
    """Optionally ask for a free-text note. Returns empty string if skipped."""
    try:
        note = input("  Add a note (optional — press Enter to skip): ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        note = ""
    return note


def _already_reviewed(kb: KnowledgeBase, column: str, issue_type: str) -> bool:
    """Return True if this (column, issue_type) already has any learning recorded."""
    for learning in kb.all_learnings():
        if (
            learning.get("column_name") == column
            and learning.get("issue_type") == issue_type
        ):
            return True
    return False


def _pick_suggestion(suggestions: list[tuple[str, float]]) -> str | None:
    """If there are multiple suggestions, ask the user to pick one.
    Returns the chosen original name, or None if the user declines."""
    if len(suggestions) == 1:
        return suggestions[0][0]

    print()
    print("  Multiple matches found — which one is correct?")
    for i, (orig, score) in enumerate(suggestions, start=1):
        print(f"    [{i}] {orig}  ({score:.0%} similar)")
    print("    [n] none of these")
    print()

    while True:
        try:
            raw = input("  Your choice: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if raw == "n":
            return None
        if raw.isdigit() and 1 <= int(raw) <= len(suggestions):
            return suggestions[int(raw) - 1][0]
        print(f"  Please enter a number between 1 and {len(suggestions)}, or n.")


# ── Review items and decisions ──────────────────────────────────────────────


@dataclass
class ReviewItem:
    """One finding awaiting a human decision."""

    task_name: str
    column: str | None
    issue_type: str
    expected_type: str
    detail: str
    context: dict[str, Any] = field(default_factory=dict)
    observed_value: float | None = None
    previously_accepted: dict[str, Any] | None = None

    @property
    def key(self) -> str:
        """Stable id, e.g. 'missing_values:high_null:notes'."""
        return f"{self.task_name}:{self.issue_type}:{self.column}"


@dataclass
class Decision:
    """A reviewer's decision. resolution is a knowledge-base resolution, or
    'skip' to decide later."""

    resolution: str
    note: str = ""
    reviewed_by: str | None = None
    rename: tuple[str, str] | None = None  # (old, new) dictionary names, for naming fixes


class ReviewSource(Protocol):
    """Supplies decisions. decide() returns None to stop the review."""

    name: str

    def decide(self, item: ReviewItem, kb: KnowledgeBase, index: int, total: int) -> Decision | None:
        ...


def apply_decision(kb: KnowledgeBase, item: ReviewItem, decision: Decision, source: str) -> bool:
    """Record a decision as a learning. Returns True if a learning was added."""
    if decision.resolution == "skip":
        return False
    if decision.resolution == "naming_mismatch_fixed":
        if decision.rename is None:
            raise ValueError("a naming fix needs rename=(old, new)")
        old_name, new_name = decision.rename
        if not _apply_dictionary_fix(Path(item.context["dict_path"]), old_name, new_name):
            print(f"  Could not find '{old_name}' in the dictionary — no changes made.")
            return False
    kb.add_learning(
        column_name=item.column,
        issue_type=item.issue_type,
        expected_type=item.expected_type,
        detail=item.detail,
        resolution=decision.resolution,
        note=decision.note,
        observed_value=item.observed_value,
        reviewed_by=decision.reviewed_by,
        review_source=source,
    )
    return True


def needs_review(kb: KnowledgeBase, item: ReviewItem) -> bool:
    """True if nobody has decided on this finding yet, or it resurfaced after
    being accepted (now worse, or due for re-review)."""
    return item.previously_accepted is not None or kb.latest(item.column, item.issue_type) is None


# ── Sources ─────────────────────────────────────────────────────────────────


class ScriptedReviewSource:
    """Decisions supplied in code, keyed by ReviewItem.key; others are skipped."""

    name = "scripted"

    def __init__(self, decisions: dict[str, Decision]) -> None:
        self.decisions = decisions
        self.seen: list[str] = []

    def decide(self, item: ReviewItem, kb: KnowledgeBase, index: int, total: int) -> Decision | None:
        self.seen.append(item.key)
        return self.decisions.get(item.key, Decision("skip"))


class TerminalReviewSource:
    """Interactive terminal prompts — the agent's original review loop."""

    name = "terminal"

    def decide(self, item: ReviewItem, kb: KnowledgeBase, index: int, total: int) -> Decision | None:
        column, issue_type = item.column, item.issue_type
        print()
        print(_DIVIDER)
        print(f"  Finding {index} of {total}  —  {issue_type}")
        print(f"  Task     : {item.task_name}")
        print(f"  Column   : {column or '(n/a)'}")
        print(f"  Expected : {item.expected_type}")
        print(f"  Detail   : {item.detail}")
        if item.previously_accepted:
            print(f"  {describe_previously_accepted(item.previously_accepted)}")

        # Fuzzy suggestions decide whether to offer the [m] dictionary-fix option.
        suggestions: list[tuple[str, float]] = []
        fix_label = ""
        if column and issue_type == "missing_definition":
            suggestions = _find_close_matches(column, item.context.get("dict_variables", []))
            if suggestions:
                print()
                print("  Possible matches in the dictionary:")
                for orig, score in suggestions:
                    print(f"    → {orig}  ({score:.0%} similar)")
                print("  This may be a naming mismatch — verify before marking as confirmed issue.")
                fix_label = f"rename '{suggestions[0][0]}' → '{column}' in the dictionary"
        elif column and issue_type == "dictionary_only":
            suggestions = _find_close_matches(column, item.context.get("csv_columns", []))
            if suggestions:
                print()
                print("  Possible matches in the CSV:")
                for orig, score in suggestions:
                    print(f"    → {orig}  ({score:.0%} similar)")
                print("  This may be a naming mismatch — verify before marking as confirmed issue.")
                fix_label = f"rename '{column}' → '{suggestions[0][0]}' in the dictionary"

        # A finding that resurfaced after acceptance needs a fresh decision, so
        # it skips the "already reviewed" shortcut.
        if item.previously_accepted is None and _already_reviewed(kb, column, issue_type):
            existing_note = kb.get_note(column, issue_type)
            print()
            print("  [already reviewed in a prior session]", end="")
            if existing_note:
                print(f"  Note: {existing_note}", end="")
            print()
            try:
                again = input("  Re-review? [y/N]: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print()
                return Decision("skip")
            if again != "y":
                return Decision("skip")

        resolution = _prompt_resolution(show_fix_option=bool(suggestions), fix_label=fix_label)
        if resolution is None:
            return None  # quit
        if resolution == "skip":
            return Decision("skip")

        if resolution == "fix_dictionary":
            chosen = _pick_suggestion(suggestions)
            if chosen is None:
                print("  No match selected — skipping.")
                return Decision("skip")
            # missing_definition: the dictionary has the wrong name — rename it
            # to match the CSV. dictionary_only: rename the dictionary entry to
            # the CSV's name.
            old_name, new_name = (chosen, column) if issue_type == "missing_definition" else (column, chosen)
            print()
            print(f"  Will rename '{old_name}' → '{new_name}'")
            print(f"  in: {item.context['dict_path']}")
            print()
            try:
                confirm = input("  Confirm? [y/N]: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print()
                return Decision("skip")
            if confirm != "y":
                print("  Cancelled.")
                return Decision("skip")
            return Decision(
                "naming_mismatch_fixed",
                note=f"Renamed '{old_name}' → '{new_name}' in dictionary",
                rename=(old_name, new_name),
            )

        return Decision(resolution, note=_prompt_note())


def _review_finding(
    *,
    kb: KnowledgeBase,
    index: int,
    total: int,
    task_name: str,
    column: str | None,
    issue_type: str,
    expected_type: str,
    detail: str,
    context: dict[str, Any],
    observed_value: float | None = None,
    previously_accepted: dict[str, Any] | None = None,
) -> bool:
    """Review one finding in the terminal. Returns False if the reviewer quit."""
    item = ReviewItem(task_name, column, issue_type, expected_type, detail, context,
                      observed_value, previously_accepted)
    decision = TerminalReviewSource().decide(item, kb, index, total)
    if decision is None:
        return False
    if apply_decision(kb, item, decision, "terminal"):
        label = "Dictionary updated. Learning recorded." if decision.rename else f"Saved — {decision.resolution}."
        print(f"  {label}")
    return True


# ── Building the queue from task results ────────────────────────────────────


def _task_payloads(raw_findings: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    task_results = raw_findings.get("task_results")
    if isinstance(task_results, dict):
        order = [t for t in raw_findings.get("task_order", list(task_results)) if t in task_results]
        return [(name, task_results[name]) for name in (order or list(task_results))]
    # Backward compatibility for older merged/flat payloads.
    payloads: list[tuple[str, dict[str, Any]]] = []
    if any(k in raw_findings for k in ("missing_defs", "extra_dict_vars", "inconsistencies")):
        payloads.append(("data_dictionary", raw_findings))
    if any(k in raw_findings for k in ("always_null", "high_null")):
        payloads.append(("missing_values", raw_findings))
    return payloads or [("unknown", raw_findings)]


def _with_prior_note(detail: str, row: dict[str, Any]) -> str:
    return detail + (f" [Prior note: {row['prior_note']}]" if row.get("prior_note") else "")


def build_review_queue(raw_findings: dict[str, Any]) -> list[ReviewItem]:
    """Turn the runner's task results into a list of ReviewItems."""
    queue: list[ReviewItem] = []
    for task, payload in _task_payloads(raw_findings):
        def add(column, issue_type, expected, detail, row=None):
            row = row or {}
            queue.append(ReviewItem(task, column, issue_type, expected, detail, payload,
                                    row.get("observed_value"), row.get("previously_accepted")))

        for col in payload.get("missing_defs", []):
            add(col, "missing_definition", "—", "Column exists in CSV but has no dictionary entry")
        for var in payload.get("extra_dict_vars", []):
            add(var, "dictionary_only", "—", "Variable defined in dictionary but not found in CSV")
        for row in payload.get("inconsistencies", []):
            issue = "unmappable_type" if row.get("category") is None else "type_mismatch"
            add(row["column"], issue, row.get("expected_type", "—"), row.get("notes", ""), row)
        for col in payload.get("always_null", []):
            add(col, "always_null", "—", "Column is 100% null in the sampled rows")
        for row in payload.get("high_null", []):
            add(row["column"], "high_null", "—", f"Column is {row['null_rate']:.1%} null (threshold exceeded)", row)
        for row in payload.get("invalid_entries", []):
            detail = (f"{row['description']} — {row['violation_count']:,} violation(s) "
                      f"({row['violation_rate']:.1%} of evaluable rows); "
                      f"examples: {', '.join(row.get('sample_values', []))}")
            issue = {"placeholder": "placeholder_value", "whitespace": "whitespace_anomaly"}.get(
                row["rule_type"], "invalid_entry")
            add(row["label"], issue, row["rule_type"], _with_prior_note(detail, row), row)
        for row in payload.get("categorical_findings", []):
            parts = []
            if row["has_case_variants"]:
                parts.append(f"{len(row['case_variant_groups'])} case/whitespace variant group(s)")
            if row["has_fuzzy_pairs"]:
                top = row["fuzzy_pairs"][0]
                parts.append(f"{len(row['fuzzy_pairs'])} fuzzy pair(s) (top: '{top['a']}' vs "
                             f"'{top['b']}' at {top['similarity']:.0%})")
            if row["has_low_frequency"]:
                parts.append(f"{len(row['low_frequency'])} low-frequency value(s)")
            detail = f"{row['distinct_values']} distinct values — " + "; ".join(parts)
            add(row["column"], "categorical_cleaning", "categorical", _with_prior_note(detail, row), row)
        for row in payload.get("outliers", []):
            issue = "outlier_temporal" if row["check_type"] == "temporal" else "outlier"
            add(row["column"], issue, row["check_type"], _with_prior_note(row.get("detail", ""), row), row)
        for row in payload.get("impossible_values", []):
            detail = (f"{row['description']} — {row['violation_count']:,} violation(s) "
                      f"({row['violation_rate']:.1%} of evaluable rows); "
                      f"examples: {', '.join(row.get('sample_values', []))}")
            add(row["label"], "impossible_value", row["rule_type"], _with_prior_note(detail, row), row)
        for row in payload.get("duplicate_rows", []):
            detail = (f"{row['description']} — {row['duplicate_rows']:,} duplicate row(s) "
                      f"({row['violation_rate']:.2%}) in {row['group_count']:,} group(s)")
            issue = {"exact": "exact_duplicate", "near": "near_duplicate"}.get(row["check"], "duplicate_key")
            add(row["label"], issue, row["check"], _with_prior_note(detail, row), row)
        for row in payload.get("referential_integrity", []):
            detail = (f"{row['relationship']}: {row['description'].lower()} — "
                      f"{row['violation_count']:,} ({row['violation_rate']:.1%})")
            if row.get("sample_values"):
                detail += f"; e.g. {', '.join(row['sample_values'])}"
            add(row["label"], row["issue"], "relationship", _with_prior_note(detail, row), row)
    return queue


# ── Running a review ────────────────────────────────────────────────────────


def review_items(items: list[ReviewItem], kb: KnowledgeBase, source: ReviewSource) -> int:
    """Ask `source` about each item and record the decisions. Returns the
    number of learnings added."""
    added = 0
    current_task = ""
    for i, item in enumerate(items, start=1):
        if isinstance(source, TerminalReviewSource) and item.task_name != current_task:
            current_task = item.task_name
            print(f"\n{'-' * 60}\n  REVIEW TASK: {current_task}\n{'-' * 60}")
        decision = source.decide(item, kb, i, len(items))
        if decision is None:
            print("\n  Review stopped. Progress saved.")
            break
        if apply_decision(kb, item, decision, source.name):
            added += 1
            if isinstance(source, TerminalReviewSource):
                print("  Dictionary updated. Learning recorded." if decision.rename
                      else f"  Saved — {decision.resolution}.")
    return added


def run_review(raw_findings: dict[str, Any], source: ReviewSource | None = None) -> int:
    """Review all findings from the last run and record the decisions.

    With no `source`, uses the interactive terminal — and skips entirely when
    stdin is not a terminal (CI, piped input).

    Returns the number of new learnings recorded.
    """
    if source is None:
        if not sys.stdin.isatty():
            return 0
        source = TerminalReviewSource()

    payloads = _task_payloads(raw_findings)
    kb_path = next((p["kb_path"] for _, p in payloads if p.get("kb_path")), None)
    if not kb_path:
        print("\nNo knowledge-base path in findings payload; skipping review.")
        return 0
    kb = KnowledgeBase.from_config(Path(kb_path), raw_findings.get("config") or {})

    queue = build_review_queue(raw_findings)
    if not queue:
        print("\nNo findings to review.")
        return 0

    print(f"\n{'=' * 60}")
    print(f"  HUMAN REVIEW — {len(queue)} finding(s) to assess")
    print(f"  Learnings file: {kb_path}")
    print(f"{'=' * 60}")
    added = review_items(queue, kb, source)

    print()
    print(_DIVIDER)
    print(f"  Session complete — {added} new learning(s) recorded.")
    print(f"  Knowledge base totals: {kb.summary()}")
    print(_DIVIDER)
    print()
    return added
