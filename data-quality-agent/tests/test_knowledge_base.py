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


# ── Gaps found by mutation testing (P1.3) ───────────────────────────────────

from knowledge.knowledge_base import (  # noqa: E402
    count_resurfaced,
    finding_annotation,
    format_magnitude,
)


def test_get_note_returns_the_latest_note_for_the_exact_pair(kb):
    accept(kb, "A", "high_null", 0.5, note="first")
    accept(kb, "A", "high_null", 0.5, note="second")
    accept(kb, "A", "always_null", note="other issue")
    accept(kb, "B", "high_null", 0.5, note="other column")
    assert kb.get_note("A", "high_null") == "second"
    assert kb.get_note("A", "outlier") is None


def test_summary_counts_learnings_by_resolution(kb):
    accept(kb, "A", "high_null", 0.5)
    accept(kb, "B", "high_null", 0.5, resolution="confirmed_issue")
    accept(kb, "C", "high_null", 0.5, resolution="confirmed_issue")
    assert kb.summary() == {"false_positive": 1, "confirmed_issue": 2,
                            "known_exception": 0, "naming_mismatch_fixed": 0}


def test_learning_record_fields(kb):
    import uuid
    learning = kb.add_learning(column_name="A", issue_type="type_mismatch", expected_type="Integer",
                               detail="12% non-numeric", resolution="false_positive")
    uuid.UUID(learning["id"])                                   # a real UUID
    assert datetime.fromisoformat(learning["created_at"]).tzinfo is not None
    assert (learning["expected_type"], learning["detail"], learning["note"]) == ("Integer", "12% non-numeric", "")


def test_invalid_resolution_is_rejected_with_a_message(kb):
    with pytest.raises(ValueError, match="resolution must be one of"):
        accept(kb, "A", "high_null", 0.5, resolution="maybe")


def test_configured_tolerance_applies_when_a_learning_has_none(tmp_path):
    path = tmp_path / "l.json"
    path.write_text(json.dumps([{"column_name": "A", "issue_type": "high_null",
                                 "resolution": "false_positive", "observed_value": 0.5,
                                 "created_at": "2026-01-01T00:00:00+00:00"}]))
    kb = KnowledgeBase(path, tolerances={"high_null": 0.2})
    assert kb.check("A", "high_null", 0.69).status == "suppressed"
    assert kb.check("A", "high_null", 0.71).status == "worse"


def test_knowledge_base_default_expiry_applies_to_old_learnings(tmp_path):
    path = tmp_path / "l.json"
    path.write_text(json.dumps([{"column_name": "A", "issue_type": "high_null",
                                 "resolution": "false_positive", "observed_value": 0.5,
                                 "created_at": "2026-01-01T00:00:00+00:00"}]))
    kb = KnowledgeBase(path, review_after_days=30)
    later = datetime(2026, 3, 1, tzinfo=timezone.utc)
    assert kb.check("A", "high_null", 0.5, now=later).status == "expired"


def test_add_learning_stores_the_default_expiry(tmp_path):
    kb = KnowledgeBase(tmp_path / "l.json", review_after_days=45)
    assert accept(kb, "A", "high_null", 0.5)["review_after_days"] == 45


@pytest.mark.parametrize("created_at, expired", [
    ("2026-01-01T00:00:00", True),              # no timezone: read as UTC
    ("not a date", False),                       # unparseable: never expires
    (None, False),
])
def test_expiry_handles_naive_and_bad_timestamps(created_at, expired):
    from knowledge.knowledge_base import _is_expired
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    assert _is_expired(created_at, 30, now) is expired


def test_expiry_boundary_is_strict():
    from knowledge.knowledge_base import _is_expired
    created = "2026-01-01T00:00:00+00:00"
    assert _is_expired(created, 30, datetime(2026, 1, 31, tzinfo=timezone.utc)) is False   # exactly 30 days
    assert _is_expired(created, 30, datetime(2026, 1, 31, 0, 0, 1, tzinfo=timezone.utc)) is True


def test_is_false_positive_respects_magnitude(kb):
    accept(kb, "A", "high_null", 0.5)
    assert kb.is_false_positive("A", "high_null", 0.55) is True
    assert kb.is_false_positive("A", "high_null", 0.9) is False


def test_non_numeric_observed_value_is_not_stored(kb):
    assert "observed_value" not in accept(kb, "A", "high_null", "lots")


def test_finding_field_carries_date_and_note(kb):
    accept(kb, "A", "high_null", 0.5, note="optional")
    field = kb.check("A", "high_null", 0.9).finding_field()
    assert field["accepted_at"] == kb.latest("A", "high_null")["created_at"]
    assert field["note"] == "optional" and field["issue_type"] == "high_null"


