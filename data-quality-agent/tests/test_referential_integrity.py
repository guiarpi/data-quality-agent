"""Referential integrity across files (backlog P2.4)."""
from __future__ import annotations

import contextlib
import io
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from agent.report.html_report import _card_metrics
from agent.report.trends import findings_of, metrics_of
from agent.review.reviewer import build_review_queue
from agent.runner import main as run_agent
from agent.sampling import SamplingError, load_columns
from agent.tasks.base_task import RunContext
from agent.tasks.referential_integrity import ReferentialIntegrityTask, key_text
from tests.helpers import accept, report_text, run


def setup(env, parent: pd.DataFrame, relationships: list[dict], name: str = "agents", **cfg) -> None:
    path = env["tmp"] / f"{name}.csv"
    parent.to_csv(path, index=False)
    env["config"]["datasets"] = {name: {"csv_path": str(path)}}
    env["config"]["referential_integrity"] = {**env["config"].get("referential_integrity", {}),
                                              **env["config"]["missing_values"], **cfg,
                                              "relationships": relationships}


def rel(**kw) -> dict:
    return {"label": "contact_agent", "child_columns": ["agent_id"], "parent": "agents",
            "parent_columns": ["agent_id"], **kw}


AGENTS = pd.DataFrame({"agent_id": [f"A{i}" for i in range(1, 6)], "team": list("xyzxy")})


def contacts(ids: list) -> pd.DataFrame:
    return pd.DataFrame({"contact_id": range(len(ids)), "agent_id": ids})


def by_issue(result) -> dict:
    return {(f["label"], f["issue"]): f for f in result.raw_findings["referential_integrity"]}


# ── Key normalisation and full parent reads ─────────────────────────────────


def test_key_text():
    s = pd.Series([" A1 ", "1001.0", 1001.0, 7, "", None, np.nan, "x\x00y", "-3.00", "1.5"], dtype=object)
    assert key_text(s).tolist() == ["A1", "1001", "1001", "7", pd.NA, pd.NA, pd.NA, "x\\x00y", "-3", "1.5"]


def test_load_columns_reads_every_row(tmp_path):
    path = tmp_path / "p.csv"
    pd.DataFrame({"ID": range(250), "other": "x"}).to_csv(path, index=False)
    config = {"sampling": {"sample_rows": 10, "chunk_size": 64}}
    out = load_columns(path, ["id"], config)                        # case-insensitive
    assert list(out.columns) == ["ID"] and len(out) == 250 and out["ID"].iloc[-1] == "249"
    with pytest.raises(SamplingError, match="column 'nope' is not in the CSV"):
        load_columns(path, ["nope"], config)
    empty = tmp_path / "e.csv"
    empty.write_text("ID,other\n", encoding="utf-8")
    assert load_columns(empty, ["ID"], config).empty


# ── Orphans, nulls, cardinality ─────────────────────────────────────────────


def test_orphans(env):
    setup(env, AGENTS, [rel()])
    result = run(ReferentialIntegrityTask(), env, contacts(["A1", "A9", "A9", "A2", "A8", "A1"]))
    f = by_issue(result)[("contact_agent", "orphan_key")]
    assert (f["violation_count"], f["denominator"]) == (3, 6)
    assert f["violation_rate"] == f["observed_value"] == 0.5
    assert f["sample_counts"] == [{"key": "A9", "rows": 2}, {"key": "A8", "rows": 1}]
    assert f["relationship"] == "primary.agent_id → agents.agent_id"
    [summary] = result.raw_findings["relationships"]
    assert (summary["orphan_rows"], summary["orphan_keys"], summary["parent_rows"]) == (3, 2, 5)
    assert result.findings["relationships_with_orphans"] == 1
    text = report_text(result)
    assert "| **contact_agent** | Child key values with no matching parent row | 3 | 50.0% | `A9` (2), `A8` (1) |" in text


def test_clean_relationship(env):
    setup(env, AGENTS, [rel()])
    result = run(ReferentialIntegrityTask(), env, contacts(["A1", "A2", "A5"]))
    assert result.raw_findings["referential_integrity"] == []
    assert result.findings["relationships_checked"] == 1
    assert "_Every checked relationship holds._" in report_text(result)


def test_parent_is_read_in_full_not_sampled(env):
    """With a sampled parent, keys outside its sample would look like orphans."""
    parent = pd.DataFrame({"agent_id": [f"A{i}" for i in range(500)]})
    setup(env, parent, [rel()])
    env["config"]["sampling"] = {"sample_rows": 20}
    result = run(ReferentialIntegrityTask(), env, contacts([f"A{i}" for i in range(0, 500, 25)]))
    assert result.raw_findings["referential_integrity"] == []
    assert result.raw_findings["relationships"][0]["parent_rows"] == 500


