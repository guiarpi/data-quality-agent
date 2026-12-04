from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import pandas as pd
import yaml

from agent.report.html_report import render_html_report
from agent.report.json_report import build_run_record, run_record_path, write_run_record
from agent.report.trend_chart import render_trends_html
from agent.report.trends import append_to_reports, compare, load_history, trends_config
from agent.review.file_review import apply_pending, kb_resolver, write_pending
from agent.review.reviewer import build_review_queue, run_review
from agent.fullscan import FullScanError, load_data
from agent.sampling import SamplingError
from agent.tasks.base_task import RunContext, TaskResult
from agent.tasks.data_dictionary import DataDictionaryTask
from agent.tasks.data_types import DataTypesTask
from agent.tasks.impossible_values import ImpossibleValuesTask
from agent.tasks.invalid_entries import InvalidEntriesTask
from agent.tasks.missing_values import MissingValuesTask
from agent.tasks.outliers import OutliersTask
from agent.tasks.categorical_cleaning import CategoricalCleaningTask
from agent.tasks.duplicate_rows import DuplicateRowsTask
from agent.tasks.referential_integrity import ReferentialIntegrityTask

TaskFactory = Callable[[], object]

TASK_FACTORIES: dict[str, TaskFactory] = {
    "data_dictionary": DataDictionaryTask,
    "missing_values": MissingValuesTask,
    "data_types": DataTypesTask,
    "impossible_values": ImpossibleValuesTask,
    "invalid_entries": InvalidEntriesTask,
    "outliers": OutliersTask,
    "categorical_cleaning": CategoricalCleaningTask,
    "duplicate_rows": DuplicateRowsTask,
    "referential_integrity": ReferentialIntegrityTask,
}


def _default_base_dir() -> Path:
    return Path(__file__).resolve().parent.parent


