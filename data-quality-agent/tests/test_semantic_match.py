"""Free semantic deduplication (backlog F2): the matcher, its use in
categorical_cleaning, and its score on the labelled pairs."""
from __future__ import annotations

import contextlib
import io
from pathlib import Path

import pandas as pd
import pytest

from agent.tasks.base_task import RunContext
from agent.tasks.categorical_cleaning import CategoricalCleaningTask
from agent.tasks.semantic_match import DIFFERENT, SAME, Judge, judge


@pytest.mark.parametrize("a, b, reason", [
    ("Noise - Residential", "Noise Residential", "differs only in case, spacing or punctuation"),
    ("E-commerce", "Ecommerce", "differs only in case, spacing or punctuation"),
    ("Bronx", "The Bronx", "differs only by a leading article"),
    ("Colour", "Color", "British and American spelling"),
    ("Organisation", "Organization", "British and American spelling"),
    ("Grey", "Gray", "British and American spelling"),
    ("Cancelled", "Canceled", "British and American spelling"),
    ("Accessories", "Accessory", "singular and plural"),
    ("Electronics", "Electronic", "singular and plural"),
    ("Staten Island", "Staten Is.", "abbreviation"),
    ("Senior Engineer", "Sr. Engineer", "abbreviation"),
    ("Fifth Avenue", "Fifth Ave", "abbreviation"),
    ("Limited", "Ltd", "abbreviation"),
    ("United Kingdom", "UK", "initials"),
    ("New York Police Department", "NYPD", "initials"),
    ("Department of Finance", "DF", "initials"),
    ("World Health Organization", "WHO", "initials"),
    ("Female", "F", "single-letter code"),
    ("New York", "New York City", "one label extends the other"),
    ("United States", "United States of America", "one label extends the other"),
    ("Portuguese", "Portugese", "likely typo (one letter)"),
])
def test_same(a, b, reason):
    assert judge(a, b).verdict == SAME and judge(a, b).reason == reason
    assert judge(b, a).verdict == SAME          # symmetric


@pytest.mark.parametrize("a, b, reason", [
    ("AGT-021", "AGT-031", "different numbers"),
    ("Q1", "Q2", "different numbers"),
    ("2024-02", "2024-09", "different numbers"),
    ("North America", "South America", "opposite words"),
    ("Credit Card", "Debit Card", "opposite words"),
    ("Inbound", "Outbound", "opposite words"),
    ("Pre-sale", "Post-sale", "opposite words"),
    ("Unpaid", "Paid", "opposite words"),
    ("Resolved", "Unresolved", "a prefix changes the meaning"),
    ("Undergraduate", "Graduate", "a prefix changes the meaning"),
    ("Women's Shoes", "Men's Shoes", "opposite words"),
    ("Biweekly", "Weekly", "a prefix changes the meaning"),
    ("Sr. Manager", "Manager", "a qualifier makes it narrower"),
    ("Pro Plus", "Pro", "a qualifier makes it narrower"),
    ("Austria", "Australia", "different words that look alike"),
    ("Slovakia", "Slovenia", "different words that look alike"),
    ("Iran", "Iraq", "different words that look alike"),
    ("Administrator", "Administration", "different words that look alike"),
])
def test_different(a, b, reason):
    v = judge(a, b)
    assert v.verdict == DIFFERENT and v.reason.startswith(reason), v
    assert judge(b, a).verdict == DIFFERENT


@pytest.mark.parametrize("a, b", [
    ("California", "CA"),            # a two-letter code of one word: could be Ukraine / UK
    ("Germany", "Deutschland"),      # needs a synonym list
    ("ELECTRIC", "Electrical"),      # a word and its longer form: string similarity decides
    ("South/Downtown", "Southbound/Downtown"),
    ("Niger", "Nigeria"),
    ("Sales", "Sales Operations"),   # one-word label: an extension is not assumed
    ("Ship", "Shop"),                # short words: no typo guess
    ("", "x"),
    ("...", "Open"),
])
def test_no_opinion(a, b):
    assert judge(a, b).verdict is None


def test_initials_need_an_upper_case_code():
    assert judge("United Kingdom", "uk").verdict is None
    assert judge("World Health Organization", "who").verdict is None


def test_single_letter_needs_one_word():
    assert judge("Fast Track", "F").verdict is None


def test_synonyms_from_config():
    j = Judge([["Germany", "Deutschland", "DE"], ["Gray", "Silver"]])
    assert j("Germany", "Deutschland").reason == "listed as synonyms"
    assert j("deutschland", "de").verdict == SAME            # case-insensitive, same group
    assert j("Germany", "Silver").verdict is None            # different groups
    assert judge("Germany", "Deutschland", [["germany", "deutschland"]]).verdict == SAME


def test_synonyms_do_not_override_identical_spelling_rules():
    assert Judge([])("Colour", "Color").verdict == SAME


# ---------------------------------------------------------------------------
# In categorical_cleaning
# ---------------------------------------------------------------------------

def run_task(tmp_path: Path, df: pd.DataFrame, **cfg) -> dict:
    config = {
        "data_dictionary": {"csv_path": str(tmp_path / "x.csv"), "reports_dir": str(tmp_path / "r")},
        "categorical_cleaning": {"reports_dir": str(tmp_path / "r"),
                                 "knowledge_base_path": str(tmp_path / "kb.json"),
                                 "low_frequency_threshold": 0.0, **cfg},
    }
    ctx = RunContext(base_dir=tmp_path, config=config, sample_df=df)
    with contextlib.redirect_stdout(io.StringIO()):
        result = CategoricalCleaningTask().run(ctx)
    assert result.ok
    return {"result": result, "findings": {f["column"]: f for f in result.raw_findings["categorical_findings"]},
            "report": Path(result.report_path).read_text(encoding="utf-8")}


