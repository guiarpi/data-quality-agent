"""Generate a synthetic CSV for CI runs.

The CSV covers all columns declared in the SaaS support contact data
dictionary.  Values are synthetic but realistic — they exercise every task
(type profiling, null detection, outliers, categorical cleaning, etc.)
without requiring any real customer data in the repository.

Alongside the CSV it writes ``ci/outputs/planted.json``: a ground-truth
manifest listing every defect the data is known to contain, so
``ci/check_recall.py`` can fail CI when a detector stops finding one.

Planted defects are written at fixed row positions *after* the random draws,
so they never shift the seeded random stream.  Any change here alters the
agent's findings — update QUICKSTART.md ("What the agent should find") in the
same commit.

Run from the data-quality-agent/ directory:
    python ci/generate_ci_data.py
"""
from __future__ import annotations

import json
import random
from pathlib import Path

import pandas as pd

SEED = 42
N_ROWS = 2_000
OUT_PATH = Path("ci/outputs/contacts_ci.csv")
MANIFEST_PATH = Path("ci/outputs/planted.json")
AGENTS_PATH = Path("ci/outputs/agents_ci.csv")

rng = random.Random(SEED)

# ── Helpers ──────────────────────────────────────────────────────────────────


def _choice(opts: list, n: int = N_ROWS, null_rate: float = 0.0) -> list:
    result = [rng.choice(opts) for _ in range(n)]
    if null_rate:
        for i in range(n):
            if rng.random() < null_rate:
                result[i] = None
    return result


def _int_col(lo: int, hi: int, n: int = N_ROWS, null_rate: float = 0.0) -> list:
    result = [rng.randint(lo, hi) for _ in range(n)]
    if null_rate:
        for i in range(n):
            if rng.random() < null_rate:
                result[i] = None
    return result


def _timestamp(n: int = N_ROWS, null_rate: float = 0.0) -> list:
    result = [
        f"2024-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d} "
        f"{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}:{rng.randint(0, 59):02d}"
        for _ in range(n)
    ]
    if null_rate:
        for i in range(n):
            if rng.random() < null_rate:
                result[i] = None
    return result


# ── Build DataFrame ───────────────────────────────────────────────────────────

df = pd.DataFrame(
    {
        "CONTACT_ID": [f"CNT-{i:06d}" for i in range(1, N_ROWS + 1)],
        "CONTACT_DATE": _timestamp(),
        "CONTACT_MONTH": [
            f"2024-{rng.randint(1, 12):02d}" for _ in range(N_ROWS)
        ],
        "CHANNEL": _choice(
            # Introduce case variants to exercise categorical_cleaning
            ["email", "Email", "EMAIL", "chat", "Chat", "phone", "portal"],
        ),
        "QUEUE_ENTER_AT": _timestamp(),
        "QUEUE_EXIT_AT": _timestamp(),
        "WAIT_TIME_SEC": _int_col(0, 600),
        "AGENT_ID": [f"AGT-{rng.randint(1, 50):03d}" for _ in range(N_ROWS)],
        "AGENT_TEAM": _choice(["Tier 1", "Tier 2", "tier 2", "Escalation", "Billing"]),
        "PREVIOUS_AGENT_ID": _choice(
            [f"AGT-{i:03d}" for i in range(1, 51)], null_rate=0.6
        ),
        "IS_TRANSFER": _choice([True, False]),
        "TRANSFER_COUNT": _int_col(0, 3, null_rate=0.05),
        "IS_ABANDONED": _choice([True, False]),
        "RESOLVED_AT": _timestamp(null_rate=0.15),
        "TOTAL_HANDLING_TIME_SEC": _int_col(30, 3600, null_rate=0.05),
        "HOLD_TIME_SEC": _int_col(0, 600),
        "WRAP_UP_TIME_SEC": _int_col(0, 300),
        "DISPOSITION": _choice(
            [
                "Resolved",
                "Escalated",
                "Unresolved",
                "Amend Booking",
                "Amend a Booking",   # fuzzy near-duplicate for testing
                "Cancel",
                "cancel",            # case variant
                "Refund",
            ]
        ),
        "NPS_SCORE": _int_col(0, 10, null_rate=0.30),
        "CSAT_SCORE": _int_col(1, 5, null_rate=0.25),
        "IS_REPEAT_CONTACT": _choice([True, False]),
        "REPEAT_CONTACT_REASON": _choice(
            ["Unresolved issue", "Follow-up", "Misrouted", None], null_rate=0.50
        ),
        "PLAN_TIER": _choice(["Free", "Starter", "Growth", "Enterprise"]),
        "CUSTOMER_TENURE_DAYS": _int_col(0, 1800),
        "CUSTOMER_JOURNEY_STAGE": _choice(
            ["Onboarding", "Adoption", "Expansion", "Retention", "At Risk"]
        ),
        "IS_CHURNED": _choice([True, False]),
        "AI_DEFLECTED": _choice([True, False]),
        "AI_ASSISTED": _choice([True, False]),
        "AI_CONFIDENCE_SCORE": [
            round(rng.uniform(0, 1), 3) for _ in range(N_ROWS)
        ],
        # High-null column to exercise missing_values task
        "AI_CONVERSATION_SUMMARY": _choice(["Summary A", "Summary B"], null_rate=0.85),
        "LANGUAGE": _choice(["en", "es", "fr", "de", "pt"]),
        "IS_TRANSLATED": _choice([True, False]),
        "PAGE_SOURCE": [f"https://app.example.com/page/{rng.randint(1,100)}" for _ in range(N_ROWS)],
        "SESSION_ID": [f"SES-{rng.randint(100000, 999999)}" for _ in range(N_ROWS)],
        "CUSTOMER_INITIAL_QUERY": _choice(
            ["How do I cancel?", "Billing question", "Technical issue", None], null_rate=0.10
        ),
        "CUSTOMER_COMMENT": _choice(
            ["Great service!", "Poor experience", "Average", None], null_rate=0.40
        ),
    }
)

