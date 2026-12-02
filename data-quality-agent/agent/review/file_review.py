"""File-based review: decide on findings by editing a YAML file.

With `review.mode: file`, each run:
  1. applies the decisions already written in pending_review.yaml, before the
     tasks run, so accepted findings are suppressed in this very run;
  2. writes the findings that still need a decision back to the same file.

A reviewer fills in `decision` (accept | reject | exception | skip), an
optional `note`, and their name in `reviewer`. Because it is a plain file, the
decisions can go through a pull request: visible, attributed and reversible.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from agent.review.reviewer import Decision, ReviewItem, apply_decision, needs_review
from knowledge.knowledge_base import KnowledgeBase, describe_previously_accepted

DECISIONS = {
    "accept": "false_positive",      # not a problem at this level — suppress it
    "reject": "confirmed_issue",     # a real problem — keep reporting it
    "exception": "known_exception",  # a known quirk — document it, keep reporting
    "skip": "skip",
    "": "skip",
}

HEADER = """\
# Pending data quality review
#
# For each finding, set `decision` to one of:
#   accept     not a problem at this level: suppress it on later runs
#              (it comes back if it gets meaningfully worse)
#   reject     a real problem: keep reporting it
#   exception  a known quirk: record the note, keep reporting it
#   skip       (or leave blank) decide later
# Add a `note` explaining why, and your name in `reviewer`.
# The next agent run applies the decisions and removes them from this file.
"""


@dataclass
class ApplyResult:
    applied: list[str] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)
    remaining: int = 0


def _entry(item: ReviewItem) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": item.key,
        "task": item.task_name,
        "column": item.column,
        "issue": item.issue_type,
        "detail": item.detail,
    }
    if item.observed_value is not None:
        entry["observed_value"] = round(float(item.observed_value), 6)
    if item.previously_accepted:
        entry["previously_accepted"] = describe_previously_accepted(item.previously_accepted)
    entry.update({"decision": "", "note": "", "reviewer": ""})
    return entry


def _read(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    entries = data.get("findings") or []
    return [e for e in entries if isinstance(e, dict) and e.get("id")]


def _write(path: Path, entries: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = yaml.safe_dump({"findings": entries}, sort_keys=False, allow_unicode=True, width=100)
    path.write_text(HEADER + "\n" + body, encoding="utf-8")


def apply_pending(path: Path, kb_for_task) -> ApplyResult:
    """Apply decided entries in `path` and keep the undecided ones.

    `kb_for_task(task_name)` returns the KnowledgeBase that task uses.
    Entries with an unknown decision are kept, untouched, and reported.
    """
    result = ApplyResult()
    keep: list[dict[str, Any]] = []
    for entry in _read(path):
        raw = str(entry.get("decision") or "").strip().casefold()
        if raw not in DECISIONS:
            result.invalid.append(f"{entry['id']}: unknown decision {entry.get('decision')!r} "
                                  f"(use one of {', '.join(k for k in DECISIONS if k)})")
            keep.append(entry)
            continue
        resolution = DECISIONS[raw]
        if resolution == "skip":
            keep.append(entry)
            continue
        item = ReviewItem(
            task_name=entry["task"], column=entry.get("column"), issue_type=entry["issue"],
            expected_type="—", detail=str(entry.get("detail", "")),
            observed_value=entry.get("observed_value"),
        )
        decision = Decision(resolution, note=str(entry.get("note") or ""),
                            reviewed_by=str(entry.get("reviewer") or "") or None)
        apply_decision(kb_for_task(entry["task"]), item, decision, "file")
        result.applied.append(entry["id"])
    if path.is_file():
        _write(path, keep)
    result.remaining = len(keep)
    return result


def write_pending(path: Path, items: list[ReviewItem], kb_for_task) -> int:
    """Write the findings that need a decision, keeping any decision, note or
    reviewer already typed into an entry that is still pending. Returns the
    number of entries written."""
    existing = {e["id"]: e for e in _read(path)}
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        if item.key in seen or not needs_review(kb_for_task(item.task_name), item):
            continue
        seen.add(item.key)
        entry = _entry(item)
        old = existing.get(item.key, {})
        for key in ("decision", "note", "reviewer"):
            if old.get(key):
                entry[key] = old[key]
        entries.append(entry)
    _write(path, entries)
    return len(entries)


def kb_resolver(config: dict[str, Any], base_dir: Path):
    """Return kb_for_task(task) using each task's configured knowledge base."""
    cache: dict[Path, KnowledgeBase] = {}

    def kb_for_task(task: str) -> KnowledgeBase:
        section = config.get(task) or {}
        path = (base_dir / section.get("knowledge_base_path", "knowledge/learnings.json")).resolve()
        if path not in cache:
            cache[path] = KnowledgeBase.from_config(path, config)
        return cache[path]

    return kb_for_task
