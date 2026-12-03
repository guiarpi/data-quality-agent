"""Duplicate rows (backlog P2.3)."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from agent.report.html_report import _card_metrics
from agent.report.trends import findings_of, metrics_of
from agent.review.reviewer import build_review_queue
from agent.tasks.duplicate_rows import DuplicateRowsTask, _normalise
from tests.helpers import report_text, run


def dup(env, df: pd.DataFrame, **cfg):
    env["config"]["duplicate_rows"] = {**env["config"]["duplicate_rows"], **cfg}
    return run(DuplicateRowsTask(), env, df)


def by_label(result) -> dict:
    return {f["label"]: f for f in result.raw_findings["duplicate_rows"]}


def orders(n: int = 20) -> pd.DataFrame:
    return pd.DataFrame({
        "id": [f"O-{i:03d}" for i in range(n)],
        "customer": [f"Customer {i}" for i in range(n)],
        "amount": [float(i * 10) for i in range(n)],
        "note": [f"note {i}" for i in range(n)],
    })


# ── Normalisation ───────────────────────────────────────────────────────────


def test_normalise_case_spaces_punctuation_and_nulls():
    s = pd.Series(["  Main St. ", "MAIN   st", "main-st", None, np.nan, "Café,  ☕"])
    assert _normalise(s).tolist() == ["main st", "main st", "mainst", "", "", "café"]


# ── Exact duplicates ────────────────────────────────────────────────────────


def test_exact_duplicates(env):
    df = orders()
    df.loc[5] = df.loc[4]                       # group of 2
    df.loc[[11, 12]] = [df.loc[10].tolist()] * 2  # group of 3
    result = dup(env, df)
    exact = by_label(result)["exact"]
    assert (exact["duplicate_rows"], exact["group_count"]) == (3, 2)
    assert exact["violation_rate"] == exact["observed_value"] == 3 / 20
    assert [g["size"] for g in exact["sample_groups"]] == [3, 2]     # largest first
    assert exact["sample_groups"][0]["rows"] == [10, 11, 12]
    assert exact["differing_columns"] == {}
    assert result.findings["exact_duplicate_rows"] == 3
    assert "near" not in by_label(result)


def test_clean_rows_produce_no_finding(env):
    result = dup(env, orders())
    assert result.raw_findings["duplicate_rows"] == []
    assert "_No duplicate rows found._" in report_text(result)


def test_nulls_compare_equal(env):
    df = orders(6)
    df["note"] = None
    df.loc[3] = df.loc[2]
    assert by_label(dup(env, df))["exact"]["duplicate_rows"] == 1


def test_ignore_columns_find_rows_differing_only_by_surrogate_ids(env):
    df = orders()
    df.loc[7, ["customer", "amount", "note"]] = df.loc[6, ["customer", "amount", "note"]].tolist()
    assert dup(env, df).raw_findings["duplicate_rows"] == []
    result = dup(env, df, ignore_columns=["ID", "missing_col"])       # case-insensitive
    exact = by_label(result)["exact"]
    assert exact["duplicate_rows"] == 1 and exact["columns"] == ["customer", "amount", "note"]
    assert exact["differing_columns"] == {"id": 1}                  # ignored columns still shown
    text = report_text(result)
    assert "- **Left out of exact and near comparisons:** `id`" in text
    assert "- ignore_columns: missing_col (not in CSV)" in text


def test_max_groups_shown(env):
    df = orders(30)
    for i in range(0, 20, 2):
        df.loc[i + 1] = df.loc[i]
    exact = by_label(dup(env, df, max_groups_shown=3))["exact"]
    assert exact["group_count"] == 10 and len(exact["sample_groups"]) == 3


# ── Near duplicates ─────────────────────────────────────────────────────────


def test_near_duplicates(env):
    df = orders()
    df.loc[3, ["customer", "note"]] = ["  CUSTOMER 2 ", "note, 2"]  # row 2 retyped
    df.loc[3, ["id", "amount"]] = [df.loc[2, "id"], df.loc[2, "amount"]]
    df.loc[9] = df.loc[8]                                             # exact, not near
    result = dup(env, df)
    found = by_label(result)
    assert found["exact"]["duplicate_rows"] == 1
    near = found["near"]
    assert (near["duplicate_rows"], near["group_count"]) == (1, 1)
    assert near["differing_columns"] == {"customer": 1, "note": 1}
    assert near["sample_groups"][0]["differing"] == {"customer": ["Customer 2", "  CUSTOMER 2 "],
                                                     "note": ["note 2", "note, 2"]}
    assert result.findings["near_duplicate_rows"] == 1


def test_near_group_with_an_exact_copy_counts_each_form_once(env):
    df = orders()
    df.loc[1] = df.loc[0]
    df.loc[2] = df.loc[0]
    df.loc[2, "customer"] = "CUSTOMER 0"
    found = by_label(dup(env, df))
    assert found["exact"]["duplicate_rows"] == 1
    assert found["near"]["duplicate_rows"] == 1
    assert found["near"]["sample_groups"][0]["rows"] == [0, 2]


@pytest.mark.parametrize("flags, labels", [
    ({"exact": False}, {"near"}),
    ({"near": False}, {"exact"}),
    ({"exact": False, "near": False}, set()),
])
def test_checks_can_be_turned_off(env, flags, labels):
    df = orders()
    df.loc[1] = df.loc[0]
    df.loc[3] = df.loc[2]
    df.loc[3, "customer"] = "customer 2"
    assert set(by_label(dup(env, df, **flags))) == labels


# ── Key duplicates ──────────────────────────────────────────────────────────


def test_key_duplicates_list_the_differing_columns(env):
    df = orders()
    df.loc[[4, 9], "id"] = df.loc[3, "id"]
    df.loc[15, "id"] = None                                 # null keys are not duplicates
    df.loc[16, "id"] = None
    result = dup(env, df, keys=[{"label": "id_unique", "columns": ["ID"]}])
    key = by_label(result)["id_unique"]
    assert (key["check"], key["duplicate_rows"], key["group_count"]) == ("key", 2, 1)
    assert key["columns"] == ["id"]
    assert key["differing_columns"] == {"amount": 1, "customer": 1, "note": 1}
    g = key["sample_groups"][0]
    assert g["shared"] == {"id": "O-003"} and g["differing"]["amount"] == ["30.0", "40.0", "90.0"]
    assert result.findings["key_rules_with_duplicates"] == 1
    text = report_text(result)
    assert "## Key duplicates — id_unique" in text
    assert "**Group 1** — 3 rows; `id` = O-003" in text
    assert "| 1 | Customer 3 | 30.0 | note 3 |" in text


def test_composite_key_and_default_label(env):
    df = orders()
    df["region"] = ["N", "S"] * 10
    df.loc[1, "customer"] = df.loc[0, "customer"]          # same customer, other region
    df.loc[2, "customer"] = df.loc[0, "customer"]          # same customer and region
    result = dup(env, df, keys=[{"columns": ["customer", "region"]}])
    key = by_label(result)["unnamed"]
    assert key["duplicate_rows"] == 1 and key["sample_groups"][0]["rows"] == [0, 2]
    assert "Rows sharing customer, region" in key["description"]


def test_key_with_a_time_window(env):
    df = pd.DataFrame({
        "complaint": ["Noise"] * 5 + ["Heat"],
        "address": ["1 Main St"] * 5 + ["1 Main St"],
        "created": ["2024-01-01 10:00:00", "2024-01-01 10:00:30", "2024-01-01 10:20:00",
                    "2024-01-01 10:20:50", "not a date", "2024-01-01 10:00:10"],
    })
    rule = {"label": "resubmitted", "columns": ["complaint", "address"],
            "time_column": "created", "within_seconds": 60}
    key = by_label(dup(env, df, exact=False, near=False, keys=[rule]))["resubmitted"]
    assert (key["duplicate_rows"], key["group_count"]) == (2, 2)
    assert [g["rows"] for g in key["sample_groups"]] == [[0, 1], [2, 3]]
    assert key["description"] == ("Rows sharing complaint, address, "
                                  "each within 60 s of the previous one by created")


@pytest.mark.parametrize("rule, reason", [
    ({"label": "k", "columns": ["nope"]}, "k (column not in CSV: nope)"),
    ({"label": "k", "columns": []}, "k (column not in CSV: none configured)"),
    ({"label": "k", "columns": ["id"], "time_column": "when"}, "k (time column not in CSV: when)"),
])
def test_unusable_key_rules_are_skipped(env, rule, reason):
    result = dup(env, orders(), keys=[rule])
    assert "k" not in by_label(result)
    assert f"- {reason}" in report_text(result)


def test_min_violation_rate(env):
    df = orders()
    df.loc[1] = df.loc[0]                                   # 5%
    assert by_label(dup(env, df, min_violation_rate=0.05))["exact"]["duplicate_rows"] == 1
    assert dup(env, df, min_violation_rate=0.06).raw_findings["duplicate_rows"] == []


def test_report_escapes_pipes_and_truncates_long_values(env):
    df = orders()
    df.loc[1] = df.loc[0]
    df.loc[1, "note"] = "a|b " + "x" * 100
    df.loc[1, "customer"] = "CUSTOMER 0"
    df.loc[0, "note"] = "A|B " + "x" * 100
    text = report_text(dup(env, df))
    assert "a\\|b " in text and "…" in text and "x" * 70 not in text


# ── Suppression and the review loop ─────────────────────────────────────────


def test_suppression_and_resurfacing(env):
    from tests.helpers import accept

    df = orders()
    df.loc[1] = df.loc[0]                                   # 5%
    accept(env, "exact", "exact_duplicate", 0.05)
    result = dup(env, df)
    assert result.raw_findings["suppressed"] == [{"label": "exact", "issue_type": "exact_duplicate"}]
    assert result.findings["suppressed_by_learnings"] == 1
    for i in range(2, 8, 2):                                # 20%: beyond the 1-point tolerance
        df.loc[i + 1] = df.loc[i]
    worse = by_label(dup(env, df))["exact"]
    assert worse["previously_accepted"]["status"] == "worse"
    assert worse["previously_accepted"]["accepted_value"] == pytest.approx(0.05)


def test_findings_reach_the_review_queue(env):
    df = orders()
    df.loc[1] = df.loc[0]
    df.loc[3] = df.loc[2]
    df.loc[3, "customer"] = "customer 2"
    df.loc[5, "id"] = df.loc[4, "id"]
    result = dup(env, df, keys=[{"label": "id_unique", "columns": ["id"]}])
    queue = build_review_queue({"task_results": {"duplicate_rows": result.raw_findings}})
    assert {(i.column, i.issue_type, i.expected_type) for i in queue} == {
        ("exact", "exact_duplicate", "exact"), ("near", "near_duplicate", "near"),
        ("id_unique", "duplicate_key", "key")}
    exact = next(i for i in queue if i.column == "exact")
    assert exact.observed_value == pytest.approx(0.05)
    assert "1 duplicate row(s) (5.00%) in 1 group(s)" in exact.detail


def test_dashboard_card_and_trends():
    metrics, status = _card_metrics("duplicate_rows", {"exact_duplicate_rows": 2, "near_duplicate_rows": 0,
                                                       "key_rules_with_duplicates": 1}, True)
    assert metrics == [("exact dup rows", 2), ("near dup rows", 0), ("key rules", 1)] and status == "warn"
    assert _card_metrics("duplicate_rows", {}, True)[1] == "ok"
    record = {"tasks": {"duplicate_rows": {"summary": {}, "findings": {"duplicate_rows": [
        {"label": "exact", "check": "exact", "violation_rate": 0.1}]}}}}
    assert metrics_of(record)["duplicate_rows.duplicate_rate[exact]"] == 0.1
    assert findings_of(record) == {"duplicate_rows.exact_duplicates[exact]"}


def test_rows_that_differ_after_a_null_are_not_duplicates(env):
    """Found on NYC 311: rows were keyed as one string with NUL marking nulls,
    and pandas 2 truncates strings at NUL when grouping, so every row with the
    same first value and a null second value was one "duplicate" group."""
    df = pd.DataFrame({
        "created": ["2026-11-02 12:55:08"] * 3,
        "closed": [None, None, None],
        "complaint": ["PAINT", "PLUMBING", "ELECTRIC"],
    })
    assert dup(env, df).raw_findings["duplicate_rows"] == []
    df.loc[3] = df.loc[1]
    assert by_label(dup(env, df))["exact"]["sample_groups"][0]["rows"] == [1, 3]


def test_nul_bytes_in_values_do_not_merge_rows(env):
    df = pd.DataFrame({"code": ["a\x00x", "a\x00y", "a\x00x"], "n": [1, 1, 1]})
    found = by_label(dup(env, df, keys=[{"label": "code_unique", "columns": ["code"]}]))
    assert found["exact"]["sample_groups"][0]["rows"] == [0, 2]
    assert found["code_unique"]["duplicate_rows"] == 1


# ── Row ids are built a column at a time (F4) ────────────────────────────────

def test_row_ids_tell_a_value_from_a_null():
    from agent.tasks.duplicate_rows import _row_ids
    ids = _row_ids(pd.DataFrame({"a": ["a", "a", "a"], "b": ["x", None, None]}))
    assert ids[0] != ids[1] and ids[1] == ids[2]          # a null equals a null, not "x"


def test_row_ids_group_exactly_as_a_groupby_over_all_columns():
    """The column-at-a-time ids must partition rows as the old single groupby did."""
    import numpy as np
    from agent.tasks.duplicate_rows import _row_ids, _text
    rng = np.random.default_rng(0)
    for trial in range(300):
        n, k = int(rng.integers(1, 40)), int(rng.integers(1, 5))
        frame = pd.DataFrame({f"c{j}": rng.choice(["a", "b", None, "a\x00b", "a\x00c", "1"], n).tolist()
                              for j in range(k)})
        text = _text(frame)
        old = text.groupby(list(text.columns), dropna=False, sort=False).ngroup()
        new = _row_ids(frame)
        pairs = set(zip(old.tolist(), new.tolist()))
        assert len(pairs) == len(set(old)) == len(set(new)), (trial, frame)
