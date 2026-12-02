from __future__ import annotations

import json
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# The resolutions a human can assign to a finding.
RESOLUTIONS = {"false_positive", "confirmed_issue", "known_exception", "naming_mismatch_fixed"}

# How each issue type's magnitude is measured. A false positive accepted at one
# magnitude stays suppressed only while the current magnitude is within the
# accepted value plus a tolerance; beyond that it is raised again as
# "previously accepted, now worse".
#   rate  — a fraction in [0, 1]; tolerance is in the same units (0.10 = 10 pts)
#   count — a whole number; tolerance is an absolute count
# Issue types not listed here are yes/no (e.g. a missing definition) and have
# nothing to compare, so acceptance suppresses them as before.
MEASURES: dict[str, str] = {
    "high_null": "rate",
    "type_mismatch": "rate",
    "impossible_value": "rate",
    "invalid_entry": "rate",
    "placeholder_value": "rate",
    "whitespace_anomaly": "rate",
    "outlier": "rate",
    "outlier_temporal": "rate",
    "categorical_cleaning": "count",
    "exact_duplicate": "rate",
    "near_duplicate": "rate",
    "duplicate_key": "rate",
    "orphan_key": "rate",
    "null_foreign_key": "rate",
    "parent_key_not_unique": "rate",
    "child_key_not_unique": "rate",
}

# Used when config does not set knowledge_base.tolerance.<issue_type>.
DEFAULT_TOLERANCES: dict[str, float] = {
    "high_null": 0.10,
    "type_mismatch": 0.05,
    "impossible_value": 0.05,
    "invalid_entry": 0.05,
    "placeholder_value": 0.05,
    "whitespace_anomaly": 0.05,
    "outlier": 0.05,
    "outlier_temporal": 0.05,
    "categorical_cleaning": 2,
    "exact_duplicate": 0.01,
    "near_duplicate": 0.01,
    "duplicate_key": 0.01,
    "orphan_key": 0.01,
    "null_foreign_key": 0.05,
    "parent_key_not_unique": 0.01,
    "child_key_not_unique": 0.01,
}

# Floating-point slack so a value exactly at accepted + tolerance stays suppressed.
_EPS = 1e-9


@dataclass(frozen=True)
class SuppressionCheck:
    """Outcome of comparing a finding with the knowledge base.

    status:
      "new"        — no accepted false positive for this pair; report it.
      "suppressed" — accepted, and within tolerance (or nothing to compare).
      "worse"      — accepted, but now beyond the accepted value + tolerance.
      "expired"    — accepted, but its review_after_days has passed.
    """

    status: str
    issue_type: str
    observed_value: float | None = None
    accepted_value: float | None = None
    tolerance: float | None = None
    accepted_at: str | None = None
    note: str = ""

    @property
    def suppress(self) -> bool:
        return self.status == "suppressed"

    def finding_field(self) -> dict[str, Any] | None:
        """The `previously_accepted` dict to attach to a reported finding,
        or None when the finding was never accepted."""
        if self.status not in ("worse", "expired"):
            return None
        return {
            "status": self.status,
            "issue_type": self.issue_type,
            "accepted_value": self.accepted_value,
            "observed_value": self.observed_value,
            "tolerance": self.tolerance,
            "accepted_at": self.accepted_at,
            "note": self.note,
        }


def count_resurfaced(findings: list[dict[str, Any]]) -> int:
    """Number of findings reported again after a previous acceptance."""
    return sum(1 for f in findings if isinstance(f, dict) and f.get("previously_accepted"))


RESURFACED_LABEL = "Previously accepted, now worse or due for re-review"


def finding_annotation(finding: dict[str, Any]) -> str:
    """Markdown suffix for a finding row: the "previously accepted" label, if
    any, followed by the reviewer's prior note, if any."""
    parts = []
    prev = describe_previously_accepted(finding.get("previously_accepted"))
    if prev:
        parts.append(f" **{prev}**")
    if finding.get("prior_note"):
        parts.append(f" _(prior note: {finding['prior_note']})_")
    return "".join(parts)


def format_magnitude(issue_type: str, value: float | None) -> str:
    if value is None:
        return "—"
    if MEASURES.get(issue_type) == "rate":
        return f"{value:.1%}"
    return f"{value:g}"


