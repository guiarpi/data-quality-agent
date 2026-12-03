from __future__ import annotations

import difflib
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from agent.sampling import describe_sample, load_sample
from agent.tasks.base_task import BaseTask, RunContext, TaskResult, skipped_section
from agent.tasks.dtypes import is_text_dtype
from agent.tasks.llm_dedup import assess_pairs as _llm_assess_pairs
from agent.tasks.semantic_match import DIFFERENT, SAME, Judge
from knowledge.knowledge_base import (
    RESURFACED_LABEL,
    KnowledgeBase,
    count_resurfaced,
    finding_annotation,
)

_SAMPLE_SIZE = 5
_DISMISSED_SHOWN = 10   # dismissed look-alike pairs listed per column in the report
_DOUBLE_SPACE = re.compile(r" {2,}")


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------

def _normalise(value: str) -> str:
    """Casefold, strip edges, collapse internal spaces."""
    return _DOUBLE_SPACE.sub(" ", value.strip().casefold())


# ---------------------------------------------------------------------------
# Per-column checks
# ---------------------------------------------------------------------------

def _case_variant_groups(
    value_counts: Counter,
) -> list[dict[str, Any]]:
    """Group values that are identical after normalisation.

    Returns groups that have more than one distinct raw form — these are
    case / whitespace variants of the same concept.
    Each group includes a suggested canonical name (the most frequent member).
    """
    norm_to_originals: dict[str, list[str]] = {}
    for v in value_counts:
        norm = _normalise(v)
        norm_to_originals.setdefault(norm, []).append(v)

    groups = []
    for norm, originals in norm_to_originals.items():
        if len(originals) <= 1:
            continue
        # Sort by frequency descending — most common becomes canonical.
        originals_sorted = sorted(originals, key=lambda v: value_counts[v], reverse=True)
        total_count = sum(value_counts[v] for v in originals)
        groups.append(
            {
                "canonical": originals_sorted[0],
                "variants": originals_sorted,
                "total_count": total_count,
            }
        )
    return sorted(groups, key=lambda g: g["total_count"], reverse=True)


def _fuzzy_pairs(
    value_counts: Counter,
    threshold: float,
    exclude_norms: set[str],
) -> list[dict[str, Any]]:
    """Find pairs of values that are similar but not identical after normalisation.

    Pairs that are already case/whitespace variants of each other (same
    normalised form) are excluded — they are handled by _case_variant_groups.

    Only values whose normalised form is NOT already in exclude_norms are
    considered (those are the ones already grouped as case variants).
    """
    # Keep one representative per normalised form (most frequent).
    norm_to_best: dict[str, str] = {}
    for v in value_counts:
        norm = _normalise(v)
        if norm in exclude_norms:
            continue
        if norm not in norm_to_best or value_counts[v] > value_counts[norm_to_best[norm]]:
            norm_to_best[norm] = v

    candidates = list(norm_to_best.values())
    pairs = []
    for i in range(len(candidates)):
        for j in range(i + 1, len(candidates)):
            a, b = candidates[i], candidates[j]
            ratio = difflib.SequenceMatcher(None, _normalise(a), _normalise(b)).ratio()
            if ratio >= threshold:
                # Put the more frequent value first.
                if value_counts[b] > value_counts[a]:
                    a, b = b, a
                pairs.append(
                    {
                        "a": a,
                        "b": b,
                        "similarity": round(ratio, 3),
                        "count_a": value_counts[a],
                        "count_b": value_counts[b],
                    }
                )
    return sorted(pairs, key=lambda p: p["similarity"], reverse=True)


