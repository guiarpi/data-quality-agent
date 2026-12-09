# Agent Roadmap

Each task lives in its own file. The architecture (BaseTask, RunContext, KnowledgeBase,
human review loop) is already in place — new tasks slot in without touching the core.

## Task status

| Task | File | Status |
| --- | --- | --- |
| Data dictionary | `v1_data_dictionary.md` | Complete |
| Missing values | `v2_missing_values.md` | Complete |
| Data types | `v3_data_types.md` | Complete |
| Impossible values | `v4_impossible_values.md` | Complete |
| Invalid entries | `v5_invalid_entries.md` | Complete |
| Outliers | `v6_outliers.md` | Complete |
| Categorical cleaning | `v7_categorical_cleaning.md` | Complete |

---

## All planned tasks complete 🎉

All nine validation tasks are implemented (duplicate rows came from P2.3, referential integrity from P2.4). The pipeline now covers the full
data quality lifecycle:

| Stage | What it detects |
| --- | --- |
| Schema | Missing definitions, extra dictionary variables, type conflicts |
| Completeness | Always-null columns, high-null columns |
| Type profile | Semantic type, cardinality, uniqueness, stats, sample values |
| Domain logic | Range violations, date ordering, logical dependencies |
| Format validity | Enum mismatches, regex patterns, placeholder strings, whitespace |
| Statistics | IQR outliers, Z-score outliers, temporal anomalies |
| Consistency | Case variants, near-duplicate labels, low-frequency categories |
| Uniqueness | Exact, near and key-based duplicate rows |
| Relationships | Orphan keys, empty required keys, non-unique parent or one-to-one child keys across CSVs |

## Enhancements shipped

| Enhancement | Module | Notes |
| --- | --- | --- |
| HTML dashboard | `agent/report/html_report.py` | Single self-contained file: KPI cards, sidebar nav, styled tables |
| LLM semantic deduplication | `agent/tasks/llm_dedup.py` | claude-haiku-4-5 assesses fuzzy pairs; opt-in via config + API key |
| Rule suggestion | `agent/suggest_rules.py` | `python -m agent.suggest_rules` proposes range, enum and pattern rules from the dictionary, dry-runs them, writes them for review |
| CI/CD | `.github/workflows/data_quality.yml` | GitHub Actions: synthetic data → all tasks → quality gate → artifacts |

## Future enhancements

The P0, P1 and P2 tiers, P3.1 and the free-cost plan (F1–F7) are done. The project must cost nothing
to run, so the free-cost plan supersedes P3.2. Each item is scoped with subtasks, effort, impact and
expected outcome in [`future_enhancements.md`](future_enhancements.md).

| ID | Enhancement | Effort | Impact |
| --- | --- | --- | --- |
| ~~**P0.1**~~ | ✅ Done (`0b19adb`) — Ground-truth manifest and two-sided quality gate | 3–4 h | Critical |
| ~~**P0.2**~~ | ✅ Done (`98995e7`) — Make suppression react when a problem gets worse | 3–4 h | Critical |
| ~~**P0.3**~~ | ✅ Done (`e0751c2`) — Representative sampling | 3–4 h | High |
| ~~P1.1~~ | ✅ Done (`6d84df9`) — Core test suite: unit, clean-data precision, property-based | 6–8 h | High |
| ~~P1.2~~ | ✅ Done (`62a085c`) — Learning-loop tests and file-based review | 4–6 h | High |
| ~~P1.3~~ | ✅ Done (`1acd3b1`) — Mutation testing in CI | 2–3 h | Medium |
| ~~P1.4~~ | ✅ Done (`f93d4d6`) — LLM component: injectable client, contract tests, eval set | 3–4 h | Medium |
| ~~P2.1~~ | ✅ Done (`9e7ee3d`) — Machine-readable (JSON) report output | 2–3 h | Medium |
| ~~P2.2~~ | ✅ Done (`4141406`) — Trend tracking across runs | 5–7 h | High |
| ~~P2.3~~ | ✅ Done (`6353880`) — Duplicate row detection | 3–4 h | Medium |
| ~~P2.4~~ | ✅ Done (`c4479f6`) — Referential integrity across files | 6–8 h | High |
| ~~P3.1~~ | ✅ Done (`282ddcb`) — Rule suggestion from the data dictionary | 4–6 h | Medium |
| ~~P3.2~~ | Superseded by F4 — Warehouse-native execution | 15–20 h | High |
| ~~F1~~ | ✅ Done (`6e057a8`) — Free-only: retire paid-API work, keep LLM features optional and off | 1 h | Medium |
| ~~F5~~ | ✅ Done (`84eafcb`) — Housekeeping: nightly schedule, mutation coverage of `suggest_rules`, `min_similarity` | 1 h | Low |
| ~~F2~~ | ✅ Done (`6eea66c`) — Free semantic deduplication (initials, abbreviations, synonyms) | 4–6 h | High |
| ~~F3~~ | ✅ Done (`c1f32cf`) — Domain vocabulary for rule suggestion | 2–3 h | Medium |
| ~~F4~~ | ✅ Done (`819c219`) — DuckDB execution: full-file checks on CSV and Parquet | 10–15 h | High |
| ~~F6~~ | ✅ Done (`07b8e2b`) — Mutation coverage of the full-file backend (`fullscan.py`) | 1–2 h | Low |
| ~~F7~~ | ✅ Done (`a819e74`) — Raise the lowest mutation scores (`data_types`, `outliers`, `suggest_rules`) | 3–5 h | Low |

**P0 items are correctness fixes:** a review showed the agent can currently be
wrong without CI noticing. Work top to bottom; see the backlog doc for the
evidence behind each item and for what is deliberately out of scope.
