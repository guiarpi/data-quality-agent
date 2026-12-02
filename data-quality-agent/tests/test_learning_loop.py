"""The learning loop: each run gets quieter about what was reviewed, and only that.

Covers the review sources (scripted, file-based, terminal), attribution, the
loop end to end through the CLI, isolation between issue types, and the
interaction with P0.2's tolerance: an accepted finding that worsens comes back.
"""
from __future__ import annotations

import builtins
from pathlib import Path

import pandas as pd
import pytest
import yaml

from agent.review.file_review import apply_pending, write_pending
from agent.review.reviewer import (
    Decision, ScriptedReviewSource, TerminalReviewSource, build_review_queue, review_items,
)
from agent.runner import main
from knowledge.knowledge_base import KnowledgeBase


# ── A project on disk, driven through the real CLI ──────────────────────────


@pytest.fixture
def project(env, capsys):
    """Write a CSV and config for env; return helpers to run the agent and
    inspect its findings."""
    tmp = env["tmp"]
    csv_path = tmp / "data.csv"
    config = {**env["config"], "review": {"mode": "file"}, "html_report": {"enabled": False},
              "sampling": {"method": "head"}}
    config["data_dictionary"] = {**config["data_dictionary"], "csv_path": str(csv_path)}
    config["outliers"] = {**config["outliers"], "min_non_null_rows": 30}
    config_path = tmp / "agent_config.yaml"
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    pending = Path(config["data_dictionary"]["knowledge_base_path"]).parent / "pending_review.yaml"

    def write_data(n_null_notes: int = 12, n_placeholder: int = 2, n_bad_scores: int = 2) -> None:
        n = 20
        pd.DataFrame({
            "amount": ["12"] * n,
            "notes": [None] * n_null_notes + ["N/A"] * n_placeholder + ["ok"] * (n - n_null_notes - n_placeholder),
            "score": [99] * n_bad_scores + [5] * (n - n_bad_scores),
            "extra": ["x"] * n,                                    # not in the dictionary
        }).to_csv(csv_path, index=False)

    def run_agent() -> set[str]:
        assert main(["--config", str(config_path)]) == 0
        capsys.readouterr()
        return {e["id"] for e in yaml.safe_load(pending.read_text())["findings"]}

    def decide(decisions: dict[str, tuple[str, str, str]]) -> None:
        data = yaml.safe_load(pending.read_text())
        for entry in data["findings"]:
            if entry["id"] in decisions:
                entry["decision"], entry["note"], entry["reviewer"] = decisions[entry["id"]]
        pending.write_text(yaml.safe_dump(data), encoding="utf-8")

    return {"write_data": write_data, "run": run_agent, "decide": decide, "pending": pending,
            "kb": lambda: KnowledgeBase(Path(config["data_dictionary"]["knowledge_base_path"]))}


HIGH_NULL = "missing_values:high_null:notes"
PLACEHOLDER = "invalid_entries:placeholder_value:notes"
SCORE = "impossible_values:impossible_value:score_range"
EXTRA = "data_dictionary:missing_definition:extra"


def test_loop_suppresses_exactly_the_accepted_subset(project):
    project["write_data"]()
    first = project["run"]()
    assert {HIGH_NULL, PLACEHOLDER, SCORE, EXTRA} <= first

    project["decide"]({HIGH_NULL: ("accept", "optional field", "ana"),
                       EXTRA: ("accept", "helper column", "ana"),
                       SCORE: ("reject", "real bug", "ben")})
    second = project["run"]()

    # Accepted: suppressed, so no longer pending. Rejected: decided, so not
    # pending either, but still reported. Untouched: still pending.
    assert second == first - {HIGH_NULL, EXTRA, SCORE}
    kb = project["kb"]()
    assert kb.check("notes", "high_null", 0.6).suppress
    assert kb.latest("score_range", "impossible_value")["resolution"] == "confirmed_issue"


def test_accepting_one_issue_does_not_suppress_another_on_the_same_column(project):
    project["write_data"]()
    project["run"]()
    project["decide"]({HIGH_NULL: ("accept", "", "ana")})
    second = project["run"]()
    assert HIGH_NULL not in second
    assert PLACEHOLDER in second                       # same column, different issue


def test_accepted_finding_that_worsens_comes_back(project):
    project["write_data"](n_null_notes=12)            # 60% null
    project["run"]()
    project["decide"]({HIGH_NULL: ("accept", "optional", "ana")})
    assert HIGH_NULL not in project["run"]()

    project["write_data"](n_null_notes=17)            # 85% null: beyond 60% + 10 pts
    again = project["run"]()
    assert HIGH_NULL in again
    entry = next(e for e in yaml.safe_load(project["pending"].read_text())["findings"] if e["id"] == HIGH_NULL)
    assert "now worse" in entry["previously_accepted"] and "85.0%" in entry["previously_accepted"]


