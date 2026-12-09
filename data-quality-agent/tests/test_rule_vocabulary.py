"""Domain vocabulary for rule suggestion (backlog F3)."""
from __future__ import annotations

import contextlib
import io
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent import suggest_rules as sr

SHIPPED = sr.load_vocabulary({})


def vocab(column: str, definition: str, data_type: str, terms: list | None = None) -> list[dict[str, Any]]:
    entries = {column: {"definition": definition, "data_type": data_type}}
    text = sr.extract_all(entries)
    return sr.extract_vocabulary(entries, SHIPPED if terms is None else terms, text)


def rule_of(column: str, definition: str, data_type: str) -> dict[str, Any] | None:
    out = vocab(column, definition, data_type)
    assert len(out) <= 1
    if not out:
        return None
    rule = dict(out[0]["rule"])
    del rule["column"]
    return rule


@pytest.mark.parametrize("column, definition, data_type, expected", [
    ("hour_of_day", "Hour of the day the call started", "Integer", {"type": "range", "min": 0, "max": 23}),
    ("pickup_hour", "Hour the ride was requested", "Integer", {"type": "range", "min": 0, "max": 23}),
    ("Start Hour", "When the shift starts", "Integer", {"type": "range", "min": 0, "max": 23}),
    ("minute_of_hour", "Minute past the hour", "Integer", {"type": "range", "min": 0, "max": 59}),
    ("due_day_of_month", "Day of the month the bill is due", "Integer", {"type": "range", "min": 1, "max": 31}),
    ("order_month", "Calendar month of the order, as a number", "Integer", {"type": "range", "min": 1, "max": 12}),
    ("fiscal_quarter", "Quarter of the booking", "Integer", {"type": "range", "min": 1, "max": 4}),
    ("nps", "Customer's Net Promoter Score response", "Integer", {"type": "range", "min": 0, "max": 10}),
    ("conversion_pct", "Share of sessions that converted, as a percentage", "Number",
     {"type": "range", "min": 0, "max": 100}),
    ("churn_probability", "Predicted probability of churn", "Number", {"type": "range", "min": 0, "max": 1}),
    ("trip_distance", "Distance of the trip in miles", "Number", {"type": "range", "min": 0}),
    ("currency", "Currency of the payment", "String", {"type": "pattern", "pattern": "^[A-Z]{3}$"}),
    ("origin", "ISO 3166-1 alpha-3 code of the origin country", "String", {"type": "pattern", "pattern": "^[A-Z]{3}$"}),
    ("dest", "ISO 3166-1 alpha-2 code of the destination", "String", {"type": "pattern", "pattern": "^[A-Z]{2}$"}),
])
def test_vocabulary_suggests(column, definition, data_type, expected):
    rule = rule_of(column, definition, data_type)
    assert rule is not None and {k: rule[k] for k in expected} == expected
    assert rule.get("max") == expected.get("max")


def test_weekday_and_nps_group_enums():
    assert rule_of("weekday", "Day of the week, Monday through Sunday", "String")["allowed"][0] == "Monday"
    assert rule_of("nps_group", "Respondent group", "String")["allowed"] == ["promoter", "passive", "detractor"]


def test_uuid_pattern_accepts_and_rejects():
    import re
    pattern = re.compile(rule_of("session_uuid", "Session UUID", "String")["pattern"])
    assert pattern.match("123e4567-e89b-12d3-a456-426614174000")
    assert not pattern.match("123e4567-e89b-12d3-a456")


