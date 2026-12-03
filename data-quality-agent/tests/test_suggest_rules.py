"""Rule suggestion from the data dictionary (backlog P3.1).

No test calls the network: the LLM path uses fake clients.
"""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest
import yaml

from agent import suggest_rules as sr
from agent.tasks.base_task import RunContext
from agent.tasks.impossible_values import ImpossibleValuesTask
from agent.tasks.invalid_entries import InvalidEntriesTask


def one(column: str, definition: str, data_type: str) -> list[dict[str, Any]]:
    return sr.extract_from_definition(column, definition, data_type)


def only_rule(column: str, definition: str, data_type: str) -> dict[str, Any]:
    found = one(column, definition, data_type)
    assert len(found) == 1, found
    return found[0]["rule"]


# ---------------------------------------------------------------------------
# Deterministic extraction
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("definition, lo, hi", [
    ("Net Promoter Score (0–10)", 0, 10),          # en dash
    ("Score (1-5)", 1, 5),                          # hyphen
    ("Rating (1 — 5)", 1, 5),                       # em dash with spaces
    ("Temperature (30.5-45.0)", 30.5, 45),
    ("Longitude of the store (-74.3 to -73.6)", -74.3, -73.6),
    ("Star rating, between 1 and 5", 1, 5),
    ("Discount from 0 to 100 percent", 0, 100),
    ("Seats; at least 1 and at most 9", 1, 9),
])
def test_explicit_ranges(definition, lo, hi):
    rule = only_rule("x", definition, "Integer/Number")
    assert (rule["type"], rule["min"], rule["max"]) == ("range", lo, hi)


def test_explicit_range_is_high_confidence_and_quotes_its_evidence():
    found = one("NPS", "Net Promoter Score (0–10)", "Integer")[0]
    assert found["confidence"] == 0.9
    assert found["evidence"] == "(0–10)"
    assert found["task"] == "impossible_values"
    assert found["sources"] == ["dictionary_text"]


def test_reversed_bounds_are_not_a_range():
    assert one("x", "Odd text (10-1)", "Number") == []


def test_one_sided_bounds():
    assert only_rule("x", "Retries, at most 3", "Integer") == {"type": "range", "column": "x", "max": 3}
    assert only_rule("x", "Size, at least 2", "Integer") == {"type": "range", "column": "x", "min": 2}


@pytest.mark.parametrize("column, definition", [
    ("wait", "Time in seconds the contact spent waiting"),
    ("msgs", "Number of messages sent by the bot"),
    ("age", "Age of the patient in years"),
    ("gap", "Hours between this contact and the next"),
])
def test_counts_and_durations_are_non_negative(column, definition):
    found = one(column, definition, "Integer")
    assert [f["rule"] for f in found] == [{"type": "range", "column": column, "min": 0}]
    assert found[0]["confidence"] == 0.6


def test_unit_in_the_column_name_gives_a_weaker_non_negative_guess():
    found = one("HOLD_TIME_SEC", "Hold time", "Integer")
    assert found[0]["rule"]["min"] == 0 and found[0]["confidence"] == 0.5


@pytest.mark.parametrize("definition", [
    "Account balance in USD; negative when overdrawn",
    "Change in temperature since the last reading, in degrees",
    "Difference in days between the two dates",
])
def test_signed_quantities_get_no_minimum(definition):
    assert one("value_days", definition, "Number") == []


def test_latitude_and_longitude_have_world_bounds():
    assert only_rule("latitude", "Geo based latitude", "Number") == \
        {"type": "range", "column": "latitude", "min": -90, "max": 90}
    assert only_rule("lng", "Point position", "Number") == \
        {"type": "range", "column": "lng", "min": -180, "max": 180}


def test_an_explicit_range_beats_the_well_known_one():
    rule = only_rule("latitude", "Latitude within NYC (40.4-41.0)", "Number")
    assert (rule["min"], rule["max"]) == (40.4, 41)


@pytest.mark.parametrize("column, definition", [
    ("AGENT_ID", "Unique identifier of the agent"),
    ("x_coord", "Geo validated X coordinate"),
    ("amount", "Order amount"),
])
def test_plain_numbers_get_no_rule(column, definition):
    assert one(column, definition, "Integer/Number") == []


