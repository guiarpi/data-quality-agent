"""Labelled dictionary rows for evaluating rule suggestion (backlog P3.1).

Each case is one data dictionary row (column, definition, data type) with the
rules a careful person would write from it. `expected` is empty when no rule
should be suggested: example lists ("e.g. ..."), free text, IDs, signed
quantities, and Booleans whose definition mentions a number.

Expected rule shapes:
  ("range", min, max)          either bound may be None
  ("enum", [values])           compared as a case-folded set
  ("pattern", valid, invalid)  a suggested regex matches if it accepts every
                               string in `valid` and rejects every one in
                               `invalid` (re.match, as invalid_entries uses)

`hard` marks rules that need domain knowledge rather than reading: the range
is not written in the definition (an NPS is 0-10, a month is 1-12), or the
list is phrased loosely. The definition-text extractor is not expected to
get these; the domain vocabulary (F3) and an LLM may. The vocabulary was
written after reading these rows, so its score here is optimistic; F3's
held-out rows are in ci/rule_vocabulary_holdout_set.py.

Used by ci/eval_rule_suggestion.py. Changing a label changes every score
measured against it.
"""
from __future__ import annotations

from typing import Any

_YM_OK, _YM_BAD = ["2024-09", "1999-12"], ["2024/09", "24-09", "2024-9", "2024-09-01", "Sep 2024"]
_DATE_OK, _DATE_BAD = ["2024-09-30", "1980-01-01"], ["30/09/2024", "2024-9-30", "2024-09", "20240930"]
_HM_OK, _HM_BAD = ["09:30", "23:59"], ["9:30", "0930", "09:30:00", "9h30"]
_ZIP_OK, _ZIP_BAD = ["10001", "10001-1234"], ["1000", "ABCDE", "100011", "10001-12"]
_MAIL_OK, _MAIL_BAD = ["ana@example.com", "j.doe@mail.co.uk"], ["ana.example.com", "ana@", "ana @example.com"]