def test_new_check_carries_issue_and_value():
    from knowledge.knowledge_base import SuppressionCheck  # noqa: F401
    kb_ = KnowledgeBase(Path("/nonexistent/l.json"))
    check = kb_.check("A", "high_null", 0.7)
    assert (check.issue_type, check.observed_value) == ("high_null", 0.7)


def test_labels_exact_text():
    worse = {"status": "worse", "issue_type": "high_null", "accepted_value": 0.4,
             "observed_value": 0.55, "tolerance": 0.1, "accepted_at": "2026-12-01T10:00:00+00:00"}
    assert describe_previously_accepted(worse) == (
        "⚠ Previously accepted, now worse: accepted at 40.0% on 2026-12-01 "
        "(tolerance +10 pts), now 55.0%")
    counts = {**worse, "issue_type": "categorical_cleaning", "accepted_value": 1,
              "observed_value": 5, "tolerance": 2}
    assert "(tolerance +2)" in describe_previously_accepted(counts)
    assert "(tolerance —)" in describe_previously_accepted({**worse, "tolerance": None})
    expired = {**worse, "status": "expired"}
    assert describe_previously_accepted(expired) == (
        "⏰ Accepted as a false positive on 2026-12-01 at 40.0%; due for re-review (now 55.0%)")
    assert "on  at" in describe_previously_accepted({**expired, "accepted_at": None})
    assert describe_previously_accepted({"status": "worse", "accepted_value": 3, "observed_value": 9,
                                         "tolerance": 1}).endswith("now 9")
    assert describe_previously_accepted(None) == ""
    assert format_magnitude("high_null", None) == "—"


def test_finding_annotation_combines_label_and_note():
    prev = {"status": "expired", "issue_type": "outlier", "accepted_value": 0.01,
            "observed_value": 0.02, "accepted_at": "2026-01-01"}
    text = finding_annotation({"previously_accepted": prev, "prior_note": "seasonal"})
    assert text.startswith(" **⏰ Accepted") and text.endswith(" _(prior note: seasonal)_")
    assert finding_annotation({"prior_note": "x"}) == " _(prior note: x)_"
    assert finding_annotation({}) == ""


def test_count_resurfaced_counts_only_labelled_findings():
    assert count_resurfaced([{}, {"previously_accepted": None}, {"previously_accepted": {"x": 1}}, "junk"]) == 1


def test_saved_file_is_readable_and_creates_folders(tmp_path):
    kb = KnowledgeBase(tmp_path / "a" / "b" / "learnings.json")
    accept(kb, "Café", "high_null", 0.5, note="naïve")
    text = (tmp_path / "a" / "b" / "learnings.json").read_text(encoding="utf-8")
    assert "Café" in text and "naïve" in text                   # not é escapes
    assert text.startswith("[\n  {\n    ")                      # one key per line: diffs cleanly
    assert KnowledgeBase(tmp_path / "a" / "b" / "learnings.json").latest("Café", "high_null")["note"] == "naïve"


def test_corrupt_or_non_list_file_loads_as_empty(tmp_path):
    for content in ("{not json", '{"a": 1}'):
        path = tmp_path / "l.json"
        path.write_text(content)
        assert KnowledgeBase(path).all_learnings() == []


def test_finding_annotation_exact_text():
    prev = {"status": "expired", "issue_type": "outlier", "accepted_value": 0.01,
            "observed_value": 0.02, "accepted_at": "2026-01-01"}
    assert finding_annotation({"previously_accepted": prev, "prior_note": "seasonal"}) == (
        " **⏰ Accepted as a false positive on 2026-01-01 at 1.0%; due for re-review (now 2.0%)**"
        " _(prior note: seasonal)_")


def test_legacy_learning_without_note_resurfaces_with_empty_note(tmp_path):
    path = tmp_path / "l.json"
    path.write_text(json.dumps([{"column_name": "A", "issue_type": "high_null",
                                 "resolution": "false_positive", "observed_value": 0.1}]))
    assert KnowledgeBase(path).check("A", "high_null", 0.9).finding_field()["note"] == ""


def test_expiry_uses_the_current_time_when_none_is_given(kb):
    """The real code path passes no `now`: it must compare timezone-aware times."""
    accept(kb, "A", "high_null", 0.5, review_after_days=1)
    kb._learnings[-1]["created_at"] = "2000-01-01T00:00:00+00:00"
    assert kb.check("A", "high_null", 0.5).status == "expired"