@pytest.mark.parametrize("definition, allowed, confidence", [
    ("Channel used (email, chat, phone, portal)", ["email", "chat", "phone", "portal"], 0.85),
    ("Blood group (A, B, AB or O)", ["A", "B", "AB", "O"], 0.85),
    ("Payment status, one of pending, paid or refunded", ["pending", "paid", "refunded"], 0.85),
    ("How it was submitted: Phone, Online, Mobile, Other or Unknown",
     ["Phone", "Online", "Mobile", "Other", "Unknown"], 0.75),
    ("Team (tier-1, tier-2, solutions-engineering)", ["tier-1", "tier-2", "solutions-engineering"], 0.85),
    ("Size code: S, M, L or XL", ["S", "M", "L", "XL"], 0.75),
])
def test_closed_lists_become_enums(definition, allowed, confidence):
    found = one("col", definition, "String/Text")
    assert len(found) == 1
    rule = found[0]["rule"]
    assert rule == {"type": "enum", "column": "col", "allowed": allowed, "case_insensitive": True}
    assert found[0]["task"] == "invalid_entries"
    assert found[0]["confidence"] == confidence


@pytest.mark.parametrize("definition", [
    "Topic of the attempt (e.g. password-reset, billing-faq)",
    "Area (eg billing, integrations)",
    "Cuisine served (Italian, Chinese, Mexican, etc.)",
    "Feature area, such as: billing, reporting",
    "Support ticket ID linked to this contact, if applicable",
    "Window (0, 10)",
    "Region (one region per account, set by sales)",
    "Free-text comment submitted by the customer",
    "Status (open)",
    "Code (A, a)",
])
def test_example_lists_and_prose_are_not_enums(definition):
    assert one("col", definition, "String") == []


@pytest.mark.parametrize("definition, pattern", [
    ("Calendar month (YYYY-MM)", r"^\d{4}-\d{2}$"),
    ("Date as text, format YYYY-MM-DD", r"^\d{4}-\d{2}-\d{2}$"),
    ("Shift start (HH:MM, 24-hour clock)", r"^\d{2}:\d{2}$"),
    ("Clock time HH:MM:SS", r"^\d{2}:\d{2}:\d{2}$"),
    ("Incident location zip code", sr.ZIP_PATTERN),
    ("Customer's email address", sr.EMAIL_PATTERN),
])
def test_formats_become_patterns_and_never_also_enums(definition, pattern):
    assert only_rule("col", definition, "String") == {"type": "pattern", "column": "col", "pattern": pattern}


def test_zip_in_the_column_name():
    assert only_rule("incident_zip", "Where it happened", "String")["pattern"] == sr.ZIP_PATTERN


def test_email_as_a_channel_value_is_not_an_email_format():
    assert only_rule("channel", "Channel (email, chat)", "String")["type"] == "enum"


@pytest.mark.parametrize("data_type", ["Boolean", "Timestamp"])
def test_booleans_and_timestamps_get_no_rule(data_type):
    assert one("flag", "True if abandoned within 10 seconds (0-10)", data_type) == []


def test_extract_all_reads_every_row_in_order():
    entries = {"a": {"definition": "Score (0-10)", "data_type": "Integer"},
               "b": {"definition": "Free text", "data_type": "String"},
               "c": {"definition": "Kind (x, y)", "data_type": "String"}}
    assert [s["rule"]["column"] for s in sr.extract_all(entries)] == ["a", "c"]


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

COLUMNS = {"nps": "NPS", "channel": "CHANNEL", "month": "MONTH"}


def test_validate_normalises_the_column_to_the_dictionary_spelling():
    task, rule = sr.validate_rule(None, {"type": "range", "column": "nps", "min": 0, "max": 10.0}, COLUMNS)
    assert task == "impossible_values"
    assert rule == {"type": "range", "column": "NPS", "min": 0, "max": 10}


def test_validate_enum_and_pattern():
    _, enum = sr.validate_rule("invalid_entries", {"type": "enum", "column": "CHANNEL",
                                                   "allowed": [" email ", "chat", 3]}, COLUMNS)
    assert enum == {"type": "enum", "column": "CHANNEL", "allowed": ["email", "chat", "3"], "case_insensitive": True}
    _, pattern = sr.validate_rule(None, {"type": "pattern", "column": "MONTH", "pattern": r"^\d{4}$",
                                         "label": " m ", "description": ""}, COLUMNS)
    assert pattern == {"type": "pattern", "column": "MONTH", "pattern": r"^\d{4}$", "label": "m"}