def test_float_keys_match_integer_keys(env):
    """A key column with blanks is read as float: 1001.0 must match 1001."""
    setup(env, pd.DataFrame({"agent_id": [1001, 1002]}), [rel(optional=True)])
    df = pd.DataFrame({"agent_id": [1001.0, np.nan, 1002.0, 1003.0]})
    [f] = run(ReferentialIntegrityTask(), env, df).raw_findings["referential_integrity"]
    assert f["sample_values"] == ["1003"]


def test_null_foreign_keys_required_or_optional(env):
    setup(env, AGENTS, [rel()])
    df = contacts(["A1", None, "", "A2"])
    f = by_issue(run(ReferentialIntegrityTask(), env, df))[("contact_agent", "null_foreign_key")]
    assert (f["violation_count"], f["violation_rate"]) == (2, 0.5)
    setup(env, AGENTS, [rel(optional=True)])
    result = run(ReferentialIntegrityTask(), env, df)
    assert result.raw_findings["referential_integrity"] == []
    assert result.raw_findings["relationships"][0]["child_null_keys"] == 2
    assert "many_to_one (optional)" in report_text(result)


def test_parent_key_not_unique(env):
    parent = pd.concat([AGENTS, AGENTS.iloc[[1, 1, 3]]], ignore_index=True)    # A2 ×3, A4 ×2
    setup(env, parent, [rel()])
    f = by_issue(run(ReferentialIntegrityTask(), env, contacts(["A1"])))[("contact_agent", "parent_key_not_unique")]
    assert (f["violation_count"], f["denominator"]) == (2, 5)
    assert f["sample_counts"] == [{"key": "A2", "rows": 3}, {"key": "A4", "rows": 2}]


def test_one_to_one_flags_repeated_child_keys(env):
    setup(env, AGENTS, [rel(cardinality="one_to_one")])
    result = run(ReferentialIntegrityTask(), env, contacts(["A1", "A1", "A2", "A3", "A3", "A3"]))
    f = by_issue(result)[("contact_agent", "child_key_not_unique")]
    assert (f["violation_count"], f["denominator"]) == (2, 3)
    assert result.findings["relationships_with_cardinality_issues"] == 1
    setup(env, AGENTS, [rel(cardinality="many_to_one")])
    assert run(ReferentialIntegrityTask(), env, contacts(["A1", "A1"])).raw_findings["referential_integrity"] == []


def test_composite_keys_and_case_insensitive_columns(env):
    parent = pd.DataFrame({"Region": ["N", "N", "S"], "Code": ["1", "2", "1"]})
    setup(env, parent, [{"label": "region_code", "child_columns": ["region", "code"], "parent": "agents",
                         "parent_columns": ["REGION", "CODE"]}])
    df = pd.DataFrame({"region": ["N", "S", "S", None], "code": [2, 1, 2, 1]})
    result = run(ReferentialIntegrityTask(), env, df)
    issues = by_issue(result)
    assert issues[("region_code", "orphan_key")]["sample_values"] == ["S / 2"]
    assert issues[("region_code", "null_foreign_key")]["violation_count"] == 1


def test_child_can_be_another_dataset(env):
    orders = pd.DataFrame({"order_id": [1, 2, 3], "customer": ["c1", "c9", "c2"]})
    customers = pd.DataFrame({"customer": ["c1", "c2"]})
    orders_path, customers_path = env["tmp"] / "orders.csv", env["tmp"] / "customers.csv"
    orders.to_csv(orders_path, index=False)
    customers.to_csv(customers_path, index=False)
    env["config"]["datasets"] = {"orders": {"csv_path": str(orders_path)},
                                 "customers": {"csv_path": str(customers_path)}}
    env["config"]["referential_integrity"] = {**env["config"]["missing_values"], "relationships": [
        {"label": "order_customer", "child": "orders", "child_columns": ["customer"],
         "parent": "customers"}]}                      # parent_columns default to child_columns
    # Without ctx.frames the task samples the child itself; with them it uses them.
    [f] = run(ReferentialIntegrityTask(), env, contacts(["A1"])).raw_findings["referential_integrity"]
    assert f["sample_values"] == ["c9"]
    ctx = RunContext(base_dir=env["tmp"], config=env["config"], sample_df=contacts(["A1"]),
                     frames={"orders": orders.iloc[[0, 2]]})
    with contextlib.redirect_stdout(io.StringIO()):
        assert ReferentialIntegrityTask().run(ctx).raw_findings["referential_integrity"] == []


@pytest.mark.parametrize("rule, reason", [
    (rel(parent="nowhere"), "contact_agent (dataset 'nowhere' is not declared under datasets)"),
    (rel(child="nowhere"), "contact_agent (dataset 'nowhere' is not declared under datasets)"),
    ({**rel(), "parent": None}, "contact_agent (no parent dataset)"),
    (rel(cardinality="many_to_many"), "contact_agent (cardinality must be one of many_to_one, one_to_one, got 'many_to_many')"),
    (rel(parent_columns=["agent_id", "team"]), "contact_agent (child_columns and parent_columns must list the same number of columns)"),
    (rel(child_columns=[]), "contact_agent (child_columns and parent_columns must list the same number of columns)"),
    (rel(child_columns=["agent"], parent_columns=["agent_id"]), "contact_agent (child column not in primary: agent)"),
    (rel(parent_columns=["agent"]), "contact_agent (parent agents: column 'agent' is not in the CSV)"),
])
def test_unusable_relationships_are_skipped(env, rule, reason):
    setup(env, AGENTS, [rule])
    result = run(ReferentialIntegrityTask(), env, contacts(["A9"]))
    assert result.raw_findings["referential_integrity"] == []
    assert result.findings["relationships_checked"] == 0
    assert f"- {reason}" in report_text(result)


