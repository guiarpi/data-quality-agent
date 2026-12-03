"""Machine-readable run record (backlog P2.1).

Each run writes `data_quality_run_YYYYMMDD_HHMMSS.json` next to the HTML
dashboard, so tools that consume findings (the quality gate, the recall check,
trend tracking, a BI feed) read exact values instead of parsing Markdown.

Schema (version 1):
{
  "schema_version": 1,
  "run_at": "2026-12-02T12:00:00+00:00",          # UTC, ISO 8601
  "config_path": "...", "config_hash": "<sha256 of the config>",
  "csv_path": "...",
  "sampling": {"method", "seed", "sample_rows", "rows_sampled", "rows_in_file",
               "stratify_by", "stratify_unit", "strata", "description"},
  "task_order": ["data_dictionary", ...],
  "tasks": {
    "<task>": {
      "ok": true, "message": "...", "report_path": "..." | null,
      "summary": {...},          # TaskResult.findings: the report's summary counts
      "suppressed": 0,           # findings hidden by prior learnings
      "resurfaced": 0,           # previously accepted, now worse
      "findings": {...}          # TaskResult.raw_findings, unchanged in shape
    }
  }
}

Values are converted to strict JSON: numpy scalars become numbers, timestamps
ISO strings, NaN / NaT / pd.NA null, and +/-infinity the strings "Infinity" /
"-Infinity" (JSON has no infinity). Anything else unknown becomes its str().
Bump SCHEMA_VERSION when a field is renamed or removed; adding one is fine.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import json
import math
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

if TYPE_CHECKING:
    from agent.sampling import SampleInfo
    from agent.tasks.base_task import TaskResult

SCHEMA_VERSION = 1
FILE_PREFIX = "data_quality_run_"


def to_jsonable(value: Any) -> Any:
    """Convert `value` recursively into something json.dumps accepts with
    allow_nan=False."""
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        f = float(value)
        if math.isnan(f):
            return None
        if math.isinf(f):
            return "Infinity" if f > 0 else "-Infinity"
        return f
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        items = sorted(value, key=str) if isinstance(value, (set, frozenset)) else value
        return [to_jsonable(v) for v in items]
    if isinstance(value, np.ndarray):
        return [to_jsonable(v) for v in value.tolist()]
    if isinstance(value, pd.Series):
        return [to_jsonable(v) for v in value.tolist()]
    if value is pd.NaT or value is pd.NA:
        return None
    if isinstance(value, (pd.Timestamp, dt.datetime, dt.date)):
        return value.isoformat()
    if isinstance(value, (pd.Timedelta, dt.timedelta)):
        return str(value)
    if isinstance(value, Path):
        return str(value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return to_jsonable(dataclasses.asdict(value))
    return str(value)


def config_hash(config: dict[str, Any]) -> str:
    """Stable fingerprint of the configuration: two runs with the same hash
    used the same settings (key order does not matter)."""
    canonical = json.dumps(to_jsonable(config), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _summary_count(summary: dict[str, Any], prefix: str) -> int:
    """Tasks name their counts slightly differently, e.g.
    'suppressed_by_learnings' or 'suppressed_by_learnings_count'."""
    return sum(int(v) for k, v in summary.items() if k.startswith(prefix) and isinstance(v, (int, np.integer)))


def build_run_record(
    *,
    task_results: list[tuple[str, "TaskResult"]],
    config: dict[str, Any],
    sample_info: "SampleInfo | None",
    run_at: dt.datetime,
    csv_path: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    sampling = None
    if sample_info is not None:
        sampling = {**sample_info.as_dict(), "description": sample_info.describe()}
    tasks = {}
    for name, result in task_results:
        summary = result.findings or {}
        tasks[name] = {
            "ok": result.ok,
            "message": result.message,
            "report_path": result.report_path,
            "summary": summary,
            "suppressed": _summary_count(summary, "suppressed"),
            "resurfaced": _summary_count(summary, "resurfaced"),
            "findings": result.raw_findings or {},
        }
    record = {
        "schema_version": SCHEMA_VERSION,
        "run_at": run_at.astimezone(dt.timezone.utc).isoformat(timespec="seconds"),
        "config_path": config_path,
        "config_hash": config_hash(config),
        "csv_path": csv_path,
        "sampling": sampling,
        "task_order": [name for name, _ in task_results],
        "tasks": tasks,
    }
    return to_jsonable(record)


def write_run_record(path: Path, record: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
                    encoding="utf-8")
    return path


def run_record_path(reports_dir: Path, stamp: str) -> Path:
    """A new file for this run. Two runs in the same second (CI runs the agent
    twice, once per backend) get _2, _3 ...; the names still sort oldest first."""
    path = reports_dir / f"{FILE_PREFIX}{stamp}.json"
    n = 2
    while path.exists():
        path = reports_dir / f"{FILE_PREFIX}{stamp}_{n}.json"
        n += 1
    return path


def latest_run_record(reports_dir: Path) -> Path | None:
    """The newest run record in `reports_dir` (file names sort by time)."""
    candidates = sorted(reports_dir.glob(f"{FILE_PREFIX}*.json"))
    return candidates[-1] if candidates else None


class RunRecordError(ValueError):
    """The file is not a run record this code can read."""


def load_run_record(path: Path) -> dict[str, Any]:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RunRecordError(f"cannot read run record {path}: {exc}") from exc
    if not isinstance(record, dict) or record.get("schema_version") != SCHEMA_VERSION:
        version = record.get("schema_version") if isinstance(record, dict) else None
        raise RunRecordError(f"{path}: schema_version {version!r}, expected {SCHEMA_VERSION}")
    return record