@pytest.mark.parametrize("column, definition, data_type", [
    ("hours_worked", "Hours worked in the pay period", "Number"),           # a duration, not an hour of day
    ("months_since_signup", "Number of months since signup", "Integer"),
    ("percent_of_target", "Sales as a percentage of target; above 100 when beaten", "Number"),
    ("revenue_growth_pct", "Revenue growth as a percentage; negative for a decline", "Number"),
    ("nps_change", "Change in NPS since the previous quarter", "Integer"),
    ("timezone_offset_hours", "Offset from UTC, in hours", "Number"),
    ("quarter_label", "Fiscal quarter label, such as 2024-Q3", "String"),   # text: no numeric range
    ("hour_bucket", "Two-hour window of the day (e.g. 08-10)", "String"),
    ("is_weekday", "True on a weekday", "Boolean"),
    ("weekday_type", "Whether the day is a weekday or weekend", "String"),
    ("delivered_at", "Hour of the day and date of delivery", "Timestamp"),
    ("currency_amount", "Amount in the original currency", "Number"),
    ("country_name", "Full name of the country", "String"),
    ("minutes_on_hold", "Minutes the caller waited on hold", "Integer"),
    ("billing_hour", "Billable hours logged against the ticket", "Number"),   # name says hour, text says hours
    ("charge_per_hour", "Price charged per hour of work, in USD", "Number"),
    ("consultant_hour", "Hourly rate of the consultant", "Number"),
    ("cost_per_minute", "Cost of the call per minute", "Number"),
    ("revenue_per_month", "Revenue booked per month", "Number"),
    ("subscription_month", "Monthly fee of the subscription", "Number"),
    ("sales_per_quarter", "Average sales per quarter", "Number"),
])
def test_vocabulary_stays_quiet(column, definition, data_type):
    assert vocab(column, definition, data_type) == []


def test_definition_text_wins_over_the_vocabulary():
    entries = {"nps": {"definition": "NPS, recoded (1-5)", "data_type": "Integer"}}
    text = sr.extract_all(entries)
    assert sr.extract_vocabulary(entries, SHIPPED, text) == []
    assert text[0]["rule"]["max"] == 5


def test_suggestion_shape():
    s = vocab("hour_of_day", "Hour of the day", "Integer")[0]
    assert s["task"] == "impossible_values" and s["sources"] == ["vocabulary"]
    assert s["confidence"] == sr.DEFAULT_VOCABULARY_CONFIDENCE
    assert s["evidence"].startswith("vocabulary: hour of the day")


def test_n_point_scale_is_read_from_the_text():
    out = sr.extract_from_definition("satisfaction", "Satisfaction on a five-point scale", "Integer")
    assert out[0]["rule"] == {"type": "range", "column": "satisfaction", "min": 1, "max": 5}
    assert out[0]["sources"] == ["dictionary_text"]
    assert sr.extract_from_definition("effort", "Rated on a 7-point Likert scale", "Integer")[0]["rule"]["max"] == 7
    assert sr.extract_from_definition("x", "On a 1-point scale", "Integer") == []


def test_net_promoter_is_not_a_signed_quantity():
    assert not sr._SIGNED.search("Net Promoter Score")
    assert sr._SIGNED.search("Net revenue after refunds")


# ---------------------------------------------------------------------------
# Project terms and validation
# ---------------------------------------------------------------------------

TIER = {"name": "plan tier", "applies_to": "text", "column": "(?:^|_)tier$",
        "rule": {"type": "enum", "allowed": ["free", "pro", "enterprise"]}, "confidence": 0.7}


def test_project_terms_come_first_and_can_replace_shipped_ones():
    terms = sr.load_vocabulary({"vocabulary": [
        {"name": "our hours", "applies_to": "number", "column": "(?:^|_)hour$", "rule": {"type": "range", "min": 1, "max": 24}},
        TIER]})
    assert terms[0]["name"] == "our hours" and len(terms) == len(SHIPPED) + 2
    out = vocab("plan_tier", "Plan", "String", terms) + vocab("start_hour", "Start", "Integer", terms)
    assert [(s["rule"].get("allowed"), s["rule"].get("max"), s["confidence"]) for s in out] == [
        (["free", "pro", "enterprise"], None, 0.7), (None, 24, 0.6)]