# ── Plant targeted defects ───────────────────────────────────────────────────
# Each planted defect is written to fixed rows so the manifest can name them
# exactly. Rows 100–199 are reserved for planting; ranges never overlap.

planted: list[dict] = []


def _plant(
    *,
    task: str,
    column: str,
    defect: str,
    rows: list[int] | None = None,
    value=None,
    expected: dict | None = None,
    note: str = "",
) -> None:
    """Optionally overwrite `rows` of `column` with `value`, then record it."""
    if rows is not None:
        df.loc[rows, column] = value
    entry = {
        "id": f"{task}:{defect}:{column}"
        + (f":{expected['rule']}" if expected and "rule" in expected else ""),
        "task": task,
        "column": column,
        "defect": defect,
        "expected": expected or {},
        "note": note,
    }
    if rows is not None:
        entry["planted_rows"] = rows
        entry["planted_value"] = value
    planted.append(entry)


# Values must be object dtype before string values can be planted into them.
for _col in ("CONTACT_DATE", "CHANNEL", "CONTACT_MONTH",
             "CUSTOMER_COMMENT", "CUSTOMER_INITIAL_QUERY"):
    df[_col] = df[_col].astype(object)

# impossible_values — one violation per range rule except handling time,
# which stays clean so a rule that flags everything would be visible.
# Values are chosen to break the rule without also becoming statistical
# outliers, so each task's findings stay attributable to one plant.
_plant(task="impossible_values", column="NPS_SCORE", defect="rule_violation",
       rows=[100, 101], value=11,
       expected={"rule": "nps_range", "min_count": 2},
       note="NPS above the 0–10 range")
_plant(task="impossible_values", column="CSAT_SCORE", defect="rule_violation",
       rows=[102, 103], value=0,
       expected={"rule": "csat_range", "min_count": 2},
       note="CSAT below the 1–5 range")
_plant(task="impossible_values", column="WAIT_TIME_SEC", defect="rule_violation",
       rows=[104], value=-30,
       expected={"rule": "wait_time_non_negative", "min_count": 1},
       note="Negative wait time")

# outliers — an extreme numeric value and an implausible year.
_plant(task="outliers", column="WAIT_TIME_SEC", defect="numeric_outlier",
       rows=[110, 111], value=99_999,
       expected={"min_count": 2},
       note="Wait time of ~28 hours against a 0–600 s distribution")
_plant(task="outliers", column="CONTACT_DATE", defect="temporal_outlier",
       rows=[112], value="1999-06-15 10:00:00",
       expected={"min_count": 1},
       note="Year 1999 is outside the configured 2020–2035 range")

# invalid_entries — one of each check type.
_plant(task="invalid_entries", column="CHANNEL", defect="enum_violation",
       rows=[120, 121, 122], value="sms",
       expected={"rule": "channel_enum", "min_count": 3},
       note="'sms' is not an allowed channel")
_plant(task="invalid_entries", column="CONTACT_MONTH", defect="pattern_violation",
       rows=[123], value="2024/03",
       expected={"rule": "contact_month_format", "min_count": 1},
       note="Slash-separated month fails the YYYY-MM pattern")
