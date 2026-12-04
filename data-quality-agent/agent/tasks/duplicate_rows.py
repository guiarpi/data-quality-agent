"""Duplicate rows (backlog P2.3).

Every other task works column by column, so none can see a row recorded twice.
Three checks, each configured under `duplicate_rows:`:

  exact    rows identical to an earlier row across all compared columns
  near     rows identical after normalising each value (case, edge and
           repeated spaces, punctuation) but not exactly identical, e.g.
           "Main St." / "MAIN ST" — the same record typed twice
  keys     rows sharing the values of configured key columns (the same
           entity recorded twice with differing details); optionally only
           rows whose `time_column` values are close: sorted by time, each
           row joins the group when it is within `within_seconds` of the
           previous one, e.g. a request submitted again within a minute

`ignore_columns` are left out of the exact and near comparisons: a surrogate
ID or load timestamp makes every row unique and would hide real duplicates.

Counts are "extra" rows: a group of 3 identical rows is 1 group and 2
duplicate rows. The rate is extra rows / rows in the sample. Each finding
lists sample groups with the columns whose values differ inside the group.

Rows are compared a column at a time (`_row_ids`), and only the rows inside
duplicate groups are ever loaded whole, so the same code checks a sample or,
with the DuckDB backend, every row of a file larger than memory.

Suppression is keyed on the check's label ("exact", "near" or the key rule's
label) and measured by the rate, so an accepted level comes back when the
duplicate rate grows beyond tolerance.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from agent.fullscan import FullFrame
from agent.sampling import describe_sample, load_sample
from agent.tasks.base_task import BaseTask, RunContext, TaskResult, skipped_section
from agent.tasks.dtypes import to_utc_datetime
from knowledge.knowledge_base import (
    KnowledgeBase, RESURFACED_LABEL, count_resurfaced, finding_annotation,
)

ISSUE_TYPES = {"exact": "exact_duplicate", "near": "near_duplicate", "key": "duplicate_key"}
_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)
_SPACES = re.compile(r"\s+")
_MAX_VALUE_LEN = 60


def _text(values: pd.Series | pd.DataFrame) -> pd.Series | pd.DataFrame:
    """Values as text with any NUL byte escaped. pandas 2 truncates strings at a
    NUL when grouping, counting distinct values or hashing, which made rows
    that differ only after a NUL compare equal."""
    if isinstance(values, pd.DataFrame):
        return values.apply(_text)
    return values.astype("string").str.replace("\x00", "\\x00", regex=False)


def _row_ids(frame: Any, transform: Any = None) -> pd.Series:
    """One integer per distinct row of `frame`; a null equals a null.

    Built a column at a time: each column's values are numbered and combined
    with the ids so far, so only one column and a few integer arrays are in
    memory. `transform` maps a column to the text compared (default `_text`).
    """
    transform = transform or _text
    n = len(frame)
    ids = np.zeros(n, dtype=np.int64)
    for c in frame.columns:
        codes, uniques = pd.factorize(transform(frame[c]), use_na_sentinel=False)
        if len(uniques) > 1:
            # ids < n and codes < len(uniques) <= n, so the product fits in int64.
            ids, _ = pd.factorize(ids * len(uniques) + codes.astype(np.int64))
    return pd.Series(ids, index=pd.RangeIndex(n))


def _near_text(series: pd.Series) -> pd.Series:
    return _text(_normalise(series))


def _columns(df: Any, names: list[str]) -> Any:
    """`df` restricted to `names` without loading anything when it is a FullFrame."""
    return df.select(names) if isinstance(df, FullFrame) else df[names]


def _take(df: Any, positions: list[int]) -> pd.DataFrame:
    if isinstance(df, FullFrame):
        return df.take(positions)
    return df.iloc[positions].reset_index(drop=True)


def _normalise(series: pd.Series) -> pd.Series:
    text = series.astype("string").fillna("").str.casefold()
    text = text.str.replace(_PUNCT, "", regex=True)
    return text.str.replace(_SPACES, " ", regex=True).str.strip()


def _show(value: Any) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)) or value is pd.NA:
        return "(null)"
    text = str(value)
    return text if len(text) <= _MAX_VALUE_LEN else text[: _MAX_VALUE_LEN - 1] + "…"


def _group_detail(df: pd.DataFrame, positions: list[int], shared: list[str]) -> dict[str, Any]:
    """One sample group: its shared values and, per differing column, each row's value."""
    rows = df.iloc[positions]
    differing = [c for c in df.columns if _text(rows[c]).nunique(dropna=False) > 1]
    return {
        "size": len(positions),
        "rows": positions,
        "shared": {c: _show(rows[c].iloc[0]) for c in shared[:4]},
        "differing": {c: [_show(v) for v in rows[c].tolist()] for c in differing},
    }