@pytest.mark.parametrize("task, rule, message", [
    (None, "range", "not an object"),
    (None, {"type": "date_order", "column": "NPS"}, "is not one of"),
    ("invalid_entries", {"type": "range", "column": "NPS", "min": 0}, "does not belong"),
    ("no_such_task", {"type": "range", "column": "NPS", "min": 0}, "does not belong"),
    (None, {"type": "range", "min": 0}, "column is missing"),
    (None, {"type": "range", "column": "  ", "min": 0}, "column is missing"),
    (None, {"type": "range", "column": "OTHER", "min": 0}, "not in the data dictionary"),
    (None, {"type": "range", "column": "NPS"}, "needs min, max"),
    (None, {"type": "range", "column": "NPS", "min": 5, "max": 1}, "greater than max"),
    (None, {"type": "range", "column": "NPS", "min": True}, "must be a number"),
    (None, {"type": "range", "column": "NPS", "min": "0"}, "must be a number"),
    (None, {"type": "range", "column": "NPS", "max": float("inf")}, "finite"),
    (None, {"type": "enum", "column": "CHANNEL", "allowed": ["email"]}, "list of 2"),
    (None, {"type": "enum", "column": "CHANNEL", "allowed": "email, chat"}, "list of 2"),
    (None, {"type": "enum", "column": "CHANNEL", "allowed": ["a"] * 51}, "list of 2"),
    (None, {"type": "enum", "column": "CHANNEL", "allowed": ["email", "Email"]}, "repeat"),
    (None, {"type": "enum", "column": "CHANNEL", "allowed": ["email", None]}, "non-empty"),
    (None, {"type": "enum", "column": "CHANNEL", "allowed": ["email", ""]}, "non-empty"),
    (None, {"type": "enum", "column": "CHANNEL", "allowed": ["email", False]}, "non-empty"),
    (None, {"type": "pattern", "column": "MONTH", "pattern": "("}, "does not compile"),
    (None, {"type": "pattern", "column": "MONTH", "pattern": ""}, "1 to"),
    (None, {"type": "pattern", "column": "MONTH", "pattern": "a" * 301}, "1 to"),
])
def test_validate_rejects(task, rule, message):
    with pytest.raises(sr.InvalidRule, match=message):
        sr.validate_rule(task, rule, COLUMNS)


def test_validate_without_columns_accepts_any_column():
    assert sr.validate_rule(None, {"type": "range", "column": "anything", "min": 0})[1]["column"] == "anything"


@pytest.mark.parametrize("value, expected", [
    (0.8, 0.8), (1.7, 1.0), (-1, 0.0), ("high", 0.5), (None, 0.5), (True, 0.5), (float("nan"), 0.5),
])
def test_confidence_is_clamped_with_a_neutral_default(value, expected):
    assert sr._confidence(value) == expected


# ---------------------------------------------------------------------------
# LLM suggestions (fake clients)
# ---------------------------------------------------------------------------

ENTRIES = {
    "NPS": {"definition": "Customer's Net Promoter Score response", "data_type": "Integer"},
    "CHANNEL": {"definition": "Channel used", "data_type": "String"},
    "IS_VIP": {"definition": "True if VIP", "data_type": "Boolean"},
    "COMMENT": {"definition": "Free | text", "data_type": "String"},
}


def response(text: str, *, stop: str = "end_turn", model: str = "claude-test",
             thinking: bool = False) -> Any:
    content = [SimpleNamespace(type="text", text=text)]
    if thinking:
        content.insert(0, SimpleNamespace(type="thinking", thinking="..."))
    return SimpleNamespace(stop_reason=stop, model=model, content=content)


class Client:
    def __init__(self, *answers: Any) -> None:
        self.messages = self
        self.answers = list(answers)
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        answer = self.answers.pop(0) if self.answers else response('{"rules": []}')
        if isinstance(answer, Exception):
            raise answer
        return answer


def llm(rules: list[Any], **kw: Any) -> Any:
    return response(json.dumps({"rules": rules}), **kw)


def test_llm_proposals_are_validated_and_recorded():
    client = Client(llm([
        {"type": "range", "column": "nps", "min": 0, "max": 10, "confidence": 0.7,
         "evidence": "Net Promoter Score"},
        {"type": "enum", "column": "CHANNEL", "allowed": ["web"]},            # too short
        {"type": "range", "column": "IS_VIP", "min": 0, "max": 1},            # Boolean column
        {"type": "range", "column": "NOT_THERE", "min": 0},                  # unknown column
        "not an object",
    ], model="claude-answered"))
    found, info = sr.suggest_with_llm(ENTRIES, {"model": "claude-req"}, client)
    assert found == [{"task": "impossible_values",
                      "rule": {"type": "range", "column": "NPS", "min": 0, "max": 10},
                      "confidence": 0.7, "sources": ["llm"], "evidence": "Net Promoter Score"}]
    assert info["models_answered"] == ["claude-answered"]
    assert info["model_requested"] == "claude-req"
    assert info["requests"] == 1 and info["failed_requests"] == []
    reasons = [r["reason"] for r in info["rejected"]]
    assert len(reasons) == 4
    assert any("list of 2" in r for r in reasons)
    assert any("Boolean column" in r for r in reasons)
    assert any("not in the data dictionary" in r for r in reasons)
    assert any("not an object" in r for r in reasons)