_plant(task="invalid_entries", column="CUSTOMER_COMMENT", defect="placeholder",
       rows=[124, 125], value="TBD",
       expected={"min_count": 2},
       note="Placeholder string standing in for a null")
# Not "N/A": pandas' read_csv converts N/A, NA, null, None etc. to NaN by
# default, so those placeholders reach the agent as plain nulls.
_plant(task="invalid_entries", column="CUSTOMER_INITIAL_QUERY", defect="whitespace",
       rows=[126], value="Billing question ",
       expected={"min_count": 1},
       note="Trailing space")

# duplicate_rows — rows 130–139. Whole rows are copied over existing rows, so
# the row count stays the same. CONTACT_ID and SESSION_ID are left out of the
# exact and near comparisons (ci_agent_config.yaml), as surrogate IDs would be.
df.loc[131] = df.loc[130]                              # exact copy, same CONTACT_ID
df.loc[[133, 134]] = [df.loc[132].tolist()] * 2        # three identical rows
_plant(task="duplicate_rows", column="(all columns)", defect="exact_duplicates",
       expected={"label": "exact", "min_count": 3},
       note="Row 130 copied to 131; row 132 copied to 133 and 134")
df.loc[136, "CONTACT_ID"] = df.loc[135, "CONTACT_ID"]  # same ID, different contact
_plant(task="duplicate_rows", column="CONTACT_ID", defect="key_duplicates",
       expected={"label": "contact_id_unique", "min_count": 4},
       note="Row 136 reuses row 135's CONTACT_ID; the 3 exact copies share IDs too")
_row = df.loc[137].copy()
df.loc[137, "CHANNEL"] = "email"
_row["CHANNEL"] = "EMAIL"                               # differs only in case
_row["CONTACT_ID"], _row["SESSION_ID"] = df.loc[138, "CONTACT_ID"], df.loc[138, "SESSION_ID"]
df.loc[138] = _row
_plant(task="duplicate_rows", column="(all columns)", defect="near_duplicates",
       expected={"label": "near", "min_count": 1},
       note="Row 138 repeats row 137 under its own IDs with CHANNEL in upper case")

# categorical_cleaning, semantic matching (F2) — rows 140–144. "T1" is the
# initials of "Tier 1": string similarity misses the pair, the matcher finds it.
_plant(task="categorical_cleaning", column="AGENT_TEAM", defect="semantic_pair",
       rows=[140, 141, 142, 143, 144], value="T1",
       expected={"pair": ["Tier 1", "T1"]},
       note="Initials of an existing team name")

# missing_values — an always-null column that the dictionary defines, so it
# adds no "missing definition" finding of its own.
df["AGENT_SITE"] = None
_plant(task="missing_values", column="AGENT_SITE", defect="always_null",
       note="Defined in the dictionary but never populated")

# ── Record defects already present in the base data ─────────────────────────
# These come from the column definitions above rather than from planting.

# missing_values — high-null columns (configured threshold 0.50).
for _col in ("PREVIOUS_AGENT_ID", "REPEAT_CONTACT_REASON",
             "AI_CONVERSATION_SUMMARY", "CUSTOMER_COMMENT"):
    _plant(task="missing_values", column=_col, defect="high_null",
           note="Generated with a null rate above 0.50")

# categorical_cleaning — case variants and fuzzy near-duplicates.
_plant(task="categorical_cleaning", column="CHANNEL", defect="case_variants",
       expected={"variants": ["Email", "email", "EMAIL"]})
_plant(task="categorical_cleaning", column="CHANNEL", defect="case_variants",
       expected={"variants": ["chat", "Chat"]})
_plant(task="categorical_cleaning", column="AGENT_TEAM", defect="case_variants",
       expected={"variants": ["Tier 2", "tier 2"]})
_plant(task="categorical_cleaning", column="DISPOSITION", defect="case_variants",
       expected={"variants": ["Cancel", "cancel"]})
_plant(task="categorical_cleaning", column="DISPOSITION", defect="fuzzy_pair",
       expected={"pair": ["Amend Booking", "Amend a Booking"]})
# Look-alikes in the base data that string similarity pairs but that mean
# different things; the semantic matcher (F2) must dismiss them.
_plant(task="categorical_cleaning", column="DISPOSITION", defect="dismissed_pair",
       expected={"pair": ["Resolved", "Unresolved"]})
_plant(task="categorical_cleaning", column="PREVIOUS_AGENT_ID", defect="dismissed_pair",
       expected={"pair": ["AGT-021", "AGT-031"]})
