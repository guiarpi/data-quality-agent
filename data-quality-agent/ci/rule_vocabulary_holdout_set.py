"""Held-out dictionary rows for the domain vocabulary (backlog F3).

Written before the vocabulary and never used to tune it: this is the set whose
score is reported. Same format as ci/rule_suggestion_eval_set.py (P3.1's set,
which was seen while building the vocabulary and so scores optimistically).

`hard` marks rules a reader knows from the domain rather than from the text
(an hour of the day is 0-23, an ISO currency code is three capital letters).
About a third of the rows are traps: columns whose name or definition shares a
word with a vocabulary term but whose values are not bounded that way (hours
worked, months since signup, a percentage that can exceed 100, a change in
NPS). A vocabulary that fires on these is wrong, and the score shows it.
"""
from __future__ import annotations

from typing import Any

_CCY_OK, _CCY_BAD = ["USD", "EUR", "BRL"], ["usd", "US", "EURO", "$", "U5D"]
_ISO2_OK, _ISO2_BAD = ["US", "BR", "DE"], ["USA", "br", "B1", "U"]
_UUID_OK = ["123e4567-e89b-12d3-a456-426614174000", "00000000-0000-0000-0000-000000000000"]
_UUID_BAD = ["not-a-uuid", "123e4567-e89b-12d3-a456", "123e4567-e89b-12d3-a456-42661417400g"]
_WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

# (column, definition, data type, expected rules, hard)
_CASES: list[tuple[str, str, str, list[tuple], bool]] = [
    # ── bounded by what the value is ──────────────────────────────────────
    ("hour_of_day", "Hour of the day the call started, local time", "Integer", [("range", 0, 23)], True),
    ("pickup_hour", "Hour the ride was requested, 24-hour clock", "Integer", [("range", 0, 23)], True),
    ("minute_of_hour", "Minute past the hour when the reading was taken", "Integer", [("range", 0, 59)], True),
    ("day_of_month", "Day of the month the invoice is due", "Integer", [("range", 1, 31)], True),
    ("fiscal_quarter", "Fiscal quarter of the booking, as a number", "Integer", [("range", 1, 4)], True),
    ("birth_month", "Month of birth of the policyholder", "Integer", [("range", 1, 12)], True),
    ("delivery_weekday", "Weekday the parcel was delivered", "String", [("enum", _WEEKDAYS)], True),
    ("survey_nps", "Likelihood to recommend us to a friend (NPS question)", "Integer", [("range", 0, 10)], True),
    ("humidity_pct", "Relative humidity at the weather station, in percent", "Number", [("range", 0, 100)], True),
    ("lesson_completion_pct", "Percentage of lessons the student completed", "Number", [("range", 0, 100)], True),
    ("churn_probability", "Predicted probability that the customer churns next month", "Number", [("range", 0, 1)], True),
    ("satisfaction", "Overall satisfaction on a five-point scale", "Integer", [("range", 1, 5)], True),
    ("effort_score", "Customer effort, rated on a 7-point scale", "Integer", [("range", 1, 7)], True),
    ("nps_category", "NPS group of the respondent", "String", [("enum", ["promoter", "passive", "detractor"])], True),
    ("currency", "ISO 4217 currency code of the transaction", "String", [("pattern", _CCY_OK, _CCY_BAD)], True),
    ("ship_country", "ISO 3166-1 alpha-2 code of the shipping country", "String", [("pattern", _ISO2_OK, _ISO2_BAD)], True),
    ("session_uuid", "UUID of the browser session", "String", [("pattern", _UUID_OK, _UUID_BAD)], True),
    # ── stated in the text (must keep working) ────────────────────────────
    ("pain_score", "Patient-reported pain, from 0 to 10", "Integer", [("range", 0, 10)], False),
    ("battery_level", "Battery charge in percent, between 0 and 100", "Number", [("range", 0, 100)], False),
    ("risk_band", "Risk band of the applicant: low, medium or high", "String", [("enum", ["low", "medium", "high"])], False),
    ("call_duration_sec", "Duration of the call in seconds", "Integer", [("range", 0, None)], False),
    # ── traps: a shared word, but no such bound ───────────────────────────
    ("hours_worked", "Hours worked by the employee in the pay period", "Number", [("range", 0, None)], False),
    ("months_since_signup", "Number of months since the customer signed up", "Integer", [("range", 0, None)], False),
    ("percent_of_target", "Sales as a percentage of the monthly target; above 100 when the target is beaten",
     "Number", [("range", 0, None)], True),
    ("revenue_growth_pct", "Year-over-year revenue growth as a percentage; negative for a decline", "Number", [], False),
    ("nps_change", "Change in NPS since the previous quarter", "Integer", [], False),
    ("timezone_offset_hours", "Offset of local time from UTC, in hours", "Number", [], False),
    ("day_of_week_num", "Day of the week as a number", "Integer", [], False),
    ("quarter_label", "Fiscal quarter label, such as 2024-Q3", "String", [], False),
    ("hour_bucket", "Two-hour window of the day the order was placed (e.g. 08-10)", "String", [], False),
    ("is_weekday", "True if the order was placed on a weekday", "Boolean", [], False),
    ("country_name", "Full name of the shipping country", "String", [], False),
    ("model_score", "Score the ranking model gave the listing", "Number", [], False),
]


def _case(column: str, definition: str, data_type: str, expected: list[tuple], hard: bool) -> dict[str, Any]:
    return {"column": column, "definition": definition, "data_type": data_type,
            "expected": expected, "hard": hard}


CASES: list[dict[str, Any]] = [_case(*c) for c in _CASES]
