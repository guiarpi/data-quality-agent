"""Unit tests for magnitude-aware suppression in KnowledgeBase (backlog P0.2)."""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from knowledge.knowledge_base import (
    DEFAULT_TOLERANCES,
    KnowledgeBase,
    describe_previously_accepted,
)


@pytest.fixture
def kb(tmp_path: Path) -> KnowledgeBase:
    return KnowledgeBase(tmp_path / "learnings.json")


def accept(kb: KnowledgeBase, column: str, issue_type: str, observed=None, **kw):
    return kb.add_learning(
        column_name=column,
        issue_type=issue_type,
        expected_type="—",
        detail="test",
        resolution=kw.pop("resolution", "false_positive"),
        observed_value=observed,
        **kw,
    )


# ── Basic outcomes ──────────────────────────────────────────────────────────


def test_no_learning_is_new(kb):
    assert kb.check("A", "high_null", 0.9).status == "new"


def test_within_tolerance_is_suppressed(kb):
    accept(kb, "A", "high_null", 0.55)
    assert kb.check("A", "high_null", 0.60).status == "suppressed"


def test_exactly_at_tolerance_is_suppressed(kb):
    accept(kb, "A", "high_null", 0.55)  # default tolerance 0.10
    assert kb.check("A", "high_null", 0.65).status == "suppressed"


def test_beyond_tolerance_is_worse_and_reports_both_values(kb):
    accept(kb, "A", "high_null", 0.55, note="legacy field")
    check = kb.check("A", "high_null", 0.80)
    assert check.status == "worse"
    assert not check.suppress
    field = check.finding_field()
    assert field["accepted_value"] == pytest.approx(0.55)
    assert field["observed_value"] == pytest.approx(0.80)
    assert field["tolerance"] == pytest.approx(0.10)
    assert field["note"] == "legacy field"


def test_improvement_stays_suppressed(kb):
    accept(kb, "A", "high_null", 0.55)
    assert kb.check("A", "high_null", 0.20).status == "suppressed"


def test_count_measure_uses_absolute_tolerance(kb):
    accept(kb, "CHANNEL", "categorical_cleaning", 3)  # default tolerance 2
    assert kb.check("CHANNEL", "categorical_cleaning", 5).status == "suppressed"
    assert kb.check("CHANNEL", "categorical_cleaning", 6).status == "worse"


# ── Migration: learnings written before P0.2 ────────────────────────────────


def test_legacy_learning_without_observed_value_still_suppresses(tmp_path):
    path = tmp_path / "learnings.json"
    path.write_text(json.dumps([{
        "id": "x", "created_at": "2025-01-01T00:00:00+00:00",
        "column_name": "A", "issue_type": "high_null", "expected_type": "—",
        "detail": "", "resolution": "false_positive", "note": "",
    }]))
    kb = KnowledgeBase(path)
    assert kb.check("A", "high_null", 1.0).status == "suppressed"
    assert kb.is_false_positive("A", "high_null") is True


def test_yes_no_issue_types_suppress_without_magnitude(kb):
    accept(kb, "COL", "missing_definition")
    assert kb.check("COL", "missing_definition").status == "suppressed"
    assert "observed_value" not in kb.all_learnings()[0]


def test_non_finite_values_do_not_crash_or_resurface(kb):
    accept(kb, "A", "outlier", 0.01)
    assert kb.check("A", "outlier", math.nan).status == "suppressed"
    assert kb.check("A", "outlier", math.inf).status == "suppressed"
    accept(kb, "B", "outlier", math.nan)
    assert "observed_value" not in kb.latest("B", "outlier")


# ── Latest decision wins ────────────────────────────────────────────────────


def test_latest_decision_wins_over_earlier_false_positive(kb):
    accept(kb, "A", "high_null", 0.55)
    accept(kb, "A", "high_null", 0.55, resolution="confirmed_issue")
    assert kb.check("A", "high_null", 0.55).status == "new"