def _load_config(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _prompt_task_selection(available: list[str]) -> list[str]:
    """Prompt user to choose tasks in interactive terminals.

    Accepted inputs:
      - empty or "all"                -> all tasks
      - "missing_values,data_dictionary" -> include only listed tasks
      - "-data_dictionary"            -> exclude from all tasks
    """
    if not sys.stdin.isatty():
        return available

    print("\n" + "=" * 60)
    print("TASK SELECTION")
    print("=" * 60)
    print("Available tasks:")
    for name in available:
        print(f"  - {name}")
    print()
    print("Choose tasks to run:")
    print("  - Press Enter for all tasks")
    print("  - Type comma-separated task names to include")
    print("  - Type exclusions with '-' prefix (example: -data_dictionary)")
    print()

    while True:
        raw = input("Tasks to run [all]: ").strip()
        if raw == "" or raw.casefold() == "all":
            return available

        tokens = [t.strip() for t in raw.split(",") if t.strip()]
        if not tokens:
            return available

        if all(t.startswith("-") for t in tokens):
            excluded = {t[1:] for t in tokens}
            unknown = sorted(n for n in excluded if n not in available)
            if unknown:
                print(f"Unknown task(s): {', '.join(unknown)}")
                continue
            selected = [name for name in available if name not in excluded]
            if not selected:
                print("Selection excludes all tasks. Please select at least one task.")
                continue
            return selected

        if any(t.startswith("-") for t in tokens):
            print("Use either include list or exclude list, not both.")
            continue

        unknown = sorted(n for n in tokens if n not in available)
        if unknown:
            print(f"Unknown task(s): {', '.join(unknown)}")
            continue
        # Deduplicate while preserving order.
        selected: list[str] = []
        for token in tokens:
            if token not in selected:
                selected.append(token)
        return selected


def _run_reports_dir(task_results: list[tuple[str, TaskResult]], config: dict,
                     base_dir: Path) -> Path:
    """Where run-level outputs go: next to the first task report, else the
    data_dictionary reports_dir."""
    for _, result in task_results:
        if result.report_path:
            return result.report_path.parent
    dd_cfg = config.get("data_dictionary", {})
    reports_dir = (base_dir / dd_cfg.get("reports_dir", "outputs/reports")).resolve()
    reports_dir.mkdir(parents=True, exist_ok=True)
    return reports_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Data quality agent runner")
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to agent_config.yaml (default: <package>/../config/agent_config.yaml)",
    )
    parser.add_argument(
        "--backend",
        choices=["pandas", "duckdb"],
        default=None,
        help="override execution.backend: pandas checks the sample, duckdb every row of the file",
    )
    args = parser.parse_args(argv)

    base_dir = _default_base_dir()
    config_path = args.config or (base_dir / "config" / "agent_config.yaml")
    if not config_path.is_file():
        print(f"Config not found: {config_path}", file=sys.stderr)
        return 1

    config = _load_config(config_path)
    if args.backend:
        config["execution"] = {**(config.get("execution") or {}), "backend": args.backend}

    available_tasks = list(TASK_FACTORIES.keys())
    selected_task_names = _prompt_task_selection(available_tasks)
    if not selected_task_names:
        print("No tasks selected. Exiting.")
        return 0

    dd_cfg = config.get("data_dictionary", {})

    if "csv_path" not in dd_cfg:
        print(
            "Config error: 'data_dictionary.csv_path' is not set.\n"
            f"  Add it to {config_path} and point it at your CSV file.",
            file=sys.stderr,
        )
        return 1

    csv_path = (base_dir / dd_cfg["csv_path"]).resolve()
    if not csv_path.is_file():
        print(
            f"CSV not found: {csv_path}\n"
            f"  Check 'data_dictionary.csv_path' in {config_path}.\n"
            f"  Relative paths are resolved against {base_dir}.",
            file=sys.stderr,
        )
        return 1

    dict_path_cfg = dd_cfg.get("dictionary_path")
    if dict_path_cfg:
        dict_path = (base_dir / dict_path_cfg).resolve()
        if not dict_path.is_file():
            print(
                f"Data dictionary not found: {dict_path}\n"
                f"  Check 'data_dictionary.dictionary_path' in {config_path}.\n"
                f"  Relative paths are resolved against {base_dir}.",
                file=sys.stderr,
            )
            return 1

    try:
        sample_df, sample_info, note = load_data(csv_path, config)
    except (SamplingError, FullScanError) as exc:
        print(f"Config error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(
            f"Failed to read CSV: {csv_path}\n  {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1

    if sample_df.empty:
        print(f"CSV contains no data rows: {csv_path}", file=sys.stderr)
        return 1

    if note:
        print(f"WARNING: {note}", file=sys.stderr)
    print(f"Sample: {sample_info.describe()}")

    # ── Other datasets (referential integrity, backlog P2.4) ─────────────────
    frames: dict[str, pd.DataFrame] = {}
    for name, entry in (config.get("datasets") or {}).items():
        if name == "primary" or not isinstance(entry, dict) or not entry.get("csv_path"):
            print(f"Config error: datasets.{name} needs a csv_path ('primary' is reserved "
                  "for data_dictionary.csv_path)", file=sys.stderr)
            return 1
        path = (base_dir / entry["csv_path"]).resolve()
        if not path.is_file():
            print(f"CSV not found for datasets.{name}: {path}", file=sys.stderr)
            return 1
        try:
            frames[name], info, _ = load_data(path, config)
        except Exception as exc:
            print(f"Failed to read datasets.{name}: {path}\n  {type(exc).__name__}: {exc}",
                  file=sys.stderr)
            return 1
        print(f"Dataset {name}: {info.describe()}")

    # ── Review mode ─────────────────────────────────────────────────────────
    review_cfg = config.get("review") or {}
    review_mode = review_cfg.get("mode", "terminal")
    if review_mode not in ("terminal", "file", "off"):
        print(f"Config error: review.mode must be terminal, file or off, got {review_mode!r}",
              file=sys.stderr)
        return 1
    # Default: next to the knowledge base, e.g. knowledge/pending_review.yaml.
    default_pending = Path(dd_cfg.get("knowledge_base_path", "knowledge/learnings.json")).parent / "pending_review.yaml"
    pending_path = (base_dir / review_cfg.get("pending_path", str(default_pending))).resolve()
    if review_mode == "file" and pending_path.is_file():
        applied = apply_pending(pending_path, kb_resolver(config, base_dir))
        print(f"[review] Applied {len(applied.applied)} decision(s) from {pending_path}; "
              f"{applied.remaining} still pending")
        for problem in applied.invalid:
            print(f"[review] Not applied — {problem}", file=sys.stderr)
    ctx = RunContext(base_dir=base_dir, config=config, sample_df=sample_df, sampling=sample_info,
                     frames=frames)

    task_raw_findings: dict[str, dict] = {}
    task_results_ordered: list[tuple[str, TaskResult]] = []

    for task_name in selected_task_names:
        print("\n" + "=" * 60)
        print(f"RUNNING TASK: {task_name}")
        print("=" * 60)

        task = TASK_FACTORIES[task_name]()
        result = task.run(ctx)
        if not result.ok:
            print(f"[{task_name}] {result.message}", file=sys.stderr)
            return 1

        print(f"[{task_name}] {result.message}")
        if result.report_path:
            print(f"[{task_name}] Report: {result.report_path}")
        if result.findings:
            print(f"[{task_name}] Findings: {result.findings}")

        print("=" * 60)
        print(f"COMPLETED TASK: {task_name}")
        print("=" * 60)

        task_raw_findings[task_name] = result.raw_findings
        task_results_ordered.append((task_name, result))

    # ── Run outputs: HTML dashboard and JSON run record ─────────────────────
    run_at = datetime.now(timezone.utc)
    stamp = run_at.strftime("%Y%m%d_%H%M%S")
    reports_dir = _run_reports_dir(task_results_ordered, config, base_dir)

    record = build_run_record(
        task_results=task_results_ordered,
        config=config,
        sample_info=sample_info,
        run_at=run_at,
        csv_path=csv_path,
        config_path=config_path.resolve(),
    )

    # ── Trends: compare with the previous run of the same CSV ───────────────
    trend_cfg = trends_config(config)
    history: list[dict] = []
    if trend_cfg["enabled"] and task_results_ordered:
        history = load_history(reports_dir, record["csv_path"], int(trend_cfg["history"]))
        record["trends"] = compare(record, history[-1] if history else None, trend_cfg)
        append_to_reports(record["trends"], task_results_ordered)
        tr = record["trends"]
        if tr["previous_run_at"] is None:
            print("\n[trends] No earlier run of this CSV to compare with.")
        else:
            print(f"\n[trends] Since {tr['previous_run_at']}: {len(tr['changes'])} metric(s) changed, "
                  f"{tr['alerts']} alert(s), {len(tr['new_findings'])} new and "
                  f"{len(tr['resolved_findings'])} resolved finding(s)")

    html_cfg = config.get("html_report", {})
    if html_cfg.get("enabled", True) and task_results_ordered:
        html_path = reports_dir / f"data_quality_dashboard_{stamp}.html"
        html_path.write_text(
            render_html_report(
                task_results=task_results_ordered,
                config=config,
                base_dir=base_dir,
                timestamp=run_at.strftime("%Y-%m-%d %H:%M UTC"),
                sample_description=sample_info.describe(),
                trends_html=render_trends_html(record, history, trend_cfg)
                if "trends" in record else "",
            ),
            encoding="utf-8",
        )
        print(f"\n[html_report] Dashboard: {html_path}")

    json_cfg = config.get("json_output") or {}
    if json_cfg.get("enabled", True) and task_results_ordered:
        json_path = write_run_record(run_record_path(reports_dir, stamp), record)
        print(f"[json_output] Run record: {json_path}")

    if task_raw_findings and review_mode != "off":
        payload = {
            "task_order": selected_task_names,
            "task_results": task_raw_findings,
            "config": config,
        }
        if review_mode == "file":
            written = write_pending(pending_path, build_review_queue(payload),
                                    kb_resolver(config, base_dir))
            print(f"\n[review] {written} finding(s) awaiting a decision in {pending_path}")
        else:
            run_review(payload)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