def _semantic_review(
    value_counts: Counter,
    fuzzy: list[dict[str, Any]],
    exclude_norms: set[str],
    judge: Judge,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(pairs, dismissed): apply the free semantic matcher (F2).

    A fuzzy pair the matcher judges different (Austria / Australia) is moved
    to `dismissed`, with the reason. A pair it judges the same is kept and
    labelled with the reason. Pairs string similarity missed but the matcher
    judges the same (UK / United Kingdom) are added with `match: semantic`.
    """
    kept: list[dict[str, Any]] = []
    dismissed: list[dict[str, Any]] = []
    seen: set[frozenset[str]] = set()
    for pair in fuzzy:
        seen.add(frozenset((pair["a"], pair["b"])))
        v = judge(pair["a"], pair["b"])
        if v.verdict == DIFFERENT:
            dismissed.append({**pair, "reason": v.reason})
            continue
        kept.append({**pair, "match": "string", **({"reason": v.reason} if v.verdict == SAME else {})})

    norm_to_best: dict[str, str] = {}
    for v in value_counts:
        norm = _normalise(v)
        if norm in exclude_norms:
            continue
        if norm not in norm_to_best or value_counts[v] > value_counts[norm_to_best[norm]]:
            norm_to_best[norm] = v
    candidates = list(norm_to_best.values())
    for i in range(len(candidates)):
        for j in range(i + 1, len(candidates)):
            a, b = candidates[i], candidates[j]
            if frozenset((a, b)) in seen:
                continue
            v = judge(a, b)
            if v.verdict != SAME:
                continue
            if value_counts[b] > value_counts[a]:
                a, b = b, a
            ratio = difflib.SequenceMatcher(None, _normalise(a), _normalise(b)).ratio()
            kept.append({"a": a, "b": b, "similarity": round(ratio, 3), "count_a": value_counts[a],
                         "count_b": value_counts[b], "match": "semantic", "reason": v.reason})
    return kept, dismissed


def _low_frequency(
    value_counts: Counter,
    total_rows: int,
    threshold: float,
) -> list[dict[str, Any]]:
    """Return values whose frequency is below the threshold."""
    results = []
    for v, count in value_counts.items():
        rate = count / total_rows if total_rows else 0.0
        if rate < threshold:
            results.append({"value": v, "count": count, "rate": rate})
    return sorted(results, key=lambda r: r["count"])


# ---------------------------------------------------------------------------
# Task
# ---------------------------------------------------------------------------

class CategoricalCleaningTask(BaseTask):
    """Surface categorical columns with variant labels, near-duplicates, or rare values."""

    @property
    def name(self) -> str:
        return "categorical_cleaning"

    def run(self, ctx: RunContext) -> TaskResult:
        cfg = ctx.config.get("categorical_cleaning", {})
        dd_cfg = ctx.config.get("data_dictionary", {})
        llm_cfg = ctx.config.get("llm_dedup", {})
        semantic = bool(cfg.get("semantic_matching", True))
        judge = Judge(cfg.get("synonyms") or []) if semantic else None

        csv_path = (ctx.base_dir / dd_cfg["csv_path"]).resolve()
        max_cardinality = int(cfg.get("max_cardinality", 50))
        similarity_threshold = float(cfg.get("similarity_threshold", 0.85))
        low_freq_threshold = float(cfg.get("low_frequency_threshold", 0.01))
        include_cols: list[str] = [c.casefold() for c in cfg.get("columns_include", [])]
        exclude_cols: set[str] = {c.casefold() for c in cfg.get("columns_exclude", [])}
        reports_dir = (
            ctx.base_dir / cfg.get("reports_dir", dd_cfg.get("reports_dir", "outputs/reports"))
        ).resolve()
        kb_path = (
            ctx.base_dir / cfg.get("knowledge_base_path", "knowledge/learnings.json")
        ).resolve()

        # Load data dictionary definitions for LLM context (best-effort).
        dict_definitions: dict[str, str] = {}
        dict_path_raw = dd_cfg.get("dictionary_path", "")
        if dict_path_raw:
            dict_file = (ctx.base_dir / dict_path_raw).resolve()
            if dict_file.is_file():
                dict_definitions = _parse_dict_definitions(dict_file.read_text(encoding="utf-8"))

        if ctx.sample_df is not None:
            df, sample_info = ctx.sample_df, ctx.sampling
        else:
            if not csv_path.is_file():
                return TaskResult(ok=False, message=f"CSV not found: {csv_path}")
            df, sample_info = load_sample(csv_path, ctx.config)
        sample_desc = describe_sample(sample_info, df)

        kb = KnowledgeBase.from_config(kb_path, ctx.config)
        total_rows = len(df)
        findings: list[dict[str, Any]] = []
        suppressed: list[dict[str, Any]] = []
        skipped: list[str] = []
        # Dismissed look-alikes from every column, including columns with no
        # other issue (which produce no finding of their own).
        all_dismissed: list[dict[str, Any]] = []

        for col in df.columns:
            col_cf = col.casefold()

            # Apply include/exclude filters.
            if exclude_cols and col_cf in exclude_cols:
                skipped.append(f"{col} (excluded)")
                continue
            if include_cols and col_cf not in include_cols:
                continue

            series = df[col].dropna().astype(str)
            if series.empty:
                continue

            # Only string-like columns.
            if not is_text_dtype(df[col]):
                continue

            n_distinct = series.nunique()
            if n_distinct > max_cardinality:
                skipped.append(f"{col} (cardinality {n_distinct} > max {max_cardinality})")
                continue
            if n_distinct <= 1:
                continue  # Nothing to compare.

            counts = Counter(series.tolist())

            # --- Case / whitespace variant groups ---
            variant_groups = _case_variant_groups(counts)
            # Normalised forms that are already grouped — exclude from fuzzy check.
            variant_norms: set[str] = set()
            for g in variant_groups:
                variant_norms.add(_normalise(g["canonical"]))

            # --- Fuzzy near-duplicate pairs ---
            fuzzy = _fuzzy_pairs(counts, similarity_threshold, variant_norms)
            dismissed: list[dict[str, Any]] = []
            if judge is not None:
                fuzzy, dismissed = _semantic_review(counts, fuzzy, variant_norms, judge)
                all_dismissed.extend({"column": col, **p} for p in dismissed)

            # --- LLM semantic assessment (optional) ---
            if fuzzy and llm_cfg.get("enabled", False):
                col_def = dict_definitions.get(col.casefold(), "")
                fuzzy = _llm_assess_pairs(
                    pairs=fuzzy,
                    column=col,
                    dict_definition=col_def,
                    cfg=llm_cfg,
                )

            # --- Low-frequency categories ---
            low_freq = _low_frequency(counts, total_rows, low_freq_threshold)

            has_variants = len(variant_groups) > 0
            has_fuzzy = len(fuzzy) > 0
            has_low_freq = len(low_freq) > 0

            if not (has_variants or has_fuzzy or has_low_freq):
                continue

            # KB suppression — one entry per column covers all finding types.
            # Its magnitude is the number of distinct issues found in the column.
            issue_count = len(variant_groups) + len(fuzzy) + len(low_freq)
            check = kb.check(col, "categorical_cleaning", issue_count)
            if check.suppress:
                suppressed.append({"column": col, "issue_type": "categorical_cleaning"})
                continue

            prior_note = kb.get_note(col, "categorical_cleaning")
            finding: dict[str, Any] = {
                "column": col,
                "distinct_values": n_distinct,
                "has_case_variants": has_variants,
                "has_fuzzy_pairs": has_fuzzy,
                "has_low_frequency": has_low_freq,
                "case_variant_groups": variant_groups,
                "fuzzy_pairs": fuzzy,
                "dismissed_pairs": dismissed,
                "low_frequency": low_freq,
                "value_counts": dict(counts.most_common()),
            }
            if prior_note:
                finding["prior_note"] = prior_note
            finding["observed_value"] = issue_count
            finding["previously_accepted"] = check.finding_field()
            findings.append(finding)

        reports_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        report_path = reports_dir / f"categorical_cleaning_report_{stamp}.md"
        report_path.write_text(
            _render_report(
                csv_path=csv_path,
                sample_desc=sample_desc,
                max_cardinality=max_cardinality,
                similarity_threshold=similarity_threshold,
                low_freq_threshold=low_freq_threshold,
                semantic=semantic,
                all_dismissed=all_dismissed,
                findings=findings,
                suppressed=suppressed,
                skipped=skipped,
            ),
            encoding="utf-8",
        )

        return TaskResult(
            ok=True,
            message="Categorical cleaning report written",
            findings={
                "columns_analysed": len(findings) + len(suppressed),
                "columns_with_case_variants": sum(1 for f in findings if f["has_case_variants"]),
                "columns_with_fuzzy_pairs": sum(1 for f in findings if f["has_fuzzy_pairs"]),
                "semantic_pairs": sum(p.get("match") == "semantic"
                                      for f in findings for p in f["fuzzy_pairs"]),
                "dismissed_lookalike_pairs": len(all_dismissed),
                "columns_with_low_frequency": sum(1 for f in findings if f["has_low_frequency"]),
                "suppressed_by_learnings": len(suppressed),
                "resurfaced_count": count_resurfaced(findings),
            },
            report_path=report_path,
            raw_findings={
                "categorical_findings": findings,
                "suppressed": suppressed,
                "dismissed_pairs": all_dismissed,
                "kb_path": str(kb_path),
            },
        )


# ---------------------------------------------------------------------------
# Dictionary helper
# ---------------------------------------------------------------------------

def _parse_dict_definitions(md_text: str) -> dict[str, str]:
    """Extract {variable_casefold: definition} from a Markdown pipe table.

    Looks for a header row containing 'Variable' and 'Definition' columns
    and reads subsequent data rows.  Returns an empty dict on any parse error.
    """
    definitions: dict[str, str] = {}
    var_idx: int | None = None
    def_idx: int | None = None

    for line in md_text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]

        # Locate header row
        if var_idx is None:
            lower_cells = [c.casefold() for c in cells]
            if "variable" in lower_cells:
                var_idx = lower_cells.index("variable")
                if "definition" in lower_cells:
                    def_idx = lower_cells.index("definition")
            continue

        # Skip separator row (---|---)
        if all(set(c) <= {"-", " ", ":"} for c in cells if c):
            continue

        if len(cells) <= var_idx:
            continue
        var_name = cells[var_idx].casefold()
        definition = cells[def_idx].strip() if def_idx is not None and len(cells) > def_idx else ""
        if var_name:
            definitions[var_name] = definition

    return definitions


# ---------------------------------------------------------------------------
# Report rendering
# ---------------------------------------------------------------------------

def _quiet_dismissed_section(
    findings: list[dict[str, Any]], all_dismissed: list[dict[str, Any]] | None
) -> list[str]:
    """Dismissed look-alikes in columns that have no finding of their own."""
    reported = {f["column"] for f in findings}
    quiet: dict[str, list[dict[str, Any]]] = {}
    for p in all_dismissed or []:
        if p["column"] not in reported:
            quiet.setdefault(p["column"], []).append(p)
    if not quiet:
        return []
    lines = ["## Look-alike pairs dismissed in columns with no other issue", "",
             "| Column | Pairs | Example | Reason |", "| --- | ---: | --- | --- |"]
    for col, pairs in quiet.items():
        ex = pairs[0]
        lines.append(f"| `{col}` | {len(pairs):,} | `{ex['a']}` / `{ex['b']}` | {ex['reason']} |")
    lines.append("")
    return lines


def _render_report(
    *,
    csv_path: Path,
    sample_desc: str,
    max_cardinality: int,
    similarity_threshold: float,
    low_freq_threshold: float,
    findings: list[dict[str, Any]],
    suppressed: list[dict[str, Any]],
    skipped: list[str],
    semantic: bool = True,
    all_dismissed: list[dict[str, Any]] | None = None,
) -> str:
    lines = [
        "# Categorical cleaning quality report",
        "",
        f"- **CSV:** `{csv_path}`",
        f"- **Sample:** {sample_desc}",
        f"- **Max cardinality analysed:** {max_cardinality}",
        f"- **Fuzzy similarity threshold:** {similarity_threshold}",
        f"- **Semantic matching:** {'on (abbreviations, initials, spelling, synonyms; look-alikes dismissed)' if semantic else 'off'}",
        f"- **Low-frequency threshold:** {low_freq_threshold:.1%}",
        "",
        "## Summary",
        "",
        "| Metric | Count |",
        "| --- | ---: |",
        f"| Columns with case / whitespace variants | "
        f"{sum(1 for f in findings if f['has_case_variants'])} |",
        f"| Columns with fuzzy near-duplicate pairs | "
        f"{sum(1 for f in findings if f['has_fuzzy_pairs'])} |",
        f"| Pairs found by semantic matching | "
        f"{sum(p.get('match') == 'semantic' for f in findings for p in f['fuzzy_pairs'])} |",
        f"| Look-alike pairs dismissed | {len(all_dismissed or [])} |",
        f"| Columns with low-frequency categories | "
        f"{sum(1 for f in findings if f['has_low_frequency'])} |",
        f"| Findings suppressed by prior learnings | {len(suppressed)} |",
        f"| {RESURFACED_LABEL} | {count_resurfaced(findings)} |",
        f"| Columns skipped (cardinality or exclusion) | {len(skipped)} |",
        "",
    ]

    if not findings:
        lines.extend(["_No categorical cleaning issues found._", ""])
        lines.extend(_quiet_dismissed_section(findings, all_dismissed))
        return "\n".join(lines)

    for f in findings:
        col = f["column"]
        note = finding_annotation(f)
        lines.extend([
            f"## `{col}`{note}",
            "",
            f"- **Distinct values:** {f['distinct_values']}",
            f"- **Value distribution (top {_SAMPLE_SIZE}):** "
            + ", ".join(
                f"`{v}` ({c:,})"
                for v, c in list(f["value_counts"].items())[:_SAMPLE_SIZE]
            ),
            "",
        ])

        # Case variants
        if f["has_case_variants"]:
            lines.extend(["### Case / whitespace variant groups", ""])
            lines.append(
                "_Values that are identical after case-folding and whitespace normalisation. "
                "Consider standardising to the canonical form._"
            )
            lines.append("")
            lines.extend([
                "| Canonical (most frequent) | All variants | Total occurrences |",
                "| --- | --- | ---: |",
            ])
            for g in f["case_variant_groups"]:
                variants_str = ", ".join(f"`{v}`" for v in g["variants"])
                lines.append(
                    f"| `{g['canonical']}` | {variants_str} | {g['total_count']:,} |"
                )
            lines.append("")

        # Fuzzy pairs
        if f["has_fuzzy_pairs"]:
            lines.extend(["### Fuzzy near-duplicate pairs", ""])
            lines.append(
                f"_Pairs with string similarity ≥ {similarity_threshold}, or the same meaning "
                "written differently (Why). "
                "These may be the same concept entered differently — verify before merging._"
            )
            lines.append("")
            has_llm = any("llm_verdict" in p for p in f["fuzzy_pairs"])
            if has_llm:
                lines.extend([
                    "| Value A | Value B | Similarity | Count A | Count B | LLM verdict | Reasoning |",
                    "| --- | --- | ---: | ---: | ---: | --- | --- |",
                ])
                _VERDICT_EMOJI = {"same": "✅ same", "different": "❌ different", "uncertain": "❓ uncertain"}
                for p in f["fuzzy_pairs"]:
                    verdict = _VERDICT_EMOJI.get(p.get("llm_verdict", ""), "")
                    reasoning = p.get("llm_reasoning", "")
                    lines.append(
                        f"| `{p['a']}` | `{p['b']}` | {p['similarity']:.0%} "
                        f"| {p['count_a']:,} | {p['count_b']:,} | {verdict} | {reasoning} |"
                    )
            else:
                lines.extend([
                    "| Value A | Value B | Similarity | Count A | Count B | Why |",
                    "| --- | --- | ---: | ---: | ---: | --- |",
                ])
                for p in f["fuzzy_pairs"]:
                    lines.append(
                        f"| `{p['a']}` | `{p['b']}` | {p['similarity']:.0%} "
                        f"| {p['count_a']:,} | {p['count_b']:,} | {p.get('reason', 'similar strings')} |"
                    )
            lines.append("")

        if f.get("dismissed_pairs"):
            lines.extend(["### Look-alike pairs dismissed", ""])
            lines.append("_Similar strings judged to mean different things; not counted as issues._")
            lines.append("")
            lines.extend(["| Value A | Value B | Similarity | Reason |", "| --- | --- | ---: | --- |"])
            for p in f["dismissed_pairs"][:_DISMISSED_SHOWN]:
                lines.append(f"| `{p['a']}` | `{p['b']}` | {p['similarity']:.0%} | {p['reason']} |")
            extra = len(f["dismissed_pairs"]) - _DISMISSED_SHOWN
            if extra > 0:
                lines.append(f"| … | … | | and {extra:,} more (all in the JSON run record) |")
            lines.append("")

        # Low-frequency
        if f["has_low_frequency"]:
            lines.extend(["### Low-frequency categories", ""])
            lines.append(
                f"_Values appearing in fewer than {low_freq_threshold:.1%} of rows. "
                "Consider merging into an 'Other' bucket or investigating if these are data entry errors._"
            )
            lines.append("")
            lines.extend([
                "| Value | Count | Rate |",
                "| --- | ---: | ---: |",
            ])
            for lf in f["low_frequency"]:
                lines.append(f"| `{lf['value']}` | {lf['count']:,} | {lf['rate']:.2%} |")
            lines.append("")

    lines.extend(_quiet_dismissed_section(findings, all_dismissed))
    lines.extend(skipped_section(skipped))

    # Suppressed
    lines.extend(["## Suppressed by prior learnings", ""])
    if suppressed:
        lines.extend([
            "| Column | Issue type |",
            "| --- | --- |",
        ])
        for s in suppressed:
            lines.append(f"| `{s['column']}` | {s['issue_type']} |")
    else:
        lines.append("_None — no findings have been marked as false positives yet._")
    lines.append("")

    return "\n".join(lines)