def describe_previously_accepted(prev: dict[str, Any] | None) -> str:
    """One-line, human-readable label for a `previously_accepted` dict."""
    if not prev:
        return ""
    issue_type = prev.get("issue_type", "")
    accepted = format_magnitude(issue_type, prev.get("accepted_value"))
    now = format_magnitude(issue_type, prev.get("observed_value"))
    date = (prev.get("accepted_at") or "")[:10]
    if prev.get("status") == "worse":
        tol = prev.get("tolerance")
        tol_txt = (
            f"+{tol * 100:g} pts" if MEASURES.get(issue_type) == "rate" else f"+{tol:g}"
        ) if tol is not None else "—"
        return (
            f"⚠ Previously accepted, now worse: accepted at {accepted} on {date} "
            f"(tolerance {tol_txt}), now {now}"
        )
    return f"⏰ Accepted as a false positive on {date} at {accepted}; due for re-review (now {now})"


class KnowledgeBase:
    """Loads, stores, and queries human-reviewed findings.

    Every learning is a dict saved to a JSON file on disk.  The file is
    re-written after every new learning so nothing is lost if the process
    ends early.

    Typical usage
    -------------
    kb = KnowledgeBase(Path("knowledge/learnings.json"))

    # Ask whether to skip a finding, passing its current magnitude
    check = kb.check(column="FCR", issue_type="type_mismatch", observed_value=0.02)
    if check.suppress:
        continue
    finding["previously_accepted"] = check.finding_field()   # None unless worse/expired

    # Save what the human just told us
    kb.add_learning(
        column_name="FCR",
        issue_type="type_mismatch",
        expected_type="Integer/Number",
        detail="float dtype with many non-integer floats",
        resolution="false_positive",
        note="FCR is always 0 or 1; the float dtype is a pandas artefact",
        observed_value=0.02,
    )
    """

    def __init__(
        self,
        path: Path,
        *,
        tolerances: dict[str, float] | None = None,
        review_after_days: int | None = None,
    ) -> None:
        self.path = path
        self.tolerances: dict[str, float] = {**DEFAULT_TOLERANCES, **(tolerances or {})}
        self.review_after_days = review_after_days
        self._learnings: list[dict[str, Any]] = self._load()

    @classmethod
    def from_config(cls, path: Path, config: dict[str, Any]) -> "KnowledgeBase":
        """Build a knowledge base using the top-level `knowledge_base:` config
        section (tolerance per issue type, review_after_days)."""
        kb_cfg = config.get("knowledge_base") or {}
        tolerances = {
            k: float(v) for k, v in (kb_cfg.get("tolerance") or {}).items() if v is not None
        }
        days = kb_cfg.get("review_after_days")
        return cls(
            path,
            tolerances=tolerances,
            review_after_days=int(days) if days is not None else None,
        )

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def latest(self, column: str, issue_type: str) -> dict[str, Any] | None:
        """Return the most recent learning for (column, issue_type), or None.

        The latest decision wins: re-reviewing a finding replaces the earlier
        decision rather than being outvoted by it.
        """
        for learning in reversed(self._learnings):
            if (
                learning.get("column_name") == column
                and learning.get("issue_type") == issue_type
            ):
                return learning
        return None

    def check(
        self,
        column: str,
        issue_type: str,
        observed_value: float | None = None,
        *,
        now: datetime | None = None,
    ) -> SuppressionCheck:
        """Decide whether a finding should be suppressed.

        A finding is suppressed only if its latest learning is a false
        positive and, when both magnitudes are known, the current value is
        within the accepted value plus the tolerance. Learnings recorded
        before magnitudes were stored have no `observed_value` and keep the
        old behaviour: they suppress unconditionally.
        """
        learning = self.latest(column, issue_type)
        if learning is None or learning.get("resolution") != "false_positive":
            return SuppressionCheck(status="new", issue_type=issue_type, observed_value=observed_value)

        accepted = learning.get("observed_value")
        tolerance = learning.get("tolerance")
        if tolerance is None:
            tolerance = self.tolerances.get(issue_type)
        base = dict(
            issue_type=issue_type,
            observed_value=observed_value,
            accepted_value=accepted,
            tolerance=tolerance,
            accepted_at=learning.get("created_at"),
            note=learning.get("note", ""),
        )

        days = learning.get("review_after_days", self.review_after_days)
        if days is not None and _is_expired(learning.get("created_at"), int(days), now):
            return SuppressionCheck(status="expired", **base)

        if (
            accepted is not None
            and observed_value is not None
            and tolerance is not None
            and _finite(accepted)
            and _finite(observed_value)
            and observed_value > accepted + tolerance + _EPS
        ):
            return SuppressionCheck(status="worse", **base)

        return SuppressionCheck(status="suppressed", **base)

    def is_false_positive(
        self, column: str, issue_type: str, observed_value: float | None = None
    ) -> bool:
        """Return True if this finding should be suppressed.

        Kept for compatibility; prefer `check()`, which also says *why* a
        previously accepted finding is being reported again.
        """
        return self.check(column, issue_type, observed_value).suppress

    def get_note(self, column: str, issue_type: str) -> str | None:
        """Return the most recent human note for this (column, issue_type)
        pair, or None if there is no recorded learning."""
        matches = [
            l for l in self._learnings
            if l.get("column_name") == column and l.get("issue_type") == issue_type
        ]
        if not matches:
            return None
        # Return the note from the most recently added match.
        return matches[-1].get("note")

    def add_learning(
        self,
        *,
        column_name: str | None,
        issue_type: str,
        expected_type: str,
        detail: str,
        resolution: str,
        note: str = "",
        observed_value: float | None = None,
        tolerance: float | None = None,
        review_after_days: int | None = None,
        reviewed_by: str | None = None,
        review_source: str | None = None,
    ) -> dict[str, Any]:
        """Record a human-reviewed finding and immediately persist it.

        Parameters
        ----------
        column_name:   CSV column the finding relates to (None for file-level issues).
        issue_type:    One of: type_mismatch, missing_definition, dictionary_only,
                       unmappable_type.
        expected_type: The data type string from the dictionary (e.g. "Integer/Number").
        detail:        The original finding text the human was shown.
        resolution:    One of: false_positive, confirmed_issue, known_exception.
        note:          Optional free-text comment from the human.
        observed_value: The finding's magnitude when reviewed (null rate,
                       violation rate, …). Stored so that a false positive is
                       only suppressed while it stays near this level.
        tolerance:     How far above `observed_value` it may rise and stay
                       suppressed. Defaults to the configured tolerance for
                       the issue type.
        review_after_days: Optional expiry; after this many days the finding
                       is shown again for re-review.
        reviewed_by:   Who made the decision, when known (file-based review).
        review_source: How it was made: "terminal", "file", "scripted".
        """
        if resolution not in RESOLUTIONS:
            raise ValueError(f"resolution must be one of {RESOLUTIONS}, got {resolution!r}")

        learning: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "column_name": column_name,
            "issue_type": issue_type,
            "expected_type": expected_type,
            "detail": detail,
            "resolution": resolution,
            "note": note,
        }
        if observed_value is not None and _finite(observed_value):
            learning["observed_value"] = float(observed_value)
            if tolerance is None:
                tolerance = self.tolerances.get(issue_type)
            if tolerance is not None:
                learning["tolerance"] = float(tolerance)
        if review_after_days is None:
            review_after_days = self.review_after_days
        if review_after_days is not None:
            learning["review_after_days"] = int(review_after_days)
        if reviewed_by:
            learning["reviewed_by"] = reviewed_by
        if review_source:
            learning["review_source"] = review_source
        self._learnings.append(learning)
        self._save()
        return learning

    def all_learnings(self) -> list[dict[str, Any]]:
        """Return a copy of all stored learnings."""
        return list(self._learnings)

    def summary(self) -> dict[str, int]:
        """Return a count of learnings by resolution type."""
        counts: dict[str, int] = {r: 0 for r in RESOLUTIONS}
        for l in self._learnings:
            res = l.get("resolution", "")
            if res in counts:
                counts[res] += 1
        return counts

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _load(self) -> list[dict[str, Any]]:
        """Read learnings from disk.  Returns an empty list if the file
        does not exist or contains something other than a JSON array."""
        if not self.path.is_file():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except (json.JSONDecodeError, OSError):
            pass
        return []

    def _save(self) -> None:
        """Write all learnings to disk as pretty-printed JSON."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(self._learnings, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )


def _finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _is_expired(created_at: str | None, days: int, now: datetime | None) -> bool:
    if not created_at:
        return False
    try:
        created = datetime.fromisoformat(created_at)
    except ValueError:
        return False
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return (now or datetime.now(timezone.utc)) - created > timedelta(days=days)
