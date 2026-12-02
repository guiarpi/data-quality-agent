"""Shared test datasets, kept as code rather than committed CSV files.

ADVERSARIAL_CSV reproduces the hostile inputs that crashed the agent before
release (CASE_STUDY.md, "Adversarial fixtures find what normal use does not"):
mixed date formats and UTC offsets in one column, an all-null column, booleans,
unicode and emoji, extreme magnitudes, embedded commas and quotes, padded and
placeholder strings.

`clean_dataset` builds a correct dataset with a matching dictionary and rules,
for the precision test: a working agent must find nothing wrong with it.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ADVERSARIAL_CSV = '''\
id,event_at,all_null,flag,label,amount,note,code,score,extreme
1,2024-01-05 10:00:00,,True,Café ☕,1.5,"a, b",A1,3,1.5
2,2024-01-05T10:00:00+05:00,,False,naïve 🚀,1e308,"he said ""hi""",A2,,1e308
3,05/01/2024,,True,ÜBER,-1e308,  padded  ,A3,7,-1e308
4,2024-01-06 11:30:00Z,,False,Café ☕,0,N/A,A4,2,0
5,1970-01-01,,True,北京,inf,"line, with, commas",A5,9,inf
6,not a date,,False,naïve 🚀,-inf,Unspecified,A6,1,-inf
7,2024-02-29 23:59:59-08:00,,True,ÜBER,nan,"",A7,4,
8,,,False,über,123456789012345678901234567890,TBD,A8,5,2.5
9,2024-03-01,,True,Café ☕,2.5,  double  space,A9,6,3.5
10,2099-12-31 00:00:00,,False,北京,3.5,ok,A10,8,4.5
'''

ADVERSARIAL_DICTIONARY = """\
| Variable | Definition | Data Type |
| --- | --- | --- |
| id | Row id | Integer/Number |
| event_at | When it happened | Timestamp |
| all_null | Never populated | String/Text |
| flag | A flag | Boolean |
| label | Label with unicode | String/Text |
| amount | Extreme numbers | Integer/Number |
| note | Free text | String/Text |
| code | A code | String/Text |
| score | 0-10 | Integer/Number |
| extreme | Infinities and 1e308, all numeric | Integer/Number |
"""


def write_adversarial(directory: Path) -> tuple[Path, Path]:
    csv_path = directory / "adversarial.csv"
    dict_path = directory / "adversarial_dictionary.md"
    csv_path.write_text(ADVERSARIAL_CSV, encoding="utf-8")
    dict_path.write_text(ADVERSARIAL_DICTIONARY, encoding="utf-8")
    return csv_path, dict_path


# ── Clean dataset for the precision test ────────────────────────────────────

CLEAN_DICTIONARY = """\
| Variable | Definition | Data Type |
| --- | --- | --- |
| order_id | Unique order identifier | String/Text |
| created_at | When the order was created | Timestamp |
| shipped_at | When the order shipped | Timestamp |
| channel | Sales channel | String/Text |
| region | Customer region | String/Text |
| quantity | Units ordered | Integer/Number |
| rating | Customer rating, 1-5 | Integer/Number |
| is_gift | Gift order | Boolean |
"""

CLEAN_RULES: dict[str, Any] = {
    "impossible_values": [
        {"label": "rating_range", "column": "rating", "min": 1, "max": 5},
        {"label": "quantity_positive", "column": "quantity", "min": 1},
        {"label": "ship_after_create", "earlier": "created_at", "later": "shipped_at"},
        {"label": "gift_has_channel", "when_column": "is_gift", "when_value": True,
         "then_column": "channel"},
    ],
    "invalid_entries": [
        {"label": "channel_enum", "type": "enum", "column": "channel",
         "allowed": ["Web", "Store", "Phone"]},
        {"label": "order_id_format", "type": "pattern", "column": "order_id",
         "pattern": r"^ORD-\d{5}$"},
    ],
}


def clean_dataset(n: int = 600, seed: int = 0) -> pd.DataFrame:
    """A correct dataset: no nulls, no placeholders, no padding, balanced
    categories, bounded numbers and ordered dates."""
    rng = np.random.default_rng(seed)
    created = pd.Timestamp("2025-01-01") + pd.to_timedelta(rng.integers(0, 300 * 24, n), unit="h")
    shipped = created + pd.to_timedelta(rng.integers(1, 72, n), unit="h")
    return pd.DataFrame({
        "order_id": [f"ORD-{i:05d}" for i in range(n)],
        "created_at": created.strftime("%Y-%m-%d %H:%M:%S"),
        "shipped_at": shipped.strftime("%Y-%m-%d %H:%M:%S"),
        "channel": np.resize(["Web", "Store", "Phone"], n),
        "region": np.resize(["North", "South", "East", "West"], n),
        "quantity": rng.integers(1, 10, n),
        "rating": np.resize([1, 2, 3, 4, 5], n),
        "is_gift": np.resize([True, False], n),
    })