def test_llm_request_carries_the_dictionary_rows_and_settings():
    client = Client()
    sr.suggest_with_llm(ENTRIES, {"model": "m", "max_tokens": 999}, client)
    call = client.calls[0]
    assert call["model"] == "m" and call["max_tokens"] == 999
    assert "range" in call["system"] and "e.g." in call["system"]
    text = call["messages"][0]["content"]
    assert "| NPS | Customer's Net Promoter Score response | Integer |" in text
    assert "| COMMENT | Free / text | String |" in text   # a pipe would break the table


def test_llm_rows_are_sent_in_chunks():
    client = Client()
    _, info = sr.suggest_with_llm(ENTRIES, {"rows_per_request": 3}, client)
    assert info["requests"] == 2 == len(client.calls)
    assert "IS_VIP" in client.calls[0]["messages"][0]["content"]
    assert "COMMENT" in client.calls[1]["messages"][0]["content"]
    assert "NPS" not in client.calls[1]["messages"][0]["content"]


def test_llm_default_model_and_tokens():
    client = Client()
    sr.suggest_with_llm(ENTRIES, {}, client)
    from agent.tasks.llm_dedup import DEFAULT_MODEL
    assert client.calls[0]["model"] == DEFAULT_MODEL
    assert client.calls[0]["max_tokens"] == sr.LLM_MAX_TOKENS


@pytest.mark.parametrize("answer, error", [
    (TimeoutError("timed out"), "timed out"),
    (response("", stop="refusal"), "declined"),
    (response("not json"), "not JSON"),
    (response('{"rules": [', stop="max_tokens"), "max_tokens"),
    (response('{"suggestions": []}'), 'no "rules" list'),
    (response('[1, 2]'), 'no "rules" list'),
    (SimpleNamespace(stop_reason="end_turn", model="m", content=[]), "no text"),
])
def test_a_failed_request_is_recorded_and_the_rest_continue(answer, error):
    good = llm([{"type": "pattern", "column": "COMMENT", "pattern": "^.+$", "confidence": 0.6}])
    client = Client(answer, good)
    found, info = sr.suggest_with_llm(ENTRIES, {"rows_per_request": 2}, client)
    assert info["requests"] == 2
    assert len(info["failed_requests"]) == 1
    assert info["failed_requests"][0]["columns"] == ["NPS", "CHANNEL"]
    assert error in info["failed_requests"][0]["error"]
    assert [f["rule"]["column"] for f in found] == ["COMMENT"]


def test_llm_answer_in_code_fences_after_thinking():
    text = '```json\n{"rules": [{"type": "range", "column": "NPS", "min": 0, "max": 10}]}\n```'
    found, _ = sr.suggest_with_llm(ENTRIES, {}, Client(response(text, thinking=True)))
    assert found[0]["rule"]["max"] == 10
    assert found[0]["confidence"] == 0.5 and found[0]["evidence"] == ""


# ---------------------------------------------------------------------------
# Merge, labels, config comparison
# ---------------------------------------------------------------------------

def sug(rule: dict[str, Any], source: str = "dictionary_text", conf: float = 0.8,
        evidence: str = "e", task: str | None = None) -> dict[str, Any]:
    return {"task": task or sr.TASK_OF_TYPE[rule["type"]], "rule": dict(rule), "confidence": conf,
            "sources": [source], "evidence": evidence}


def test_identical_rules_from_both_sources_merge():
    a = sug({"type": "enum", "column": "C", "allowed": ["x", "y"]}, conf=0.75, evidence="(x, y)")
    b = sug({"type": "enum", "column": "c", "allowed": ["Y", "X"]}, "llm", 0.9, "x or y")
    merged = sr.merge([a, b])
    assert len(merged) == 1
    assert merged[0]["sources"] == ["dictionary_text", "llm"]
    assert merged[0]["confidence"] == 0.9
    assert merged[0]["evidence"] == "(x, y) | x or y"


def test_different_rules_for_one_column_are_both_kept():
    a = sug({"type": "range", "column": "lat", "min": -90, "max": 90})
    b = sug({"type": "range", "column": "lat", "min": 40.4, "max": 41}, "llm")
    assert len(sr.merge([a, b])) == 2


def test_merge_keeps_the_higher_confidence_only():
    a = sug({"type": "range", "column": "x", "min": 0}, conf=0.9)
    b = sug({"type": "range", "column": "x", "min": 0}, "llm", 0.6, "e")
    merged = sr.merge([a, b])
    assert merged[0]["confidence"] == 0.9 and merged[0]["evidence"] == "e"


