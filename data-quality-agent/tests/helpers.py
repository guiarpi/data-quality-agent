"""Helpers shared by test modules (fixtures live in conftest.py)."""
from __future__ import annotations

import contextlib
import io
from pathlib import Path
from typing import Any

import pandas as pd

from agent.tasks.base_task import RunContext, TaskResult
from knowledge.knowledge_base import KnowledgeBase


def run(task, env: dict[str, Any], df: pd.DataFrame) -> TaskResult:
    df.to_csv(env["csv_path"], index=False)  # data_dictionary reads the CSV itself
    ctx = RunContext(base_dir=env["tmp"], config=env["config"], sample_df=df)
    with contextlib.redirect_stdout(io.StringIO()):
        result = task.run(ctx)
    assert result.ok, result.message
    return result


def accept(env: dict[str, Any], column: str, issue_type: str, observed: float) -> None:
    KnowledgeBase.from_config(env["kb_path"], env["config"]).add_learning(
        column_name=column, issue_type=issue_type, expected_type="—",
        detail="accepted in test", resolution="false_positive", observed_value=observed,
    )


def report_text(result: TaskResult) -> str:
    return Path(result.report_path).read_text(encoding="utf-8")


def run_all(env: dict[str, Any], csv_path: Path, dict_path: Path,
            rules: dict[str, list] | None = None, **sampling: Any) -> dict[str, TaskResult]:
    """Run all seven tasks the way the runner does: sample the CSV through
    load_sample, then pass the same frame to every task."""
    from agent.runner import TASK_FACTORIES
    from agent.sampling import load_sample

    config = {**env["config"]}
    config["data_dictionary"] = {**config["data_dictionary"],
                                 "csv_path": str(csv_path), "dictionary_path": str(dict_path)}
    for section, section_rules in (rules or {}).items():
        config[section] = {**config[section], "rules": section_rules}
    config["impossible_values"].setdefault("rules", [])
    config["sampling"] = {"method": "random", "seed": 42, **sampling}
    df, info = load_sample(csv_path, config)
    ctx = RunContext(base_dir=env["tmp"], config=config, sample_df=df, sampling=info)
    results = {}
    for name, factory in TASK_FACTORIES.items():
        with contextlib.redirect_stdout(io.StringIO()):
            results[name] = factory().run(ctx)
        assert results[name].ok, f"{name}: {results[name].message}"
    return results