def test_shipped_vocabulary_can_be_turned_off():
    assert sr.load_vocabulary({"use_shipped_vocabulary": False}) == []
    assert len(sr.load_vocabulary({"use_shipped_vocabulary": False, "vocabulary": [TIER]})) == 1


@pytest.mark.parametrize("term, message", [
    ("x", "must be a mapping"),
    ({"applies_to": "text", "column": "a", "rule": {"type": "pattern", "pattern": "a"}}, "needs a name"),
    ({**TIER, "applies_to": "date"}, "applies_to must be one of"),
    ({**TIER, "column": "("}, "column does not compile"),
    ({**TIER, "column": None}, "needs a column regex"),
    ({**TIER, "rule": {"type": "enum", "allowed": ["a"], "column": "c"}}, "without a column"),
    ({**TIER, "rule": {"type": "enum", "allowed": ["a"]}}, "allowed must be a list"),
    ({**TIER, "applies_to": "number"}, "does not apply to number columns"),
    ({**TIER, "confidence": 0}, "confidence must be"),
    ({**TIER, "confidence": True}, "confidence must be"),
])
def test_bad_project_terms_are_refused_with_a_reason(term, message):
    with pytest.raises(sr.VocabularyError, match=message) as info:
        sr.load_vocabulary({"vocabulary": [term], "use_shipped_vocabulary": False})
    assert "rule_suggestion.vocabulary[0]" in str(info.value)


def test_vocabulary_must_be_a_list():
    with pytest.raises(sr.VocabularyError) as info:
        sr.load_vocabulary({"vocabulary": {"name": "x"}})
    assert str(info.value) == "rule_suggestion.vocabulary must be a list of terms"


def test_an_empty_regex_is_refused():
    with pytest.raises(sr.VocabularyError) as info:
        sr.load_vocabulary({"vocabulary": [{**TIER, "definition": ""}], "use_shipped_vocabulary": False})
    assert str(info.value) == "rule_suggestion.vocabulary[0] 'plan tier': definition must be a regex string"


def test_a_bad_term_in_a_vocabulary_file_is_named_by_file_and_position(tmp_path):
    path = tmp_path / "words.yaml"
    path.write_text(yaml.safe_dump({"terms": [TIER, {**TIER, "confidence": 2}]}), encoding="utf-8")
    with pytest.raises(sr.VocabularyError) as info:
        sr.load_vocabulary({}, path)
    assert str(info.value).startswith("words.yaml[1] 'plan tier': confidence must be")


@pytest.mark.parametrize("confidence, kept", [(1, 1.0), (0.123, 0.12)])
def test_term_confidence_up_to_one_rounded_to_two_places(confidence, kept):
    [term] = sr.load_vocabulary({"vocabulary": [{**TIER, "confidence": confidence}],
                                 "use_shipped_vocabulary": False})
    assert term["confidence"] == kept


def test_term_regexes_ignore_case():
    [term] = sr.load_vocabulary({"vocabulary": [{**TIER, "column": None, "definition": "Subscription PLAN"}],
                                 "use_shipped_vocabulary": False})
    assert term["definition"].search("the subscription plan of the account")


def test_column_key_folds_case_and_trims_separators():
    assert sr._column_key("__Plan Tier__") == "plan_tier"
    assert sr._column_key("Plan-Tier (v2)") == "plan_tier_v2"


def test_vocabulary_skips_timestamps_and_signed_columns_but_goes_on():
    """A skipped column (timestamp, signed or already covered) does not stop the next one."""
    terms = sr.load_vocabulary({"vocabulary": [TIER], "use_shipped_vocabulary": False})
    entries = {"a_tier": {"definition": "When", "data_type": "Timestamp"},
               "b_tier": {"definition": "Change in plan", "data_type": "String"},
               "c_tier": {"definition": "Plan", "data_type": "String"},
               "d_tier": {"definition": "Plan"}}            # no data type: text
    existing = [{"task": "invalid_entries", "rule": {"column": "C_TIER"}}]
    out = sr.extract_vocabulary(entries, terms, existing)
    assert [s["rule"]["column"] for s in out] == ["d_tier"]
    assert out[0]["evidence"] == "vocabulary: plan tier ('_tier')"