def test_labels_are_unique_and_avoid_configured_ones():
    items = [sug({"type": "range", "column": "Wait Time", "min": 0}),
             sug({"type": "range", "column": "wait time", "min": 0, "max": 5}),
             sug({"type": "range", "column": "WAIT_TIME", "min": 0}),
             sug({"type": "enum", "column": "c", "allowed": ["a", "b"]}),
             sug({"type": "pattern", "column": "m", "pattern": "^x$"}),
             sug({"type": "range", "column": "r", "max": 3})]
    sr.finish(items, ["wait_time_non_negative"])
    labels = [i["rule"]["label"] for i in items]
    assert labels == ["wait_time_non_negative_2", "wait_time_range", "wait_time_non_negative_3",
                      "c_enum", "m_format", "r_range"]
    assert [i["rule"]["description"] for i in items[3:]] == [
        "c must be one of: a, b", "m must match ^x$", "r must be at most 3"]
    assert items[1]["rule"]["description"] == "wait time must be between 0 and 5"
    assert list(items[3]["rule"]) == ["label", "type", "column", "allowed", "description"]


def test_finish_keeps_a_label_and_description_given_by_the_llm():
    item = sug({"type": "range", "column": "x", "min": 0, "label": "mine", "description": "d"})
    sr.finish([item], [])
    assert (item["rule"]["label"], item["rule"]["description"]) == ("mine", "d")


CONFIG_RULES = {
    "impossible_values": {"rules": [
        {"label": "nps_range", "column": "NPS", "min": 0, "max": 10},
        {"label": "lat_box", "column": "LAT", "min": 40.4, "max": 41.0},
        {"label": "order", "type": "date_order", "earlier": "A", "later": "B"},
    ]},
    "invalid_entries": {"rules": [
        {"label": "channel_enum", "type": "enum", "column": "channel", "allowed": ["Email", "EMAIL", "chat"]},
        {"label": "month_fmt", "column": "MONTH", "pattern": r"^\d{4}-\d{2}$"},
    ]},
}


def test_suggestions_the_config_already_checks_are_set_aside():
    items = [sug({"type": "range", "column": "nps", "min": 0, "max": 10}),
             sug({"type": "range", "column": "LAT", "min": -90, "max": 90}),
             sug({"type": "enum", "column": "CHANNEL", "allowed": ["email", "chat"]}),
             sug({"type": "pattern", "column": "MONTH", "pattern": r"^\d{4}-\d{2}-\d{2}$"}),
             sug({"type": "enum", "column": "MONTH", "allowed": ["a", "b"]}),
             sug({"type": "range", "column": "CSAT", "min": 1, "max": 5})]
    new, covered = sr.split_configured(items, CONFIG_RULES)
    assert [n["rule"]["column"] for n in new] == ["MONTH", "CSAT"]   # an enum on MONTH is new
    assert [(c["configured_label"], c["same_as_dictionary"]) for c in covered] == [
        ("nps_range", True), ("lat_box", False), ("channel_enum", True), ("month_fmt", False)]


def test_same_check_tolerates_odd_config_values():
    assert sr._same_check({"min": "zero"}, {"type": "range", "min": 0}) is False
    assert sr._same_check({"allowed": None}, {"type": "enum", "allowed": ["a"]}) is False
    assert sr._same_check({"min": 0.0}, {"type": "range", "min": 0}) is True


# ---------------------------------------------------------------------------
# Dry run
# ---------------------------------------------------------------------------

def test_dry_run_uses_the_tasks_evaluators():
    df = pd.DataFrame({"NPS": [0, 5, 11, -1, None], "CHANNEL": ["email", "Chat", "fax", None, None],
                       "EMPTY": [None] * 5})
    items = [sug({"type": "range", "column": "nps", "min": 0, "max": 10}),
             sug({"type": "enum", "column": "CHANNEL", "allowed": ["email", "chat"], "case_insensitive": True}),
             sug({"type": "pattern", "column": "MISSING", "pattern": "^x$"}),
             sug({"type": "range", "column": "EMPTY", "min": 0})]
    sr.dry_run(items, df, warn_rate=0.4)
    assert items[0]["dry_run"] == {"status": "checked", "values_checked": 5, "would_flag": 2,
                                   "would_flag_rate": 0.4, "examples": ["11.0", "-1.0"],
                                   "warning": items[0]["dry_run"]["warning"]}
    assert "40%" in items[0]["dry_run"]["warning"]
    assert items[1]["dry_run"]["would_flag"] == 1 and items[1]["dry_run"]["values_checked"] == 3
    assert "warning" not in items[1]["dry_run"]          # 33% < 40%
    assert items[2]["dry_run"] == {"status": "column not in CSV"}
    assert items[3]["dry_run"] == {"status": "no values to check"}


