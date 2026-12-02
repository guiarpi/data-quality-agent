"""Trend tracking across runs (backlog P2.2).

Each run is compared with the previous run record of the same CSV
(`data_quality_run_*.json` in the reports folder, see json_report.py):

  changes        metrics present in both runs whose value moved, e.g. the
                 null rate of one column or a rule's violation rate
  alerts         changes large enough to flag: relative change at or above
                 `trends.relative_threshold` (default 50%) and absolute change
                 at or above `trends.min_absolute_change` (1 point for rates,
                 1 for counts), so tiny rates moving 0.1% → 0.2% stay quiet
  new / resolved findings flagged now but not last time, and the reverse
                 (a finding whose column left the CSV is not "resolved")
  columns         columns that appeared in or disappeared from the CSV
  type changes    columns whose detected semantic type changed

The result is stored in the run record under "trends", appended to each
task's Markdown report as "Changes since last run", and charted in the HTML
dashboard over the last `trends.history` runs. `ci/quality_gate.py
--max-trend-alerts N` can fail a run on it.

Metric keys look like "missing_values.null_rate[AGENT_ID]": task, metric,
and the column or rule it is about.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent.report.json_report import FILE_PREFIX, RunRecordError, load_run_record

log = logging.getLogger(__name__)

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "history": 10,
    "relative_threshold": 0.5,
    "min_absolute_change": {"rate": 0.01, "count": 1},
}

_EPS = 1e-12


def trends_config(config: dict[str, Any]) -> dict[str, Any]:
    cfg = {**DEFAULTS, **(config.get("trends") or {})}
    cfg["min_absolute_change"] = {**DEFAULTS["min_absolute_change"], **(cfg.get("min_absolute_change") or {})}
    return cfg


# ── Reading history ─────────────────────────────────────────────────────────


def load_history(reports_dir: Path, csv_path: str | None, limit: int) -> list[dict[str, Any]]:
    """The newest `limit` readable run records of the same CSV, oldest first.

    Ordered by run time, then file name: run_at has one-second resolution, so
    two runs in the same second are told apart by their file names."""
    records: list[tuple[str, str, dict[str, Any]]] = []
    for path in sorted(reports_dir.glob(f"{FILE_PREFIX}*.json"), reverse=True):
        if len(records) >= limit:
            break
        try:
            record = load_run_record(path)
        except RunRecordError as exc:
            log.warning("trends: skipping %s", exc)
            continue
        if csv_path is not None and record.get("csv_path") != csv_path:
            continue
        records.append((record.get("run_at") or "", path.name, record))
    return [r for _, _, r in sorted(records, key=lambda x: (x[0], x[1]))]


# ── Metrics and findings of one run ─────────────────────────────────────────


def _key(task: str, metric: str, subject: str | None = None) -> str:
    return f"{task}.{metric}" + (f"[{subject}]" if subject is not None else "")


def kind_of(key: str) -> str:
    """'rate' (a fraction 0–1) or 'count'."""
    metric = key.split("[", 1)[0].rsplit(".", 1)[-1]
    return "rate" if metric.endswith("rate") else "count"


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def metrics_of(record: dict[str, Any]) -> dict[str, float]:
    """Comparable numbers from one run record."""
    out: dict[str, float] = {}

    def put(key: str, value: Any) -> None:
        number = _num(value)
        if number is not None:
            out[key] = number

    for task, data in (record.get("tasks") or {}).items():
        for name, value in (data.get("summary") or {}).items():
            put(_key(task, name), value)
        f = data.get("findings") or {}
        if task == "missing_values":
            for row in f.get("null_profile", []):
                put(_key(task, "null_rate", row.get("column")), row.get("null_rate"))
        elif task == "data_types":
            for row in f.get("profiles", []):
                put(_key(task, "distinct_values", row.get("column")), row.get("distinct_values"))
        elif task == "data_dictionary":
            for row in f.get("inconsistencies", []):
                put(_key(task, "type_check_fail_rate", row.get("column")), row.get("observed_value"))
        elif task in ("impossible_values", "invalid_entries"):
            for row in f.get(task, []):
                put(_key(task, "violation_rate", row.get("label")), row.get("violation_rate"))
        elif task == "outliers":
            for row in f.get("outliers", []):
                put(_key(task, f"{row.get('check_type')}_outlier_rate", row.get("column")),
                    row.get("violation_rate"))
        elif task == "categorical_cleaning":
            for row in f.get("categorical_findings", []):
                put(_key(task, "issue_count", row.get("column")), row.get("observed_value"))
        elif task == "duplicate_rows":
            for row in f.get("duplicate_rows", []):
                put(_key(task, "duplicate_rate", row.get("label")), row.get("violation_rate"))
        elif task == "referential_integrity":
            for row in f.get("relationships", []):
                keyed = row.get("child_rows", 0) - row.get("child_null_keys", 0)
                if keyed > 0:
                    put(_key(task, "orphan_rate", row.get("label")), row.get("orphan_rows", 0) / keyed)
                put(_key(task, "duplicated_parent_keys", row.get("label")), row.get("duplicated_parent_keys"))
    return out


def findings_of(record: dict[str, Any]) -> set[str]:
    """Identities of everything flagged in one run, e.g. 'missing_values.high_null[notes]'."""
    out: set[str] = set()
    for task, data in (record.get("tasks") or {}).items():
        f = data.get("findings") or {}
        if task == "data_dictionary":
            out |= {_key(task, "missing_definition", c) for c in f.get("missing_defs", [])}
            out |= {_key(task, "dictionary_only", c) for c in f.get("extra_dict_vars", [])}
            out |= {_key(task, "type_mismatch", r.get("column")) for r in f.get("inconsistencies", [])}
        elif task == "missing_values":
            out |= {_key(task, "always_null", c) for c in f.get("always_null", [])}
            out |= {_key(task, "high_null", r.get("column")) for r in f.get("high_null", [])}
        elif task in ("impossible_values", "invalid_entries"):
            out |= {_key(task, r.get("rule_type") or "rule", r.get("label")) for r in f.get(task, [])}
        elif task == "outliers":
            out |= {_key(task, f"{r.get('check_type')}_outlier", r.get("column")) for r in f.get("outliers", [])}
        elif task == "categorical_cleaning":
            out |= {_key(task, "categorical_issues", r.get("column")) for r in f.get("categorical_findings", [])}
        elif task == "duplicate_rows":
            out |= {_key(task, f"{r.get('check')}_duplicates", r.get("label")) for r in f.get("duplicate_rows", [])}
        elif task == "referential_integrity":
            out |= {_key(task, r.get("issue"), r.get("label")) for r in f.get("referential_integrity", [])}
    return out


def subject_of(key: str) -> str | None:
    """'missing_values.high_null[notes]' → 'notes'."""
    return key.split("[", 1)[1][:-1] if "[" in key else None


def columns_of(record: dict[str, Any]) -> list[str] | None:
    tasks = record.get("tasks") or {}
    cols = ((tasks.get("data_dictionary") or {}).get("findings") or {}).get("csv_columns")
    if cols is None:
        profile = ((tasks.get("missing_values") or {}).get("findings") or {}).get("null_profile")
        cols = [r.get("column") for r in profile] if profile is not None else None
    if cols is None:
        profiles = ((tasks.get("data_types") or {}).get("findings") or {}).get("profiles")
        cols = [r.get("column") for r in profiles] if profiles is not None else None
    return cols


def semantic_types_of(record: dict[str, Any]) -> dict[str, str]:
    profiles = (((record.get("tasks") or {}).get("data_types") or {}).get("findings") or {}).get("profiles", [])
    return {r["column"]: r.get("semantic_type") for r in profiles if "column" in r}


# ── Comparison ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Change:
    key: str
    before: float
    after: float

    @property
    def task(self) -> str:
        return self.key.split(".", 1)[0]

    @property
    def kind(self) -> str:
        return kind_of(self.key)

    @property
    def absolute(self) -> float:
        return self.after - self.before

    @property
    def relative(self) -> float | None:
        """Change as a fraction of the earlier value; None from zero."""
        return None if abs(self.before) < _EPS else self.absolute / abs(self.before)

    def is_alert(self, cfg: dict[str, Any]) -> bool:
        if abs(self.absolute) + _EPS < float(cfg["min_absolute_change"][self.kind]):
            return False
        rel = self.relative
        return rel is None or abs(rel) + _EPS >= float(cfg["relative_threshold"])

    def as_dict(self, cfg: dict[str, Any]) -> dict[str, Any]:
        return {"key": self.key, "task": self.task, "kind": self.kind, "before": self.before,
                "after": self.after, "absolute": self.absolute, "relative": self.relative,
                "alert": self.is_alert(cfg)}


def _task_of(key: str) -> str:
    return key.split(".", 1)[0]


def compare(current: dict[str, Any], previous: dict[str, Any] | None, cfg: dict[str, Any]) -> dict[str, Any]:
    """Trends section of the run record: `current` against `previous`."""
    if previous is None:
        return {"previous_run_at": None, "changes": [], "alerts": 0, "new_findings": [],
                "resolved_findings": [], "columns_added": [], "columns_removed": [],
                "type_changes": [], "config_changed": False, "sampling_changed": False}
    before, after = metrics_of(previous), metrics_of(current)
    changes = [Change(k, before[k], after[k]) for k in sorted(before.keys() & after.keys())
               if abs(after[k] - before[k]) > _EPS]
    changes_out = [c.as_dict(cfg) for c in changes]
    found_before, found_now = findings_of(previous), findings_of(current)
    cols_before, cols_now = columns_of(previous), columns_of(current)
    added = sorted(set(cols_now) - set(cols_before)) if cols_before is not None and cols_now is not None else []
    removed = sorted(set(cols_before) - set(cols_now)) if cols_before is not None and cols_now is not None else []
    types_before, types_now = semantic_types_of(previous), semantic_types_of(current)
    type_changes = [{"column": c, "before": types_before[c], "after": types_now[c]}
                    for c in sorted(types_before.keys() & types_now.keys())
                    if types_before[c] != types_now[c]]
    sampling_keys = ("method", "seed", "sample_rows", "stratify_by", "stratify_unit")
    sampling_before = {k: (previous.get("sampling") or {}).get(k) for k in sampling_keys}
    sampling_now = {k: (current.get("sampling") or {}).get(k) for k in sampling_keys}
    return {
        "previous_run_at": previous.get("run_at"),
        "changes": changes_out,
        "alerts": sum(c["alert"] for c in changes_out),
        "new_findings": sorted(found_now - found_before),
        # A finding on a column that left the CSV is not resolved: the column is
        # reported under columns_removed instead.
        "resolved_findings": sorted(k for k in found_before - found_now if subject_of(k) not in removed),
        "columns_added": added,
        "columns_removed": removed,
        "type_changes": type_changes,
        "config_changed": previous.get("config_hash") != current.get("config_hash"),
        "sampling_changed": sampling_before != sampling_now,
    }


def series(history: list[dict[str, Any]], current: dict[str, Any], key: str) -> list[float | None]:
    """Values of one metric over `history` + `current`, oldest first (None where absent)."""
    return [metrics_of(r).get(key) for r in [*history, current]]


# ── Markdown ────────────────────────────────────────────────────────────────


def fmt_value(key: str, value: float) -> str:
    if kind_of(key) == "rate":
        return f"{value:.1%}"
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"


def fmt_change(change: dict[str, Any]) -> str:
    sign = "+" if change["absolute"] > 0 else "−"
    size = abs(change["absolute"])
    text = f"{sign}{size * 100:.1f} pts" if change["kind"] == "rate" else f"{sign}{fmt_value(change['key'], size)}"
    rel = change["relative"]
    return text + (" (new from 0)" if rel is None else f" ({'+' if rel > 0 else '−'}{abs(rel):.0%})")


def describe_key(key: str) -> str:
    """'missing_values.null_rate[AGENT_ID]' → 'null rate — `AGENT_ID`'."""
    metric = key.split(".", 1)[1]
    name, _, subject = metric.partition("[")
    label = name.replace("_", " ")
    return f"{label} — `{subject[:-1]}`" if subject else label


def _when(run_at: str | None) -> str:
    return (run_at or "?")[:16].replace("T", " ") + " UTC"


def markdown_section(trends: dict[str, Any], task: str) -> str:
    """'Changes since last run' for one task's Markdown report."""
    lines = ["", "## Changes since last run", ""]
    if trends.get("previous_run_at") is None:
        lines += ["_No earlier run of this CSV to compare with._", ""]
        return "\n".join(lines)
    notes = []
    if trends.get("config_changed"):
        notes.append("the configuration has changed since then")
    if trends.get("sampling_changed"):
        notes.append("the sampling settings have changed since then")
    lines.append(f"Compared with the run of {_when(trends['previous_run_at'])}"
                 + (f" — note: {'; '.join(notes)}." if notes else "."))
    lines.append("")

    changes = [c for c in trends.get("changes", []) if c["task"] == task]
    changes.sort(key=lambda c: (not c["alert"], c["key"]))
    new = [k for k in trends.get("new_findings", []) if _task_of(k) == task]
    resolved = [k for k in trends.get("resolved_findings", []) if _task_of(k) == task]
    extra: list[str] = []
    if task == "data_dictionary":
        if trends.get("columns_added"):
            extra.append("**Columns added to the CSV:** " + ", ".join(f"`{c}`" for c in trends["columns_added"]))
        if trends.get("columns_removed"):
            extra.append("**Columns removed from the CSV:** " + ", ".join(f"`{c}`" for c in trends["columns_removed"]))
    if task == "data_types" and trends.get("type_changes"):
        extra.append("**Detected type changed:** " + ", ".join(
            f"`{t['column']}` {t['before']} → {t['after']}" for t in trends["type_changes"]))

    if not (changes or new or resolved or extra):
        lines += ["_No changes._", ""]
        return "\n".join(lines)
    if changes:
        lines += ["| Metric | Before | Now | Change | Alert |", "| --- | ---: | ---: | ---: | :---: |"]
        for c in changes:
            lines.append(f"| {describe_key(c['key'])} | {fmt_value(c['key'], c['before'])} "
                         f"| {fmt_value(c['key'], c['after'])} | {fmt_change(c)} | {'⚠' if c['alert'] else ''} |")
        lines.append("")
    if new:
        lines += ["**New findings:** " + ", ".join(describe_key(k) for k in new), ""]
    if resolved:
        lines += ["**Resolved since last run:** " + ", ".join(describe_key(k) for k in resolved), ""]
    for line in extra:
        lines += [line, ""]
    return "\n".join(lines)


def append_to_reports(trends: dict[str, Any], task_results: list[tuple[str, Any]]) -> None:
    for task, result in task_results:
        path = getattr(result, "report_path", None)
        if path and Path(path).is_file():
            with Path(path).open("a", encoding="utf-8") as fh:
                fh.write(markdown_section(trends, task))