def test_missing_parent_file_is_skipped(env):
    setup(env, AGENTS, [rel()])
    env["config"]["datasets"]["agents"]["csv_path"] = str(env["tmp"] / "gone.csv")
    text = report_text(run(ReferentialIntegrityTask(), env, contacts(["A1"])))
    assert "- contact_agent (dataset 'agents': file not found: " in text


def test_no_relationships_configured(env):
    env["config"]["referential_integrity"] = {**env["config"]["missing_values"]}
    result = run(ReferentialIntegrityTask(), env, contacts(["A1"]))
    assert result.findings["relationships_checked"] == 0
    assert "_No relationships configured" in report_text(result)


def test_min_violation_rate(env):
    setup(env, AGENTS, [rel()], min_violation_rate=0.25)
    df = contacts(["A1", "A2", "A3", "A9"])                        # 25% orphans
    assert by_issue(run(ReferentialIntegrityTask(), env, df))[("contact_agent", "orphan_key")]
    setup(env, AGENTS, [rel()], min_violation_rate=0.26)
    assert run(ReferentialIntegrityTask(), env, df).raw_findings["referential_integrity"] == []


# ── Suppression, review, dashboard, trends ──────────────────────────────────


def test_suppression_and_resurfacing(env):
    setup(env, AGENTS, [rel()])
    accept(env, "contact_agent", "orphan_key", 0.25)
    result = run(ReferentialIntegrityTask(), env, contacts(["A1", "A2", "A3", "A9"]))
    assert result.raw_findings["suppressed"] == [{"label": "contact_agent", "issue_type": "orphan_key"}]
    worse = by_issue(run(ReferentialIntegrityTask(), env, contacts(["A1", "A9", "A9", "A8"])))
    assert worse[("contact_agent", "orphan_key")]["previously_accepted"]["status"] == "worse"


def test_review_queue_card_and_trends(env):
    setup(env, AGENTS, [rel()])
    result = run(ReferentialIntegrityTask(), env, contacts(["A1", "A9", None]))
    queue = build_review_queue({"task_results": {"referential_integrity": result.raw_findings}})
    assert {(i.column, i.issue_type) for i in queue} == {("contact_agent", "orphan_key"),
                                                        ("contact_agent", "null_foreign_key")}
    orphan = next(i for i in queue if i.issue_type == "orphan_key")
    assert "primary.agent_id → agents.agent_id: child key values with no matching parent row — 1 (50.0%); e.g. A9" in orphan.detail
    metrics, status = _card_metrics("referential_integrity", result.findings, True)
    assert metrics == [("relationships", 1), ("with orphans", 1), ("cardinality", 0), ("null keys", 1)]
    assert status == "warn"
    assert _card_metrics("referential_integrity", {"relationships_checked": 2}, True) == (
        [("relationships", 2), ("with orphans", 0), ("cardinality", 0)], "ok")
    record = {"tasks": {"referential_integrity": {"summary": {}, "findings": result.raw_findings}}}
    assert metrics_of(record)["referential_integrity.orphan_rate[contact_agent]"] == 0.5
    assert "referential_integrity.orphan_key[contact_agent]" in findings_of(record)


# ── Through the runner ──────────────────────────────────────────────────────


def cli(env, **extra) -> tuple[int, str, str]:
    contacts(["A1", "A9"]).to_csv(env["csv_path"], index=False)
    config = {**env["config"], "review": {"mode": "off"}, **extra}
    path = env["tmp"] / "agent_config.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = run_agent(["--config", str(path)])
    return code, out.getvalue(), err.getvalue()


def test_runner_loads_declared_datasets(env):
    setup(env, AGENTS, [rel()])
    code, out, _ = cli(env)
    assert code == 0
    assert "Dataset agents: all 5 rows" in out
    assert "relationships_with_orphans': 1" in out


@pytest.mark.parametrize("datasets, message", [
    ({"primary": {"csv_path": "x.csv"}}, "datasets.primary needs a csv_path ('primary' is reserved"),
    ({"agents": {}}, "datasets.agents needs a csv_path"),
    ({"agents": {"csv_path": "missing.csv"}}, "CSV not found for datasets.agents:"),
])
def test_runner_rejects_bad_datasets(env, datasets, message):
    code, _, err = cli(env, datasets=datasets)
    assert code == 1 and message in err