def test_dry_run_survives_a_failing_evaluator():
    items = [sug({"type": "pattern", "column": "x", "pattern": "("})]   # skipped validation
    sr.dry_run(items, pd.DataFrame({"x": ["a"]}), 0.2)
    assert items[0]["dry_run"]["status"].startswith("error:")


# ---------------------------------------------------------------------------
# The command, end to end
# ---------------------------------------------------------------------------

DICTIONARY = """\
| Variable | Definition | Data Type |
| --- | --- | --- |
| NPS | Net Promoter Score (0–10) | Integer |
| CSAT | Satisfaction (1-5) | Integer |
| WAIT_SEC | Time in seconds spent waiting | Integer |
| CHANNEL | Channel used (email, chat, phone) | String |
| MONTH | Contact month (YYYY-MM) | String |
| TOPIC | Topic (e.g. billing, login) | String |
| IS_VIP | True if VIP | Boolean |
"""


@pytest.fixture
def project(tmp_path: Path) -> dict[str, Any]:
    (tmp_path / "dictionary.md").write_text(DICTIONARY, encoding="utf-8")
    pd.DataFrame({
        "NPS": [1, 2, 3, 12], "CSAT": [1, 2, 3, 4], "WAIT_SEC": [0, 5, -3, 9],
        "CHANNEL": ["email", "chat", "chat", "fax"], "MONTH": ["2024-01", "2024-02", "2024/03", "2024-04"],
        "TOPIC": ["billing"] * 4, "IS_VIP": [True, False, True, False],
    }).to_csv(tmp_path / "data.csv", index=False)
    config = {
        "data_dictionary": {"csv_path": "data.csv", "dictionary_path": "dictionary.md", "sample_rows": 100},
        "sampling": {"method": "random", "seed": 1},
        "impossible_values": {"rules": [{"label": "csat_range", "column": "CSAT", "min": 1, "max": 5}]},
        "invalid_entries": {"rules": []},
        "rule_suggestion": {"output_dir": "suggestions"},
    }
    (tmp_path / "agent_config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    return {"dir": tmp_path, "config": config}


def run_command(project: dict[str, Any], **kw: Any) -> tuple[Path, dict[str, Any]]:
    return sr.run_suggestions(project["config"], project["dir"], **kw)


def test_command_writes_a_reviewable_file(project):
    path, doc = run_command(project)
    assert path.parent == project["dir"] / "suggestions"
    assert path.name.startswith("suggested_rules_") and path.suffix == ".yaml"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Suggested validation rules")
    assert f"--accepted {path}" in text
    loaded = yaml.safe_load(text)
    assert loaded == json.loads(json.dumps(doc))
    labels = [s["rule"]["label"] for s in loaded["suggestions"]]
    assert labels == ["nps_range", "wait_sec_non_negative", "channel_enum", "month_format"]
    assert all(s["accept"] is False for s in loaded["suggestions"])
    assert loaded["summary"] == {
        "dictionary_rows": 7, "suggested": 4, "from_dictionary_text": 4, "from_vocabulary": 0, "from_llm": 0, "from_both": 0,
        "already_configured": 1, "configured_differs_from_dictionary": 0, "below_min_confidence": 0,
        "would_flag_warnings": 4}
    assert loaded["already_configured"][0]["configured_label"] == "csat_range"
    assert loaded["llm"] == {"used": False, "reason": "off (rule_suggestion.use_llm or --llm)"}
    nps = loaded["suggestions"][0]
    assert nps["definition"] == "Net Promoter Score (0–10)"
    assert nps["dry_run"]["would_flag"] == 1 and nps["dry_run"]["examples"] == ["12"]
    assert loaded["suggestions"][3]["dry_run"]["examples"] == ["2024/03"]
    assert loaded["dry_run_sample"].startswith("all 4 rows")


def test_command_never_changes_the_config(project):
    config_file = project["dir"] / "agent_config.yaml"
    before = config_file.read_bytes()
    run_command(project, use_llm=True, client=Client(llm([{"type": "range", "column": "CSAT", "min": 0}])))
    assert config_file.read_bytes() == before


def test_command_with_llm_merges_both_sources(project):
    client = Client(llm([
        {"type": "range", "column": "NPS", "min": 0, "max": 10, "confidence": 0.95},
        {"type": "enum", "column": "TOPIC", "allowed": ["billing", "login"], "confidence": 0.3},
    ]))
    _, doc = run_command(project, use_llm=True, client=client)
    nps = doc["suggestions"][0]
    assert nps["sources"] == ["dictionary_text", "llm"] and nps["confidence"] == 0.95
    assert doc["summary"]["from_both"] == 1 and doc["summary"]["from_llm"] == 1
    assert doc["summary"]["below_min_confidence"] == 1
    assert doc["below_min_confidence"][0]["rule"]["column"] == "TOPIC"
    assert doc["llm"]["used"] is True


def test_min_confidence_from_config(project):
    project["config"]["rule_suggestion"]["min_confidence"] = 0.7
    _, doc = run_command(project)
    assert [s["rule"]["column"] for s in doc["suggestions"]] == ["NPS", "CHANNEL", "MONTH"]
    assert doc["summary"]["below_min_confidence"] == 1


def test_llm_without_a_key_falls_back(project, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    project["config"]["rule_suggestion"]["use_llm"] = True
    _, doc = run_command(project)
    assert doc["llm"] == {"used": False, "reason": "needs ANTHROPIC_API_KEY and the anthropic package"}
    assert doc["summary"]["suggested"] == 4


def test_llm_flag_overrides_config(project):
    project["config"]["rule_suggestion"]["use_llm"] = True
    client = Client()
    _, doc = run_command(project, use_llm=False, client=client)
    assert client.calls == [] and doc["llm"]["used"] is False


def test_dry_run_can_be_turned_off_or_find_no_csv(project):
    _, doc = run_command(project, do_dry_run=False)
    assert doc["dry_run_sample"] == "off" and all("dry_run" not in s for s in doc["suggestions"])
    project["config"]["rule_suggestion"]["dry_run"] = False
    _, doc = run_command(project)
    assert doc["dry_run_sample"] == "off"
    project["config"]["rule_suggestion"]["dry_run"] = True
    project["config"]["data_dictionary"]["csv_path"] = "missing.csv"
    _, doc = run_command(project)
    assert doc["dry_run_sample"].startswith("not run: CSV not found")


def test_two_runs_in_one_second_do_not_overwrite(project):
    first, _ = run_command(project)
    second, _ = run_command(project)
    assert first != second and first.is_file() and second.is_file()


def accept_all(path: Path, edit: Any = None) -> None:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    for s in doc["suggestions"]:
        s["accept"] = True
    if edit:
        edit(doc)
    path.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), encoding="utf-8")


