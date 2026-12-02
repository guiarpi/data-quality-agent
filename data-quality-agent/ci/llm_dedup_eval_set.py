"""Labelled label pairs for evaluating the LLM deduplication (backlog P1.4).

Each case is one pair of values from a categorical column, with the column's
dictionary definition, how often each value appears, and a human label:
  same       the values mean the same thing and should be merged
  different  the values are distinct and must not be merged

`hard` marks cases a careful person can still get wrong: abbreviations with
low string similarity (UK / United Kingdom), near-identical strings that are
different things (Niger / Nigeria, Hydroxyzine / Hydralazine), and a value
that is a sub-type of the other (Closed / Closed - Duplicate).

Used by ci/eval_llm_dedup.py. Edit with care: changing a label changes every
score measured against it, so note the change in the eval output's history.
"""
from __future__ import annotations

# (column, definition, a, b, count_a, count_b, label, hard)
_CASES: list[tuple[str, str, str, str, int, int, str, bool]] = [
    # ── same ────────────────────────────────────────────────────────────────
    ("payment_method", "How the customer paid", "Credit Card", "Creditcard", 4120, 37, "same", False),
    ("payment_method", "How the customer paid", "PayPal", "Pay Pal", 1890, 12, "same", False),
    ("country", "Customer's country of residence", "United States", "United States of America", 8800, 410, "same", False),
    ("country", "Customer's country of residence", "United Kingdom", "UK", 2300, 260, "same", True),
    ("city", "City of the delivery address", "São Paulo", "Sao Paulo", 950, 310, "same", False),
    ("city", "City of the delivery address", "New York City", "New York", 3100, 1400, "same", True),
    ("status", "Current status of the support ticket", "Cancelled", "Canceled", 640, 85, "same", False),
    ("status", "Current status of the support ticket", "In Progress", "In-Progress", 2200, 140, "same", False),
    ("department", "Employee's department", "Human Resources", "HR", 310, 95, "same", True),
    ("product_category", "Top-level product category", "Electronics", "Electronic", 5100, 44, "same", False),
    ("complaint_type", "Type of 311 service request", "Noise - Residential", "Noise Residential", 15200, 9, "same", False),
    ("agency", "City agency that handled the request", "NYPD", "New York Police Department", 22000, 130, "same", True),
    ("borough", "New York City borough of the incident", "Staten Island", "Staten Is.", 3900, 22, "same", False),
    ("borough", "New York City borough of the incident", "Bronx", "The Bronx", 9100, 160, "same", False),
    ("gender", "Customer's self-reported gender", "Female", "F", 4400, 900, "same", True),
    ("channel", "Channel the customer used to contact support", "Email", "E-mail", 3300, 410, "same", False),
    ("job_title", "Employee's job title", "Senior Engineer", "Sr. Engineer", 120, 34, "same", False),
    ("shipping_speed", "Shipping option chosen at checkout", "Next Day", "Next-day", 1700, 60, "same", False),
    ("color", "Product colour", "Gray", "Grey", 800, 650, "same", False),
    ("language", "Customer's preferred language", "Portuguese", "Portugese", 720, 15, "same", False),
    ("currency", "ISO currency of the order", "EUR", "Euro", 6100, 70, "same", True),
    # ── different ───────────────────────────────────────────────────────────
    ("status", "Current status of the support ticket", "Open", "Reopened", 4100, 380, "different", False),
    ("status", "Current status of the support ticket", "Closed", "Closed - Duplicate", 9800, 210, "different", True),
    ("status", "Current status of the support ticket", "Pending Approval", "Pending Payment", 300, 280, "different", False),
    ("country", "Customer's country of residence", "Austria", "Australia", 450, 1200, "different", True),
    ("country", "Customer's country of residence", "Nigeria", "Niger", 900, 40, "different", True),
    ("country", "Customer's country of residence", "Guinea", "Guinea-Bissau", 70, 20, "different", True),
    ("product_category", "Top-level product category", "Women's Shoes", "Men's Shoes", 2100, 1900, "different", False),
    ("size", "Garment size", "Small", "X-Small", 3000, 700, "different", False),
    ("complaint_type", "Type of 311 service request", "Noise - Residential", "Noise - Street/Sidewalk", 15200, 6100, "different", False),
    ("department", "Employee's department", "Sales", "Sales Operations", 400, 60, "different", True),
    ("plan_tier", "Subscription plan", "Pro", "Pro Plus", 5200, 900, "different", True),
    ("account_type", "Type of customer account", "Business", "Business Premium", 1300, 240, "different", False),
    ("currency", "ISO currency of the order", "USD", "AUD", 9000, 300, "different", False),
    ("payment_method", "How the customer paid", "Credit Card", "Debit Card", 4120, 3900, "different", False),
    ("medication", "Medication prescribed at discharge", "Hydroxyzine", "Hydralazine", 85, 70, "different", True),
    ("role", "User's permission role", "Administrator", "Administration", 40, 12, "different", True),
    ("state", "US state of the billing address", "Virginia", "West Virginia", 2600, 410, "different", False),
    ("region", "Sales region", "North America", "South America", 7000, 1800, "different", False),
    ("quarter", "Fiscal quarter of the order", "Q1", "Q2", 2500, 2400, "different", False),
    ("channel", "Channel the customer used to contact support", "Phone", "iPhone App", 3100, 800, "different", True),
    ("borough", "New York City borough of the incident", "Manhattan", "Manhattan Beach", 12000, 5, "different", True),
]

CASES: list[dict] = [
    {"column": c, "definition": d, "a": a, "b": b, "count_a": ca, "count_b": cb, "label": label, "hard": hard}
    for c, d, a, b, ca, cb, label, hard in _CASES
]