# (column, definition, data type, expected rules, hard)
_CASES: list[tuple[str, str, str, list[tuple], bool]] = [
    # ── explicit ranges ────────────────────────────────────────────────────
    ("NPS_SCORE", "Net Promoter Score submitted by the customer (0–10)", "Integer/Number", [("range", 0, 10)], False),
    ("CSAT_SCORE", "Customer Satisfaction score submitted by the customer (1–5)", "Integer/Number", [("range", 1, 5)], False),
    ("rating", "Star rating left with the review, between 1 and 5", "Integer", [("range", 1, 5)], False),
    ("discount_pct", "Discount applied to the order, from 0 to 100 percent", "Number", [("range", 0, 100)], False),
    ("body_temp_c", "Body temperature in degrees Celsius (30.0-45.0)", "Number", [("range", 30, 45)], False),
    ("store_longitude", "Longitude of the store (-180 to 180)", "Number", [("range", -180, 180)], False),
    ("seats", "Seats booked; at least 1 and at most 9 per booking", "Integer", [("range", 1, 9)], False),
    ("priority", "Ticket priority, 1 (highest) to 4 (lowest)", "Integer", [("range", 1, 4)], True),
    # ── non-negative counts and durations ──────────────────────────────────
    ("QUEUE_WAIT_TIME_SEC", "Time in seconds the contact spent waiting in the queue", "Integer/Number", [("range", 0, None)], False),
    ("BOT_MESSAGE_COUNT", "Number of messages sent by the AI bot during the contact", "Integer/Number", [("range", 0, None)], False),
    ("AGENT_TENURE_MONTHS", "Number of months the agent has been in the role", "Integer/Number", [("range", 0, None)], False),
    ("SLA_TARGET_SEC", "SLA target in seconds for this account's plan tier", "Integer/Number", [("range", 0, None)], False),
    ("HOURS_BETWEEN_CONTACTS", "Hours between this contact and the next contact from the same account", "Integer/Number", [("range", 0, None)], False),
    ("patient_age", "Age of the patient in years at admission", "Integer", [("range", 0, None)], False),
    ("trip_distance", "Distance of the trip in miles, as recorded by the taximeter", "Number", [("range", 0, None)], True),
    # ── ranges from well-known definitions ─────────────────────────────────
    ("latitude", "Geo based latitude of the incident location", "Number", [("range", -90, 90)], False),
    ("longitude", "Geo based longitude of the incident location", "Number", [("range", -180, 180)], False),
    ("order_month", "Calendar month of the order, as a number", "Integer", [("range", 1, 12)], True),
    ("nps", "Customer's Net Promoter Score response", "Integer", [("range", 0, 10)], True),
    ("conversion_pct", "Share of sessions that converted, as a percentage", "Number", [("range", 0, 100)], True),
    # ── closed value lists ─────────────────────────────────────────────────
    ("CHANNEL", "Channel through which the customer initiated contact (email, chat, phone, portal)", "String/Text",
     [("enum", ["email", "chat", "phone", "portal"])], False),
    ("CUSTOMER_JOURNEY_STAGE", "Stage of the customer lifecycle at time of contact (onboarding, active, renewal, churned)",
     "String/Text", [("enum", ["onboarding", "active", "renewal", "churned"])], False),
    ("AGENT_TEAM", "Team the agent belongs to (tier-1, tier-2, solutions-engineering)", "String/Text",
     [("enum", ["tier-1", "tier-2", "solutions-engineering"])], False),
    ("open_data_channel_type", "Indicates how the SR was submitted to 311: Phone, Online, Mobile, Other or Unknown", "String",
     [("enum", ["Phone", "Online", "Mobile", "Other", "Unknown"])], False),
    ("payment_status", "Payment status, one of pending, paid or refunded", "String", [("enum", ["pending", "paid", "refunded"])], False),
    ("blood_type", "ABO blood group of the donor (A, B, AB or O)", "String", [("enum", ["A", "B", "AB", "O"])], False),
    ("shirt_size", "Size code: S, M, L or XL", "Text", [("enum", ["S", "M", "L", "XL"])], False),
    ("weekday", "Day of the week the order was placed, Monday through Sunday", "String",
     [("enum", ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"])], True),
    # ── formats ────────────────────────────────────────────────────────────
    ("CONTACT_MONTH", "Calendar month the contact occurred (YYYY-MM)", "String/Text", [("pattern", _YM_OK, _YM_BAD)], False),
    ("birth_date_text", "Date of birth as entered, format YYYY-MM-DD", "String", [("pattern", _DATE_OK, _DATE_BAD)], False),
    ("shift_start", "Shift start time (HH:MM, 24-hour clock)", "String", [("pattern", _HM_OK, _HM_BAD)], False),
    ("incident_zip", "Incident location zip code, provided by geo validation", "String", [("pattern", _ZIP_OK, _ZIP_BAD)], False),
    ("contact_email", "Customer's email address", "String", [("pattern", _MAIL_OK, _MAIL_BAD)], False),
    # ── no rule ────────────────────────────────────────────────────────────
    ("DEFLECTION_TOPIC", "Topic of the deflection attempt (e.g. password-reset, billing-faq)", "String/Text", [], False),
    ("FEATURE_AREA", "Product feature area related to the contact reason (e.g. billing, integrations, reporting)", "String/Text", [], False),
    ("TICKET_ID", "Support ticket ID linked to this contact, if applicable", "String/Text", [], False),
    ("CUSTOMER_COMMENT", "Free-text comment submitted by the customer in the post-contact survey", "String/Text", [], False),
    ("AGENT_ID", "Unique identifier of the agent who handled the contact", "Integer/Number", [], False),
    ("x_coordinate_state_plane", "Geo validated X coordinate of the incident location", "Number", [], False),
    ("REGION", "Geographic region of the account", "String/Text", [], False),
    ("IS_SHORT_ABANDON", "True if the customer abandoned within 10 seconds of entering the queue", "Boolean", [], False),
    ("HAS_REPEAT_CONTACT", "True if the customer contacted support again within 7 days", "Boolean", [], False),
    ("REPEAT_CONTACT_AT", "Timestamp of the follow-up contact, if applicable", "Timestamp", [], False),
    ("account_balance", "Account balance in USD; negative when overdrawn", "Number", [], False),
    ("temp_change", "Change in temperature since the previous reading, in degrees", "Number", [], False),
    ("cuisine", "Type of cuisine served (Italian, Chinese, Mexican, etc.)", "String", [], False),
]


def _case(column: str, definition: str, data_type: str, expected: list[tuple], hard: bool) -> dict[str, Any]:
    return {"column": column, "definition": definition, "data_type": data_type,
            "expected": expected, "hard": hard}


CASES: list[dict[str, Any]] = [_case(*c) for c in _CASES]