def test_shipped_file_is_valid_and_ordered():
    raw = yaml.safe_load(sr.VOCABULARY_PATH.read_text(encoding="utf-8"))["terms"]
    assert len(SHIPPED) == len(raw) >= 15
    names = [t["name"] for t in SHIPPED]
    assert names.index("minute of the hour") < names.index("hour of the day")      # specific first
    assert names.index("day of the month") < names.index("month of the year")


def test_command_reports_vocabulary_suggestions_and_bad_terms(tmp_path, capsys):
    (tmp_path / "dictionary.md").write_text(
        "| Column | Definition | Data Type |\n|---|---|---|\n"
        "| HOUR_OF_DAY | Hour of the day the call started | Integer |\n"
        "| CHANNEL | Channel (email, chat) | String |\n", encoding="utf-8")
    config = {"data_dictionary": {"dictionary_path": "dictionary.md"},
              "rule_suggestion": {"output_dir": "out", "dry_run": False}}
    path, doc = sr.run_suggestions(config, tmp_path)
    assert doc["summary"]["from_vocabulary"] == 1 and doc["summary"]["from_dictionary_text"] == 1
    hour = next(s for s in doc["suggestions"] if s["rule"]["column"] == "HOUR_OF_DAY")
    assert hour["sources"] == ["vocabulary"] and hour["rule"]["label"] == "hour_of_day_range"

    (tmp_path / "c.yaml").write_text(yaml.safe_dump({**config, "rule_suggestion": {
        "vocabulary": [{"name": "bad", "applies_to": "text", "column": "("}]}}), encoding="utf-8")
    import os
    cwd = os.getcwd()
    try:
        os.chdir(tmp_path)
        with contextlib.redirect_stdout(io.StringIO()):
            assert sr.main(["--config", "c.yaml"]) == 2
    finally:
        os.chdir(cwd)
    assert "ERROR: vocabulary: rule_suggestion.vocabulary[0] 'bad'" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Scores
# ---------------------------------------------------------------------------

def test_holdout_set_is_well_formed():
    from ci.rule_suggestion_eval_set import CASES as SEEN
    from ci.rule_vocabulary_holdout_set import CASES
    assert len(CASES) == 33 and len({c["column"] for c in CASES}) == 33
    assert not {c["column"] for c in CASES} & {c["column"] for c in SEEN}
    assert sum(not c["expected"] for c in CASES) == 9


def test_scores_floor():
    """A floor, not a target: falling below these means a regression."""
    from ci.eval_rule_suggestion import evaluate
    from ci.rule_vocabulary_holdout_set import CASES as HOLDOUT
    held = evaluate({}, None, HOLDOUT)
    assert held["dictionary_text"]["all"]["matched"] == 7
    v = held["with_vocabulary"]["all"]
    assert v["matched"] >= 22 and v["suggested"] - v["matched"] <= 1       # the one wrong rule predates F3
    assert v["no_rule_rows_given_a_rule"] == held["dictionary_text"]["all"]["no_rule_rows_given_a_rule"]
    seen = evaluate({}, None)["with_vocabulary"]
    assert seen["all"]["precision"] == 1.0 and seen["hard"]["matched"] >= 5
    assert seen["all"]["no_rule_rows_given_a_rule"] == 0


def test_eval_script_scores_the_holdout_set(tmp_path, capsys):
    from ci import eval_rule_suggestion as ev
    assert ev.main(["--deterministic", "--set", "holdout", "--out-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "(holdout) — 33 dictionary rows" in out and "Definition text + vocabulary" in out
    assert next(tmp_path.glob("rule_eval_holdout_deterministic_*.json"))
