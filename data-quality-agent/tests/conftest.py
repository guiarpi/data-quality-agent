"""Shared pytest fixtures.

`env` gives each test an isolated directory with a config for every task,
a tiny data dictionary, and its own knowledge base and reports folder.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest


@pytest.fixture
def env(tmp_path: Path) -> dict[str, Any]:
    kb_path = tmp_path / "learnings.json"
    reports = tmp_path / "reports"
    common = {"reports_dir": str(reports), "knowledge_base_path": str(kb_path)}
    csv_path = tmp_path / "data.csv"
    dict_path = tmp_path / "dictionary.md"
    dict_path.write_text(
        "| Variable | Definition | Data Type |\n"
        "| --- | --- | --- |\n"
        "| amount | Order amount | Integer/Number |\n",
        encoding="utf-8",
    )
    config = {
        "data_dictionary": {
            **common,
            "csv_path": str(csv_path),
            "dictionary_path": str(dict_path),
            "sample_rows": 1000,
            "inconsistency_threshold": 0.05,
            "case_insensitive_column_match": True,
        },
        "missing_values": {**common, "high_null_threshold": 0.50},
        "impossible_values": {
            **common,
            "min_violation_rate": 0.0,
            "rules": [{"label": "score_range", "column": "score", "min": 0, "max": 10}],
        },
        "categorical_cleaning": {
            **common,
            "max_cardinality": 50,
            "similarity_threshold": 0.85,
            "low_frequency_threshold": 0.0,
            "columns_include": [],
            "columns_exclude": [],
        },
        "data_types": {"reports_dir": str(reports)},
        "invalid_entries": {**common, "rules": []},
        "outliers": {**common, "min_non_null_rows": 5},
        "duplicate_rows": {**common},
        "llm_dedup": {"enabled": False},
        "knowledge_base": {"tolerance": {"high_null": 0.10, "impossible_value": 0.05,
                                         "type_mismatch": 0.05, "categorical_cleaning": 2}},
    }
    return {"tmp": tmp_path, "config": config, "kb_path": kb_path, "csv_path": csv_path}


# ── hypothesis profiles ─────────────────────────────────────────────────────
import os  # noqa: E402

from hypothesis import settings  # noqa: E402

settings.register_profile("ci", max_examples=75, deadline=None, derandomize=True, print_blob=True)
settings.register_profile("dev", max_examples=1000, deadline=None, print_blob=True)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))