def test_accepted_rules_paste_into_a_config_and_work(project):
    path, _ = run_command(project)
    accept_all(path, lambda d: d["suggestions"][1].update(accept=False))
    snippet, count, problems = sr.accepted_snippet(path)
    assert (count, problems) == (3, [])
    pasted = yaml.safe_load(snippet)
    assert [r["label"] for r in pasted["impossible_values"]["rules"]] == ["nps_range"]
    assert [r["label"] for r in pasted["invalid_entries"]["rules"]] == ["channel_enum", "month_format"]

    # Paste the snippet into the config and run the real tasks on the data.
    config = {**project["config"]}
    config["impossible_values"] = {"rules": pasted["impossible_values"]["rules"],
                                   "reports_dir": "reports", "knowledge_base_path": "kb.json"}
    config["invalid_entries"] = {"rules": pasted["invalid_entries"]["rules"], "reports_dir": "reports",
                                 "knowledge_base_path": "kb.json",
                                 "check_placeholders": False, "check_whitespace": False}
    df = pd.read_csv(project["dir"] / "data.csv")
    ctx = RunContext(base_dir=project["dir"], config=config, sample_df=df)
    with contextlib.redirect_stdout(io.StringIO()):
        iv = ImpossibleValuesTask().run(ctx)
        ie = InvalidEntriesTask().run(ctx)
    assert [(f["label"], f["violation_count"]) for f in iv.raw_findings["impossible_values"]] == [("nps_range", 1)]
    found = {f["label"]: f["violation_count"] for f in ie.raw_findings["invalid_entries"] if "label" in f}
    assert found == {"channel_enum": 1, "month_format": 1}


def test_accepted_rules_are_validated_again(project):
    path, _ = run_command(project)

    def edit(doc: dict[str, Any]) -> None:
        doc["suggestions"][0]["rule"]["min"] = 50            # reviewer broke it: min > max
        doc["suggestions"][2]["rule"]["label"] = "month_format"  # duplicate label
        doc["suggestions"][3]["rule"].pop("label")            # label regenerated
    accept_all(path, edit)
    snippet, count, problems = sr.accepted_snippet(path)
    assert count == 2
    assert problems == ["suggestion 1: min 50 is greater than max 10",
                        "suggestion 4: label 'month_format' is used twice"]
    assert "channel_enum" not in snippet and "month_format" in snippet


