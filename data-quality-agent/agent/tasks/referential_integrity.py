"""Referential integrity across files (backlog P2.4).

Real data arrives as related extracts (contacts and agents, orders and
customers). A child key with no matching parent row is dropped silently by an
inner join, so it is among the most damaging defects. Each relationship under
`referential_integrity.relationships` is checked for:

  orphan keys          child key values that no parent row has
  null foreign keys    child rows with an empty key, reported only when the
                       relationship is not `optional: true`
  parent key not unique  a "many_to_one" or "one_to_one" relationship whose
                       parent holds the same key more than once, so a join
                       multiplies child rows
  child key not unique a "one_to_one" relationship whose child repeats a key

Datasets other than the primary CSV are declared under `datasets:` (name →
csv_path). The child side is the run's sample (the primary sample, or a
sample of the named dataset, drawn the same way). The parent side reads every
row of its key columns: a sampled parent would make present keys look missing.
Because the child is sampled, a non-unique child key found here is a lower
bound.

Keys are compared as text, trimmed, with whole-number floats written as
integers ("1001.0" equals "1001"), since a key column with blanks is read as
float by pandas. Composite keys compare all their columns together.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from agent.sampling import SamplingError, describe_sample, load_columns, load_sample
from agent.tasks.base_task import BaseTask, RunContext, TaskResult, skipped_section
from knowledge.knowledge_base import (
    KnowledgeBase, RESURFACED_LABEL, count_resurfaced, finding_annotation,
)

PRIMARY = "primary"
CARDINALITIES = ("many_to_one", "one_to_one")
_SAMPLE_SIZE = 5

ISSUES = {
    "orphan_key": "Child key values with no matching parent row",
    "null_foreign_key": "Child rows with an empty key in a required relationship",
    "parent_key_not_unique": "Parent key values that appear on more than one parent row",
    "child_key_not_unique": "Child key values repeated in a one-to-one relationship",
}


def key_text(series: pd.Series) -> pd.Series:
    """Comparable key text: trimmed, whole-number floats as integers, empty as
    null, NUL bytes escaped (pandas 2 truncates strings at NUL when hashing)."""
    text = series.astype("string").str.strip()
    text = text.str.replace(r"^(-?\d+)\.0+$", r"\1", regex=True)
    text = text.str.replace("\x00", "\\x00", regex=False)
    return text.mask(text == "")


def _keys(frame: pd.DataFrame) -> pd.MultiIndex:
    return pd.MultiIndex.from_frame(frame.apply(key_text))


def _resolve(df: pd.DataFrame, names: list[str]) -> tuple[list[str], list[str]]:
    by_fold = {c.casefold(): c for c in df.columns}
    return ([by_fold[n.casefold()] for n in names if n.casefold() in by_fold],
            [n for n in names if n.casefold() not in by_fold])


def _show(key: tuple) -> str:
    return " / ".join(str(v) for v in key)


def _top(keys: pd.MultiIndex, mask: Any, n: int = _SAMPLE_SIZE) -> list[dict[str, Any]]:
    """The most frequent keys under `mask`, with their counts."""
    counts = pd.Series(1, index=keys[mask]).groupby(level=list(range(keys.nlevels))).size()
    counts = counts.sort_values(ascending=False, kind="stable").head(n)
    return [{"key": _show(k if isinstance(k, tuple) else (k,)), "rows": int(c)} for k, c in counts.items()]


class ReferentialIntegrityTask(BaseTask):
    """Check declared foreign-key relationships between CSVs."""

    @property
    def name(self) -> str:
        return "referential_integrity"

    def run(self, ctx: RunContext) -> TaskResult:
        cfg = ctx.config.get("referential_integrity") or {}
        dd_cfg = ctx.config.get("data_dictionary", {})
        datasets_cfg = ctx.config.get("datasets") or {}

        csv_path = (ctx.base_dir / dd_cfg["csv_path"]).resolve()
        relationships = list(cfg.get("relationships") or [])
        min_violation_rate = float(cfg.get("min_violation_rate", 0.0))
        reports_dir = (
            ctx.base_dir / cfg.get("reports_dir", dd_cfg.get("reports_dir", "outputs/reports"))
        ).resolve()
        kb_path = (
            ctx.base_dir / cfg.get("knowledge_base_path", "knowledge/learnings.json")
        ).resolve()

        if ctx.sample_df is not None:
            primary, sample_info = ctx.sample_df, ctx.sampling
        else:
            if not csv_path.is_file():
                return TaskResult(ok=False, message=f"CSV not found: {csv_path}")
            primary, sample_info = load_sample(csv_path, ctx.config)
        sample_desc = describe_sample(sample_info, primary)

        def dataset_path(name: str) -> Path | None:
            if name == PRIMARY:
                return csv_path
            entry = datasets_cfg.get(name)
            if not isinstance(entry, dict) or not entry.get("csv_path"):
                return None
            return (ctx.base_dir / entry["csv_path"]).resolve()

        frames: dict[str, pd.DataFrame] = {PRIMARY: primary, **(ctx.frames or {})}

        def child_frame(name: str) -> pd.DataFrame:
            if name not in frames:
                frames[name], _ = load_sample(dataset_path(name), ctx.config)
            return frames[name]

        kb = KnowledgeBase.from_config(kb_path, ctx.config)
        findings: list[dict[str, Any]] = []
        suppressed: list[dict[str, Any]] = []
        skipped: list[str] = []
        summaries: list[dict[str, Any]] = []

        for rule in relationships:
            label = rule.get("label", "unnamed")
            child_name = rule.get("child", PRIMARY)
            parent_name = rule.get("parent")
            child_cols_cfg = list(rule.get("child_columns") or [])
            parent_cols_cfg = list(rule.get("parent_columns") or child_cols_cfg)
            cardinality = rule.get("cardinality", "many_to_one")
            optional = bool(rule.get("optional", False))

            problem = None
            if cardinality not in CARDINALITIES:
                problem = f"cardinality must be one of {', '.join(CARDINALITIES)}, got {cardinality!r}"
            elif not child_cols_cfg or len(child_cols_cfg) != len(parent_cols_cfg):
                problem = "child_columns and parent_columns must list the same number of columns"
            elif parent_name is None:
                problem = "no parent dataset"
            for name in (child_name, parent_name):
                if problem is None:
                    path = dataset_path(name)
                    if path is None:
                        problem = f"dataset {name!r} is not declared under datasets"
                    elif not path.is_file():
                        problem = f"dataset {name!r}: file not found: {path}"
            if problem:
                skipped.append(f"{label} ({problem})")
                continue

            child = child_frame(child_name)
            child_cols, missing = _resolve(child, child_cols_cfg)
            if missing:
                skipped.append(f"{label} (child column not in {child_name}: {', '.join(missing)})")
                continue
            try:
                parent = load_columns(dataset_path(parent_name), parent_cols_cfg, ctx.config)
            except SamplingError as exc:
                skipped.append(f"{label} (parent {parent_name}: {exc})")
                continue

            child_keys = _keys(child[child_cols])
            parent_keys = _keys(parent)
            child_null = pd.Series(child_keys.to_frame().isna().any(axis=1).to_numpy())
            parent_null = parent_keys.to_frame().isna().any(axis=1).to_numpy()
            parent_present = parent_keys[~parent_null]
            orphan = (~child_null).to_numpy() & ~child_keys.isin(parent_present)
            parent_dup = parent_present.duplicated(keep=False)
            child_present = child_keys[~child_null.to_numpy()]

            n_child = len(child)
            n_keyed = int((~child_null).sum())
            summary = {
                "label": label, "child": child_name, "child_columns": child_cols,
                "parent": parent_name, "parent_columns": list(parent.columns),
                "cardinality": cardinality, "optional": optional,
                "child_rows": n_child, "child_null_keys": int(child_null.sum()),
                "orphan_rows": int(orphan.sum()),
                "orphan_keys": int(child_keys[orphan].nunique()),
                "parent_rows": len(parent),
                "parent_null_keys": int(parent_null.sum()),
                "duplicated_parent_keys": int(parent_present[parent_dup].nunique()),
            }
            summaries.append(summary)
            relationship = (f"{child_name}.{'+'.join(child_cols)} → "
                            f"{parent_name}.{'+'.join(summary['parent_columns'])}")

            candidates = []
            if summary["orphan_rows"]:
                candidates.append(("orphan_key", summary["orphan_rows"], n_keyed,
                                   _top(child_keys, orphan)))
            if summary["child_null_keys"] and not optional:
                candidates.append(("null_foreign_key", summary["child_null_keys"], n_child, []))
            if summary["duplicated_parent_keys"]:
                candidates.append(("parent_key_not_unique", summary["duplicated_parent_keys"],
                                   int(parent_present.nunique()), _top(parent_present, parent_dup)))
            if cardinality == "one_to_one":
                child_dup = child_present.duplicated(keep=False)
                if child_dup.any():
                    candidates.append(("child_key_not_unique", int(child_present[child_dup].nunique()),
                                       int(child_present.nunique()), _top(child_present, child_dup)))

            for issue, count, denominator, sample in candidates:
                rate = count / denominator if denominator else 0.0
                if rate < min_violation_rate:
                    continue
                check = kb.check(label, issue, rate)
                if check.suppress:
                    suppressed.append({"label": label, "issue_type": issue})
                    continue
                finding = {
                    "label": label, "issue": issue, "relationship": relationship,
                    "description": ISSUES[issue], "violation_count": count,
                    "violation_rate": rate, "denominator": denominator,
                    "sample_values": [s["key"] for s in sample], "sample_counts": sample,
                }
                prior_note = kb.get_note(label, issue)
                if prior_note:
                    finding["prior_note"] = prior_note
                finding["observed_value"] = rate
                finding["previously_accepted"] = check.finding_field()
                findings.append(finding)

        def with_issue(*issues: str) -> int:
            return len({f["label"] for f in findings if f["issue"] in issues})

        reports_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        report_path = reports_dir / f"referential_integrity_report_{stamp}.md"
        report_path.write_text(
            _render_report(csv_path=csv_path, sample_desc=sample_desc, configured=len(relationships),
                           summaries=summaries, findings=findings, suppressed=suppressed,
                           skipped=skipped),
            encoding="utf-8",
        )

        return TaskResult(
            ok=True,
            message="Referential integrity report written",
            findings={
                "relationships_checked": len(summaries),
                "relationships_with_orphans": with_issue("orphan_key"),
                "relationships_with_null_keys": with_issue("null_foreign_key"),
                "relationships_with_cardinality_issues": with_issue("parent_key_not_unique",
                                                                    "child_key_not_unique"),
                "suppressed_by_learnings": len(suppressed),
                "resurfaced_count": count_resurfaced(findings),
            },
            report_path=report_path,
            raw_findings={
                "referential_integrity": findings,
                "relationships": summaries,
                "suppressed": suppressed,
                "kb_path": str(kb_path),
            },
        )


# ---------------------------------------------------------------------------
# Report rendering
# ---------------------------------------------------------------------------


def _render_report(*, csv_path: Path, sample_desc: str, configured: int,
                   summaries: list[dict[str, Any]], findings: list[dict[str, Any]],
                   suppressed: list[dict[str, Any]], skipped: list[str]) -> str:
    lines = [
        "# Referential integrity quality report",
        "",
        f"- **Primary CSV:** `{csv_path}`",
        f"- **Sample:** {sample_desc}",
        "- **Parents:** every row of the parent key columns is read, not a sample.",
        "",
        "## Summary",
        "",
        "| Metric | Count |",
        "| --- | ---: |",
        f"| Relationships configured | {configured} |",
        f"| Relationships checked | {len(summaries)} |",
        f"| Relationships with orphan keys | {len({f['label'] for f in findings if f['issue'] == 'orphan_key'})} |",
        f"| Relationships with null foreign keys | {len({f['label'] for f in findings if f['issue'] == 'null_foreign_key'})} |",
        f"| Relationships with cardinality issues | {len({f['label'] for f in findings if f['issue'] in ('parent_key_not_unique', 'child_key_not_unique')})} |",
        f"| Findings suppressed by prior learnings | {len(suppressed)} |",
        f"| {RESURFACED_LABEL} | {count_resurfaced(findings)} |",
        "",
    ]
    if configured == 0:
        lines += ["_No relationships configured — add them under "
                  "referential_integrity.relationships, with the other files under datasets._", ""]
    if summaries:
        lines += ["## Relationships", "",
                  "| Relationship | Child rows | Null keys | Orphan rows | Orphan keys | Parent rows | Duplicated parent keys |",
                  "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for s in summaries:
            optional = " (optional)" if s["optional"] else ""
            lines.append(
                f"| **{s['label']}**: `{s['child']}.{'+'.join(s['child_columns'])}` → "
                f"`{s['parent']}.{'+'.join(s['parent_columns'])}` {s['cardinality']}{optional} "
                f"| {s['child_rows']:,} | {s['child_null_keys']:,} | {s['orphan_rows']:,} "
                f"| {s['orphan_keys']:,} | {s['parent_rows']:,} | {s['duplicated_parent_keys']:,} |")
        lines.append("")
    if findings:
        lines += ["## Findings", "",
                  "| Relationship | Issue | Count | Rate | Most frequent keys |",
                  "| --- | --- | ---: | ---: | --- |"]
        for f in findings:
            keys = ", ".join(f"`{s['key']}` ({s['rows']})" for s in f["sample_counts"]) or "—"
            lines.append(f"| **{f['label']}** | {f['description']} | {f['violation_count']:,} "
                         f"| {f['violation_rate']:.1%} | {keys}{finding_annotation(f)} |")
        lines.append("")
    elif summaries:
        lines += ["_Every checked relationship holds._", ""]
    lines.extend(skipped_section(skipped))
    lines += ["## Suppressed by prior learnings", ""]
    if suppressed:
        lines += ["| Relationship | Issue type |", "| --- | --- |"]
        lines += [f"| `{s['label']}` | {s['issue_type']} |" for s in suppressed]
    else:
        lines.append("_None — no findings have been marked as false positives yet._")
    lines.append("")
    return "\n".join(lines)