def _groups(labels: pd.Series) -> list[list[int]]:
    """Positions of every label shared by more than one row, largest first."""
    positions = pd.Series(range(len(labels)), index=labels.index)
    grouped = positions.groupby(labels.to_numpy(), sort=False, dropna=True)
    groups = [list(g) for _, g in grouped if len(g) > 1]
    return sorted(groups, key=lambda g: (-len(g), g[0]))


def _finding(df: Any, *, label: str, check: str, columns: list[str],
             groups: list[list[int]], shared: list[str], max_groups: int,
             description: str) -> dict[str, Any]:
    extra = sum(len(g) - 1 for g in groups)
    differing_counts: dict[str, int] = {}
    details = []
    # Only the rows in some group are loaded whole.
    union = sorted({p for g in groups for p in g})
    rows = _take(df, union)
    at = {p: i for i, p in enumerate(union)}
    for g in groups:
        d = _group_detail(rows, [at[p] for p in g], shared)
        d["rows"] = g
        for c in d["differing"]:
            differing_counts[c] = differing_counts.get(c, 0) + 1
        if len(details) < max_groups:
            details.append(d)
    return {
        "label": label,
        "check": check,
        "description": description,
        "columns": columns,
        "group_count": len(groups),
        "duplicate_rows": extra,
        "violation_count": extra,
        "violation_rate": extra / len(df) if len(df) else 0.0,
        "denominator": len(df),
        "differing_columns": dict(sorted(differing_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
        "sample_groups": details,
    }


def _resolve(df: pd.DataFrame, names: list[str]) -> tuple[list[str], list[str]]:
    """Match configured names to columns case-insensitively; return (found, missing)."""
    by_fold = {c.casefold(): c for c in df.columns}
    found = [by_fold[n.casefold()] for n in names if n.casefold() in by_fold]
    missing = [n for n in names if n.casefold() not in by_fold]
    return found, missing


def _key_groups(df: pd.DataFrame, columns: list[str], time_column: str | None,
                within_seconds: float | None) -> list[list[int]]:
    # Rows with a null in any key column are not keyed, so never duplicates.
    keyed = df[columns].notna().all(axis=1)
    labels = _row_ids(df[columns]).where(keyed)
    groups = _groups(labels)
    if time_column is None or within_seconds is None:
        return groups
    times = to_utc_datetime(df[time_column])
    clustered: list[list[int]] = []
    for g in groups:
        ordered = sorted((p for p in g if pd.notna(times.iloc[p])), key=lambda p: times.iloc[p])
        cluster: list[int] = []
        for p in ordered:
            if cluster and (times.iloc[p] - times.iloc[cluster[-1]]).total_seconds() > within_seconds:
                if len(cluster) > 1:
                    clustered.append(cluster)
                cluster = []
            cluster.append(p)
        if len(cluster) > 1:
            clustered.append(cluster)
    return sorted(clustered, key=lambda g: (-len(g), g[0]))


class DuplicateRowsTask(BaseTask):
    """Flag rows recorded more than once: exact, near and key-based duplicates."""

    @property
    def name(self) -> str:
        return "duplicate_rows"

    def run(self, ctx: RunContext) -> TaskResult:
        cfg = ctx.config.get("duplicate_rows") or {}
        dd_cfg = ctx.config.get("data_dictionary", {})

        csv_path = (ctx.base_dir / dd_cfg["csv_path"]).resolve()
        check_exact = bool(cfg.get("exact", True))
        check_near = bool(cfg.get("near", True))
        min_violation_rate = float(cfg.get("min_violation_rate", 0.0))
        max_groups = int(cfg.get("max_groups_shown", 5))
        reports_dir = (
            ctx.base_dir / cfg.get("reports_dir", dd_cfg.get("reports_dir", "outputs/reports"))
        ).resolve()
        kb_path = (
            ctx.base_dir / cfg.get("knowledge_base_path", "knowledge/learnings.json")
        ).resolve()

        if ctx.sample_df is not None:
            df, sample_info = ctx.sample_df, ctx.sampling
        else:
            if not csv_path.is_file():
                return TaskResult(ok=False, message=f"CSV not found: {csv_path}")
            df, sample_info = load_sample(csv_path, ctx.config)
        sample_desc = describe_sample(sample_info, df)
        df = df.reset_index(drop=True)

        kb = KnowledgeBase.from_config(kb_path, ctx.config)
        candidates: list[dict[str, Any]] = []
        skipped: list[str] = []

        ignored, missing_ignored = _resolve(df, list(cfg.get("ignore_columns") or []))
        skipped += [f"ignore_columns: {c} (not in CSV)" for c in missing_ignored]
        compared = [c for c in df.columns if c not in ignored]

        exact_labels = None
        if (check_exact or check_near) and compared:
            exact_labels = _row_ids(_columns(df, compared))
        if check_exact and exact_labels is not None:
            candidates.append(_finding(
                df, label="exact", check="exact", columns=compared, groups=_groups(exact_labels),
                shared=compared, max_groups=max_groups,
                description="Rows identical to another row across all compared columns",
            ))
        if check_near and exact_labels is not None:
            near_labels = _row_ids(_columns(df, compared), _near_text)
            # Near duplicates only: groups that hold more than one exact form.
            groups = []
            for g in _groups(near_labels):
                forms: dict[str, int] = {}
                for p in g:
                    forms.setdefault(exact_labels.iloc[p], p)
                if len(forms) > 1:
                    groups.append(sorted(forms.values()))
            candidates.append(_finding(
                df, label="near", check="near", columns=compared, groups=groups,
                shared=compared, max_groups=max_groups,
                description="Rows equal after normalising case, spaces and punctuation, "
                            "but not exactly equal",
            ))

        for rule in cfg.get("keys") or []:
            label = rule.get("label", "unnamed")
            columns, missing = _resolve(df, list(rule.get("columns") or []))
            if missing or not columns:
                skipped.append(f"{label} (column not in CSV: {', '.join(missing) or 'none configured'})")
                continue
            time_column = None
            if rule.get("time_column"):
                found, missing_time = _resolve(df, [rule["time_column"]])
                if missing_time:
                    skipped.append(f"{label} (time column not in CSV: {rule['time_column']})")
                    continue
                time_column = found[0]
            within = rule.get("within_seconds")
            window = (f", each within {within} s of the previous one by {time_column}"
                      if time_column and within is not None else "")
            candidates.append(_finding(
                df, label=label, check="key", columns=columns,
                groups=_key_groups(df, columns, time_column,
                                   float(within) if within is not None else None),
                shared=columns, max_groups=max_groups,
                description=rule.get("description") or f"Rows sharing {', '.join(columns)}{window}",
            ))

        findings: list[dict[str, Any]] = []
        suppressed: list[dict[str, Any]] = []
        for f in candidates:
            if f["duplicate_rows"] == 0 or f["violation_rate"] < min_violation_rate:
                continue
            issue_type = ISSUE_TYPES[f["check"]]
            check = kb.check(f["label"], issue_type, f["violation_rate"])
            if check.suppress:
                suppressed.append({"label": f["label"], "issue_type": issue_type})
                continue
            prior_note = kb.get_note(f["label"], issue_type)
            if prior_note:
                f["prior_note"] = prior_note
            f["observed_value"] = f["violation_rate"]
            f["previously_accepted"] = check.finding_field()
            findings.append(f)

        by_check = {k: sum(1 for f in findings if f["check"] == k) for k in ISSUE_TYPES}
        rows_of = {k: max((f["duplicate_rows"] for f in findings if f["check"] == k), default=0)
                   for k in ("exact", "near")}

        reports_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        report_path = reports_dir / f"duplicate_rows_report_{stamp}.md"
        report_path.write_text(
            _render_report(csv_path=csv_path, sample_desc=sample_desc, rows=len(df),
                           ignored=ignored, findings=findings, suppressed=suppressed,
                           skipped=skipped),
            encoding="utf-8",
        )

        return TaskResult(
            ok=True,
            message="Duplicate rows report written",
            findings={
                "exact_duplicate_rows": rows_of["exact"],
                "near_duplicate_rows": rows_of["near"],
                "key_rules_with_duplicates": by_check["key"],
                "suppressed_by_learnings": len(suppressed),
                "resurfaced_count": count_resurfaced(findings),
            },
            report_path=report_path,
            raw_findings={
                "duplicate_rows": findings,
                "suppressed": suppressed,
                "kb_path": str(kb_path),
            },
        )


# ---------------------------------------------------------------------------
# Report rendering
# ---------------------------------------------------------------------------

_CHECK_TITLES = {"exact": "Exact duplicates", "near": "Near duplicates", "key": "Key duplicates"}


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _render_report(*, csv_path: Path, sample_desc: str, rows: int, ignored: list[str],
                   findings: list[dict[str, Any]], suppressed: list[dict[str, Any]],
                   skipped: list[str]) -> str:
    def rows_for(check: str) -> int:
        return max((f["duplicate_rows"] for f in findings if f["check"] == check), default=0)

    lines = [
        "# Duplicate rows quality report",
        "",
        f"- **CSV:** `{csv_path}`",
        f"- **Sample:** {sample_desc}",
        f"- **Left out of exact and near comparisons:** "
        + (", ".join(f"`{c}`" for c in ignored) if ignored else "none"),
        "",
        "## Summary",
        "",
        "| Metric | Count |",
        "| --- | ---: |",
        f"| Exact duplicate rows | {rows_for('exact')} |",
        f"| Near-duplicate rows | {rows_for('near')} |",
        f"| Key rules with duplicates | {sum(1 for f in findings if f['check'] == 'key')} |",
        f"| Findings suppressed by prior learnings | {len(suppressed)} |",
        f"| {RESURFACED_LABEL} | {count_resurfaced(findings)} |",
        "",
    ]
    if not findings:
        lines += ["_No duplicate rows found._", ""]
    for f in findings:
        title = _CHECK_TITLES[f["check"]] + ("" if f["check"] != "key" else f" — {f['label']}")
        lines += [
            f"## {title}",
            "",
            f"- **What:** {f['description']}",
            f"- **Duplicate rows:** {f['duplicate_rows']:,} of {rows:,} ({f['violation_rate']:.2%}) "
            f"in {f['group_count']:,} group(s){finding_annotation(f)}",
        ]
        if f["check"] == "key":
            lines.append(f"- **Key:** {', '.join(f'`{c}`' for c in f['columns'])}")
        if f["differing_columns"]:
            top = ", ".join(f"`{c}` ({n})" for c, n in list(f["differing_columns"].items())[:8])
            lines.append(f"- **Columns that differ inside groups (number of groups):** {top}")
        lines.append("")
        for i, g in enumerate(f["sample_groups"], start=1):
            shared = "; ".join(f"`{c}` = {_cell(v)}" for c, v in g["shared"].items())
            heading = f"**Group {i}** — {g['size']} rows"
            if f["check"] == "key":
                heading += f"; {shared}"
            lines += [heading, ""]
            if g["differing"]:
                cols = list(g["differing"])[:6]
                lines += ["| Row | " + " | ".join(f"`{c}`" for c in cols) + " |",
                          "| ---: | " + " | ".join("---" for _ in cols) + " |"]
                for r in range(g["size"]):
                    lines.append(f"| {r + 1} | " + " | ".join(
                        _cell(g["differing"][c][r]) for c in cols) + " |")
                lines.append("")
            else:
                lines += ["_Every column holds the same values._", ""]
    lines.extend(skipped_section(skipped))
    lines += ["## Suppressed by prior learnings", ""]
    if suppressed:
        lines += ["| Check | Issue type |", "| --- | --- |"]
        lines += [f"| `{s['label']}` | {s['issue_type']} |" for s in suppressed]
    else:
        lines.append("_None — no findings have been marked as false positives yet._")
    lines.append("")
    return "\n".join(lines)