def test_accepted_only_counts_a_literal_true(project):
    path, _ = run_command(project)
    accept_all(path, lambda d: [s.update(accept="yes") for s in d["suggestions"]])
    assert sr.accepted_snippet(path)[1] == 0


def test_cli(project, monkeypatch, capsys):
    monkeypatch.chdir(project["dir"])
    assert sr.main(["--config", "agent_config.yaml", "--no-llm"]) == 0
    out = capsys.readouterr().out
    assert "Read 7 dictionary rows; 4 rules suggested" in out
    assert "LLM: not used" in out and "would flag 1/4" in out
    path = next((project["dir"] / "suggestions").glob("*.yaml"))

    assert sr.main(["--accepted", str(path)]) == 0
    assert "No suggestions have accept: true." in capsys.readouterr().err

    accept_all(path)
    assert sr.main(["--accepted", str(path)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("# 4 accepted rule(s)")
    assert yaml.safe_load(out)["impossible_values"]["rules"][0]["label"] == "nps_range"

    accept_all(path, lambda d: d["suggestions"][0]["rule"].update(type="bogus"))
    assert sr.main(["--accepted", str(path)]) == 1
    assert "WARNING: suggestion 1" in capsys.readouterr().err


def test_cli_errors(project, monkeypatch, capsys):
    monkeypatch.chdir(project["dir"])
    assert sr.main(["--config", "nope.yaml"]) == 2
    assert sr.main(["--accepted", "nope.yaml"]) == 2
    (project["dir"] / "dictionary.md").unlink()
    assert sr.main(["--config", "agent_config.yaml"]) == 2
    assert "data dictionary not found" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Eval script and eval set
# ---------------------------------------------------------------------------

def test_eval_matching_rules():
    from ci.eval_rule_suggestion import matches
    assert matches({"type": "range", "min": 0, "max": 10.0}, ("range", 0, 10))
    assert not matches({"type": "range", "min": 0}, ("range", 0, 10))
    assert not matches({"type": "range", "min": 0, "max": 10}, ("range", 0, None))
    assert matches({"type": "enum", "allowed": ["A", "b"]}, ("enum", ["a", "B"]))
    assert not matches({"type": "enum", "allowed": ["a"]}, ("enum", ["a", "b"]))
    assert not matches({"type": "pattern", "pattern": "x"}, ("range", 0, 1))
    ok, bad = ["2024-09"], ["2024-9", "2024-09-01"]
    assert matches({"type": "pattern", "pattern": r"^\d{4}-\d{2}$"}, ("pattern", ok, bad))
    assert not matches({"type": "pattern", "pattern": r"^\d{4}-\d{1,2}"}, ("pattern", ok, bad))


def test_eval_set_is_well_formed():
    from ci.rule_suggestion_eval_set import CASES
    assert len({c["column"] for c in CASES}) == len(CASES)
    for case in CASES:
        for expected in case["expected"]:
            assert expected[0] in sr.TASK_OF_TYPE
    assert sum(not c["expected"] for c in CASES) >= 10       # rows that need no rule


def test_deterministic_extraction_score_on_the_eval_set():
    """A floor, not a target: the eval set was written alongside the extractor,
    so these scores are optimistic. Falling below them means a regression."""
    from ci.eval_rule_suggestion import evaluate
    result = evaluate({}, None)["dictionary_text"]
    assert result["all"]["precision"] == 1.0
    assert result["easy"]["recall"] == 1.0
    assert result["all"]["no_rule_rows_given_a_rule"] == 0


def test_eval_script_runs_offline(tmp_path, capsys):
    from ci import eval_rule_suggestion as ev
    assert ev.main(["--fake", "--out-dir", str(tmp_path), "--config", "missing.yaml"]) == 0
    out = capsys.readouterr().out
    assert "answered by fake-no-rules" in out and "Merged" in out
    saved = json.loads(next(tmp_path.glob("rule_eval_seen_fake_*.json")).read_text())
    assert saved["merged"]["all"] == saved["with_vocabulary"]["all"]     # the fake LLM adds nothing
    assert ev.main(["--deterministic", "--out-dir", str(tmp_path)]) == 0
    assert "LLM:" not in capsys.readouterr().out


def test_eval_script_without_a_key(monkeypatch, tmp_path, capsys):
    from ci import eval_rule_suggestion as ev
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert ev.main(["--out-dir", str(tmp_path)]) == 2
    assert "needs ANTHROPIC_API_KEY" in capsys.readouterr().err