def test_decisions_are_attributed(project):
    project["write_data"]()
    project["run"]()
    project["decide"]({HIGH_NULL: ("accept", "optional field", "ana")})
    project["run"]()
    learning = project["kb"]().latest("notes", "high_null")
    assert (learning["reviewed_by"], learning["review_source"], learning["note"]) == ("ana", "file", "optional field")
    assert learning["observed_value"] == pytest.approx(0.6)


def test_partial_edits_survive_a_run(project):
    """A note typed without a decision yet must not be wiped by the next run."""
    project["write_data"]()
    project["run"]()
    project["decide"]({PLACEHOLDER: ("", "checking with the data owner", "ana")})
    project["run"]()
    entry = next(e for e in yaml.safe_load(project["pending"].read_text())["findings"] if e["id"] == PLACEHOLDER)
    assert entry["note"] == "checking with the data owner"


def test_invalid_decisions_are_kept_and_reported(project, capsys):
    project["write_data"]()
    project["run"]()
    project["decide"]({HIGH_NULL: ("maybe", "", "")})
    pending_before = project["pending"].read_text()
    kb_before = len(project["kb"]().all_learnings())
    result = apply_pending(project["pending"], lambda task: project["kb"]())
    assert result.applied == [] and HIGH_NULL in result.invalid[0]
    assert len(project["kb"]().all_learnings()) == kb_before
    assert "maybe" in project["pending"].read_text() and "maybe" in pending_before


# ── Review sources against the same queue ───────────────────────────────────


def payload_for(env) -> dict:
    return {"task_order": ["missing_values"], "task_results": {"missing_values": {
        "always_null": ["gone"],
        "high_null": [{"column": "notes", "null_rate": 0.6, "observed_value": 0.6}],
        "kb_path": str(env["kb_path"]),
    }}}


def test_queue_items_have_stable_ids(env):
    keys = [i.key for i in build_review_queue(payload_for(env))]
    assert keys == ["missing_values:always_null:gone", "missing_values:high_null:notes"]


def test_scripted_source_records_only_its_decisions(env):
    kb = KnowledgeBase(env["kb_path"])
    source = ScriptedReviewSource({"missing_values:high_null:notes": Decision("false_positive", "fine")})
    added = review_items(build_review_queue(payload_for(env)), kb, source)
    assert added == 1
    assert kb.latest("notes", "high_null")["review_source"] == "scripted"
    assert kb.latest("gone", "always_null") is None


def test_terminal_source_keeps_its_prompts(env, monkeypatch):
    answers = iter(["c", "looks real", "q"])
    monkeypatch.setattr(builtins, "input", lambda *_: next(answers))
    kb = KnowledgeBase(env["kb_path"])
    added = review_items(build_review_queue(payload_for(env)), kb, TerminalReviewSource())
    assert added == 1                                     # second item: quit
    assert kb.latest("gone", "always_null")["resolution"] == "confirmed_issue"


def test_write_pending_lists_only_undecided_or_resurfaced(env):
    kb = KnowledgeBase(env["kb_path"])
    kb.add_learning(column_name="gone", issue_type="always_null", expected_type="—",
                    detail="", resolution="confirmed_issue")
    path = env["tmp"] / "pending.yaml"
    written = write_pending(path, build_review_queue(payload_for(env)), lambda task: kb)
    assert written == 1
    assert [e["id"] for e in yaml.safe_load(path.read_text())["findings"]] == ["missing_values:high_null:notes"]
    assert path.read_text().startswith("# Pending data quality review")


def test_unknown_review_mode_is_a_config_error(env, capsys):
    config = {**env["config"], "review": {"mode": "email"}}
    config["data_dictionary"] = {**config["data_dictionary"], "csv_path": str(env["tmp"] / "d.csv")}
    pd.DataFrame({"amount": ["1"]}).to_csv(env["tmp"] / "d.csv", index=False)
    path = env["tmp"] / "c.yaml"
    path.write_text(yaml.safe_dump(config))
    assert main(["--config", str(path)]) == 1
    assert "review.mode" in capsys.readouterr().err


def test_applied_decisions_leave_the_file_and_are_not_applied_twice(env):
    kb = KnowledgeBase(env["kb_path"])
    path = env["tmp"] / "pending.yaml"
    write_pending(path, build_review_queue(payload_for(env)), lambda task: kb)
    data = yaml.safe_load(path.read_text())
    data["findings"][1].update(decision="accept", reviewer="ana")      # high_null: decided
    path.write_text(yaml.safe_dump(data))

    first = apply_pending(path, lambda task: kb)
    second = apply_pending(path, lambda task: kb)
    assert (first.applied, second.applied) == (["missing_values:high_null:notes"], [])
    assert [e["id"] for e in yaml.safe_load(path.read_text())["findings"]] == ["missing_values:always_null:gone"]
    assert len(kb.all_learnings()) == 1