# The rare planted values above also fall below the 1% low-frequency cutoff.
_plant(task="categorical_cleaning", column="CHANNEL", defect="low_frequency",
       expected={"value": "sms"})
_plant(task="categorical_cleaning", column="CONTACT_MONTH", defect="low_frequency",
       expected={"value": "2024/03"})

# data_dictionary — the dictionary types these IDs as integers, but the data
# holds prefixed strings ("CNT-000001", "AGT-031").
for _col in ("CONTACT_ID", "AGENT_ID", "PREVIOUS_AGENT_ID"):
    _plant(task="data_dictionary", column=_col, defect="type_inconsistency",
           note="Dictionary says Integer/Number; data is a prefixed string")

# data_dictionary — CSV columns the dictionary does not define.
for _col in ("AI_CONFIDENCE_SCORE", "CONTACT_DATE", "CUSTOMER_TENURE_DAYS",
             "DISPOSITION", "HOLD_TIME_SEC", "IS_CHURNED", "IS_REPEAT_CONTACT",
             "IS_TRANSFER", "IS_TRANSLATED", "REPEAT_CONTACT_REASON",
             "TRANSFER_COUNT", "WAIT_TIME_SEC", "WRAP_UP_TIME_SEC"):
    _plant(task="data_dictionary", column=_col, defect="missing_definition",
           note="Column is not defined in the data dictionary")

# data_types — profiling has no defects, so ground truth is the expected
# semantic classification of unambiguous columns.
for _col, _type in (("CONTACT_ID", "identifier"), ("CONTACT_DATE", "timestamp"),
                    ("CHANNEL", "categorical"), ("WAIT_TIME_SEC", "integer"),
                    ("AI_CONFIDENCE_SCORE", "decimal"),
                    ("IS_TRANSFER", "boolean_like"), ("AGENT_SITE", "unknown")):
    _plant(task="data_types", column=_col, defect="semantic_type",
           expected={"semantic_type": _type})

# referential_integrity — a second file, agents_ci.csv, that contacts refer
# to by AGENT_ID and PREVIOUS_AGENT_ID. Built without the random generator, so
# the contacts data above is unchanged. AGT-049 and AGT-050 are missing from
# it (orphans) and AGT-007 appears twice (a join would duplicate contacts).
_teams = ["Tier 1", "Tier 2", "Escalation", "Billing"]
agents = pd.DataFrame({
    "AGENT_ID": [f"AGT-{i:03d}" for i in range(1, 49)],
    "AGENT_TEAM": [_teams[i % 4] for i in range(1, 49)],
    "AGENT_SITE": ["Lisbon" if i % 2 else "Dublin" for i in range(1, 49)],
})
agents = pd.concat([agents, pd.DataFrame([{"AGENT_ID": "AGT-007", "AGENT_TEAM": "Billing",
                                           "AGENT_SITE": "Dublin"}])], ignore_index=True)
_missing = ["AGT-049", "AGT-050"]
_plant(task="referential_integrity", column="AGENT_ID", defect="orphan_key",
       expected={"label": "contact_agent", "min_count": int(df["AGENT_ID"].isin(_missing).sum())},
       note="Contacts handled by AGT-049 or AGT-050, which agents_ci.csv does not list")
_plant(task="referential_integrity", column="AGENT_ID", defect="parent_key_not_unique",
       expected={"label": "contact_agent", "min_count": 1},
       note="AGT-007 appears twice in agents_ci.csv")
_plant(task="referential_integrity", column="PREVIOUS_AGENT_ID", defect="orphan_key",
       expected={"label": "previous_agent",
                 "min_count": int(df["PREVIOUS_AGENT_ID"].isin(_missing).sum())},
       note="Optional key: its nulls are allowed, but AGT-049 and AGT-050 are orphans")

# ── Write outputs ────────────────────────────────────────────────────────────

OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
df.to_csv(OUT_PATH, index=False)
print(f"Generated {len(df):,} rows → {OUT_PATH}")
agents.to_csv(AGENTS_PATH, index=False)
print(f"Generated {len(agents):,} agents → {AGENTS_PATH}")

manifest = {
    "generator": "ci/generate_ci_data.py",
    "seed": SEED,
    "rows": len(df),
    "csv_path": str(OUT_PATH),
    "datasets": {"agents": str(AGENTS_PATH)},
    "defects": planted,
}
MANIFEST_PATH.write_text(json.dumps(manifest, indent=2, default=str) + "\n", encoding="utf-8")
print(f"Wrote {len(planted)} planted defects → {MANIFEST_PATH}")