def frame() -> pd.DataFrame:
    return pd.DataFrame({"country": ["United Kingdom"] * 50 + ["UK"] * 20 + ["Austria"] * 30
                         + ["Australia"] * 25 + ["Germany"] * 10 + ["Deutschland"] * 5})


def test_task_finds_semantic_pairs_and_dismisses_lookalikes(tmp_path):
    out = run_task(tmp_path, frame())
    f = out["findings"]["country"]
    assert [(p["a"], p["b"], p["match"], p["reason"]) for p in f["fuzzy_pairs"]] == [
        ("United Kingdom", "UK", "semantic", "initials")]
    assert f["fuzzy_pairs"][0]["count_a"] == 50 and f["fuzzy_pairs"][0]["count_b"] == 20
    assert [(p["a"], p["b"]) for p in f["dismissed_pairs"]] == [("Austria", "Australia")]
    assert f["observed_value"] == 1                    # dismissed pairs are not issues
    s = out["result"].findings
    assert (s["semantic_pairs"], s["dismissed_lookalike_pairs"], s["columns_with_fuzzy_pairs"]) == (1, 1, 1)
    assert "| `United Kingdom` | `UK` |" in out["report"] and "initials |" in out["report"]
    assert "### Look-alike pairs dismissed" in out["report"]


def test_task_uses_configured_synonyms(tmp_path):
    out = run_task(tmp_path, frame(), synonyms=[["Germany", "Deutschland"]])
    pairs = {(p["a"], p["b"]): p["reason"] for p in out["findings"]["country"]["fuzzy_pairs"]}
    assert pairs[("Germany", "Deutschland")] == "listed as synonyms"


def test_task_with_semantic_matching_off_is_unchanged(tmp_path):
    out = run_task(tmp_path, frame(), semantic_matching=False)
    f = out["findings"]["country"]
    assert [(p["a"], p["b"]) for p in f["fuzzy_pairs"]] == [("Austria", "Australia")]
    assert "match" not in f["fuzzy_pairs"][0] and f["dismissed_pairs"] == []


def test_string_pairs_keep_their_similarity_and_get_a_reason(tmp_path):
    df = pd.DataFrame({"c": ["Cancelled"] * 40 + ["Canceled"] * 5 + ["Open"] * 30})
    pair = run_task(tmp_path, df)["findings"]["c"]["fuzzy_pairs"][0]
    assert (pair["match"], pair["reason"]) == ("string", "British and American spelling")
    assert pair["similarity"] >= 0.85


def test_report_caps_dismissed_rows(tmp_path):
    df = pd.DataFrame({"id": [f"AGT-{i:03d}" for i in range(1, 31)] * 3})
    df["id"] = df["id"].where(df.index != 0, "agt-001")        # a case variant, so the column has a finding
    out = run_task(tmp_path, df)
    dismissed = out["findings"]["id"]["dismissed_pairs"]
    assert len(dismissed) > 10 and all(p["reason"].startswith("different numbers") for p in dismissed)
    assert out["findings"]["id"]["fuzzy_pairs"] == []
    assert f"and {len(dismissed) - 10:,} more" in out["report"]


def test_dismissed_pairs_in_columns_without_findings_are_still_reported(tmp_path):
    df = pd.DataFrame({"id": [f"AGT-{i:03d}" for i in range(1, 31)] * 3})
    out = run_task(tmp_path, df)
    assert out["findings"] == {}                                  # nothing to review
    dismissed = out["result"].raw_findings["dismissed_pairs"]
    assert len(dismissed) == out["result"].findings["dismissed_lookalike_pairs"] > 0
    assert {p["column"] for p in dismissed} == {"id"}
    assert "## Look-alike pairs dismissed in columns with no other issue" in out["report"]
    assert f"| `id` | {len(dismissed):,} |" in out["report"]


# ---------------------------------------------------------------------------
# Scores on the labelled pairs
# ---------------------------------------------------------------------------

def test_holdout_set_is_well_formed():
    from ci.dedup_holdout_set import CASES
    from ci.llm_dedup_eval_set import CASES as SEEN
    assert len(CASES) == 38
    assert {c["label"] for c in CASES} == {"same", "different"}
    seen = {frozenset((c["a"], c["b"])) for c in SEEN}
    assert not any(frozenset((c["a"], c["b"])) in seen for c in CASES)   # no overlap


def test_scores_floor():
    """A floor, not a target: falling below these means a regression."""
    from ci.dedup_holdout_set import CASES as HOLDOUT
    from ci.eval_semantic_dedup import score
    from ci.llm_dedup_eval_set import CASES as SEEN
    held = score(HOLDOUT, Judge())
    assert held["correct"] >= 36 and held["false_merges"] == 0
    assert score(HOLDOUT, None)["correct"] == 19              # the string-similarity baseline
    seen = score(SEEN, Judge())
    assert seen["correct"] >= 42 and seen["false_merges"] == 0


def test_eval_script_runs(capsys):
    from ci import eval_semantic_dedup
    assert eval_semantic_dedup.main(["--show", "none"]) == 0
    out = capsys.readouterr().out
    assert "held-out: 38 pairs" in out and "semantic  accuracy 36/38" in out