def test_reaccepting_at_new_level_replaces_old_level(kb):
    accept(kb, "A", "high_null", 0.55)
    assert kb.check("A", "high_null", 0.80).status == "worse"
    accept(kb, "A", "high_null", 0.80)
    assert kb.check("A", "high_null", 0.85).status == "suppressed"


def test_confirmed_issue_is_never_suppressed(kb):
    accept(kb, "A", "high_null", 0.55, resolution="confirmed_issue")
    assert kb.check("A", "high_null", 0.55).status == "new"


def test_acceptance_is_isolated_per_issue_type(kb):
    accept(kb, "A", "high_null", 0.55)
    assert kb.check("A", "always_null").status == "new"
    assert kb.check("B", "high_null", 0.55).status == "new"


# ── Tolerances and config ───────────────────────────────────────────────────


def test_tolerance_is_stored_on_the_learning(kb):
    learning = accept(kb, "A", "impossible_value", 0.02)
    assert learning["tolerance"] == DEFAULT_TOLERANCES["impossible_value"]


def test_stored_tolerance_survives_a_config_change(tmp_path):
    path = tmp_path / "learnings.json"
    accept(KnowledgeBase(path, tolerances={"high_null": 0.30}), "A", "high_null", 0.50)
    strict = KnowledgeBase(path, tolerances={"high_null": 0.01})
    # Accepted with +0.30 — a later, stricter config must not reopen it.
    assert strict.check("A", "high_null", 0.75).status == "suppressed"


def test_from_config_reads_tolerance_and_expiry(tmp_path):
    kb = KnowledgeBase.from_config(
        tmp_path / "l.json",
        {"knowledge_base": {"tolerance": {"high_null": 0.2}, "review_after_days": 30}},
    )
    assert kb.tolerances["high_null"] == 0.2
    assert kb.tolerances["outlier"] == DEFAULT_TOLERANCES["outlier"]
    assert kb.review_after_days == 30


def test_from_config_without_section_uses_defaults(tmp_path):
    kb = KnowledgeBase.from_config(tmp_path / "l.json", {})
    assert kb.tolerances == DEFAULT_TOLERANCES
    assert kb.review_after_days is None


# ── Expiry ──────────────────────────────────────────────────────────────────


def test_expired_learning_is_shown_for_rereview(kb):
    accept(kb, "A", "high_null", 0.55, review_after_days=90)
    later = datetime.now(timezone.utc) + timedelta(days=91)
    check = kb.check("A", "high_null", 0.55, now=later)
    assert check.status == "expired"
    assert check.finding_field()["status"] == "expired"


def test_unexpired_learning_still_suppresses(kb):
    accept(kb, "A", "high_null", 0.55, review_after_days=90)
    later = datetime.now(timezone.utc) + timedelta(days=30)
    assert kb.check("A", "high_null", 0.55, now=later).status == "suppressed"


def test_no_expiry_by_default(kb):
    accept(kb, "A", "high_null", 0.55)
    later = datetime.now(timezone.utc) + timedelta(days=3650)
    assert kb.check("A", "high_null", 0.55, now=later).status == "suppressed"


# ── Labels ──────────────────────────────────────────────────────────────────


def test_describe_shows_both_values_for_rates(kb):
    accept(kb, "A", "high_null", 0.55)
    text = describe_previously_accepted(kb.check("A", "high_null", 0.80).finding_field())
    assert "now worse" in text
    assert "55.0%" in text and "80.0%" in text
    assert "+10 pts" in text


def test_describe_shows_counts_for_categorical(kb):
    accept(kb, "C", "categorical_cleaning", 1)
    text = describe_previously_accepted(kb.check("C", "categorical_cleaning", 5).finding_field())
    assert "accepted at 1" in text and "now 5" in text


def test_finding_field_is_none_when_not_resurfaced(kb):
    assert kb.check("A", "high_null", 0.9).finding_field() is None
    accept(kb, "A", "high_null", 0.9)
    assert kb.check("A", "high_null", 0.9).finding_field() is None
