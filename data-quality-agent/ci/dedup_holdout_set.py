"""Held-out label pairs for the free semantic deduplication (backlog F2).

Written before the matcher, and never used to tune it: the score on these
pairs is the one to report. The 42 pairs in ci/llm_dedup_eval_set.py were seen
while building the matcher, so its score there is optimistic.

Same format as ci/llm_dedup_eval_set.py: each case is a pair of values from a
categorical column with a human label, `same` (merge) or `different` (keep
apart), and `hard` for pairs a careful person can still get wrong.

Do not edit these pairs to improve a score. Add new held-out pairs instead,
before changing the matcher, and note it in the backlog.
"""
from __future__ import annotations

# (column, definition, a, b, count_a, count_b, label, hard)
_CASES: list[tuple[str, str, str, str, int, int, str, bool]] = [
    # ── same ────────────────────────────────────────────────────────────────
    ("organisation", "Partner organisation", "World Health Organization", "WHO", 140, 60, "same", True),
    ("department", "Owning department", "Information Technology", "IT", 520, 300, "same", True),
    ("state", "US state of the customer", "California", "CA", 2100, 800, "same", True),
    ("country", "Country of the supplier", "Germany", "Deutschland", 900, 40, "same", True),
    ("team", "Support team", "Customer Service", "Cust. Service", 3000, 25, "same", False),
    ("city", "City of the store", "Saint Louis", "St. Louis", 410, 380, "same", False),
    ("street", "Street of the branch", "Fifth Avenue", "Fifth Ave", 75, 50, "same", False),
    ("agency", "City agency", "Department of Finance", "Dept. of Finance", 1200, 90, "same", False),
    ("job_title", "Employee's job title", "Junior Analyst", "Jr. Analyst", 260, 31, "same", False),
    ("city", "City of the office", "The Hague", "Hague", 150, 12, "same", False),
    ("channel", "Sales channel", "E-commerce", "Ecommerce", 1800, 70, "same", False),
    ("attribute", "Product attribute name", "Colour", "Color", 600, 550, "same", False),
    ("account_type", "Type of account", "Organisation", "Organization", 330, 290, "same", False),
    ("team", "Sales team", "International Sales", "Intl. Sales", 220, 18, "same", False),
    ("hospital", "Admitting hospital", "Mount Sinai", "Mt. Sinai", 870, 140, "same", False),
    ("sex", "Patient's recorded sex", "Male", "M", 4800, 1100, "same", True),
    ("title", "Name prefix", "Doctor", "Dr.", 90, 430, "same", True),
    ("company_type", "Legal form of the company", "Limited", "Ltd", 300, 280, "same", True),
    ("category", "Product category", "Accessories", "Accessory", 2000, 35, "same", False),
    ("status", "Order status", "Shipped", "Shiped", 9000, 14, "same", False),
    # ── different ───────────────────────────────────────────────────────────
    ("country", "Country of the supplier", "Slovakia", "Slovenia", 300, 280, "different", True),
    ("country", "Country of the supplier", "Iran", "Iraq", 120, 110, "different", True),
    ("sex", "Patient's recorded sex", "Male", "Female", 4800, 5100, "different", True),
    ("phase", "Sales phase", "Pre-sale", "Post-sale", 700, 650, "different", True),
    ("direction", "Call direction", "Inbound", "Outbound", 8000, 3000, "different", True),
    ("invoice_status", "Invoice status", "Unpaid", "Paid", 1500, 6000, "different", True),
    ("level", "Degree level", "Undergraduate", "Graduate", 2500, 900, "different", True),
    ("job_title", "Employee's job title", "Senior Analyst", "Junior Analyst", 180, 260, "different", True),
    ("state", "US state of the customer", "North Carolina", "South Carolina", 700, 500, "different", True),
    ("frequency", "Billing frequency", "Weekly", "Biweekly", 400, 380, "different", True),
    ("flow", "Trade flow", "Import", "Export", 1000, 1200, "different", False),
    ("document", "Document type", "Prescription", "Description", 300, 290, "different", True),
    ("state", "US state of the customer", "NY", "NJ", 3000, 1500, "different", False),
    ("department", "Owning department", "Customer Success", "Customer Support", 400, 900, "different", True),
    ("job_title", "Employee's job title", "Sr. Manager", "Manager", 60, 400, "different", True),
    ("account_type", "Type of account", "Debit", "Credit", 5000, 4000, "different", False),
    ("course", "Course name", "Statistics", "Statics", 400, 300, "different", True),
    ("region", "Sales region", "East", "West", 1200, 1100, "different", False),
]


def _case(column: str, definition: str, a: str, b: str, count_a: int, count_b: int,
          label: str, hard: bool) -> dict:
    return {"column": column, "definition": definition, "a": a, "b": b, "count_a": count_a,
            "count_b": count_b, "label": label, "hard": hard}


CASES: list[dict] = [_case(*c) for c in _CASES]
