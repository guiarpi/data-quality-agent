# Data Quality Agent

A configurable Python agent for validating tabular datasets against a markdown data dictionary. Given a CSV and a schema definition, it detects missing column coverage, type inconsistencies, and null-value anomalies — then surfaces findings through an interactive review loop that learns which issues are false positives, so each subsequent run is cleaner than the last. Built to be dataset-agnostic: no hardcoded schema assumptions, all thresholds configurable via YAML.


## Quick Start 
Start with [QUICKSTART.md](QUICKSTART.md) — a step-by-step guide that has you running the agent on bundled synthetic data in about two minutes, then on a real 24-million-row public dataset. No download needed for the first run.

> **Want to see what it finds?** [CASE_STUDY.md](CASE_STUDY.md) documents a run against 50,000 rows sampled across a year of live NYC 311 data — including midnight-truncated resolution timestamps in 2.5% of records, rising to 12.3% in the most recent week — plus the engineering learnings from building it.

---

## What it does

Given a CSV file and a markdown data dictionary, the agent runs a full suite of automated quality checks:

**1. Data Dictionary Coverage & Type Consistency**
Compares every column in the CSV against the dictionary. Flags columns missing from the dictionary, columns in the dictionary not present in the CSV, and columns where the actual data type conflicts with the declared type (Boolean, Integer, Timestamp, String).

**2. Missing Values Profiling**
Profiles null rates across all columns. Flags always-null columns, high-null columns (configurable threshold), and produces a ranked summary of missingness — the inputs a data analyst needs to decide whether a column is usable.

**3. Data Type Profiling**
Builds a full column-level profile: pandas dtype, inferred semantic type (identifier, boolean-like, categorical, timestamp, integer, decimal, free text), cardinality, uniqueness rate, min/max/mean for numeric and datetime columns, and a sample of representative values. Produces a summary of semantic type distribution across the dataset.

**4. Impossible Values Detection**
Evaluates configurable domain rules against the data and flags violations. Supports three rule types: numeric range checks (e.g. NPS must be 0–10), date ordering constraints (e.g. queue exit must be after queue entry), and logical dependency checks (e.g. non-abandoned contacts must have a resolution timestamp). Rules are defined in `agent_config.yaml` — no code changes required to add or adjust them.

**5. Invalid Entries Detection**
Flags values that are structurally malformed or semantically wrong in context. Runs configured rules (enum membership checks against an allowed-values list, regex pattern matching) alongside two automatic scans that require zero configuration: placeholder detection (catches functional nulls like `N/A`, `null`, `unknown`, `tbd` disguised as real values) and whitespace anomaly detection (leading/trailing spaces and double spaces that cause silent mismatches in joins and filters).

**6. Outlier Detection**
Runs both IQR (interquartile range) and Z-score methods on every numeric column and reports them side by side — letting the human reviewer decide which signal is more meaningful for each column. Also detects temporal outliers in timestamp columns (dates outside a configurable year range). Identifier columns can be excluded via config. All findings flow through the same knowledge-base review loop.

**7. Categorical Cleaning**
Surfaces consistency issues in low-cardinality string columns. Detects case and whitespace variants of the same concept (e.g. `"Email"` vs `"email"` vs `"EMAIL"`), fuzzy near-duplicate labels using difflib similarity scoring (e.g. `"Amend Booking"` vs `"Amend a Booking"`), and low-frequency categories that may be noise or data entry errors. The agent surfaces candidates with similarity scores and occurrence counts — the human decides whether to merge.

Free semantic matching (rule-based, no network) adds pairs string similarity misses — initials (`UK` / `United Kingdom`), abbreviations (`Sr. Engineer` / `Senior Engineer`), British/American spelling, plurals, and synonyms you list in YAML — and dismisses look-alikes that differ in meaning (`AGT-021` / `AGT-031`, `Resolved` / `Unresolved`, `Austria` / `Australia`). Each pair carries a reason. On 38 held-out labelled pairs it decides 36 correctly with no false merges, against 19 for string similarity alone (`python ci/eval_semantic_dedup.py`).

**8. Duplicate Rows**
Finds rows recorded more than once, which every column-by-column check misses. It checks for three kinds of duplicate:

- **Exact duplicates:** rows identical across all compared columns. Surrogate IDs listed in `ignore_columns` are left out of the comparison.
- **Near duplicates:** rows that are equal once case, spaces and punctuation are normalised.
- **Key duplicates:** rows that share configured key columns. Optionally, a time window limits these to rows created within N seconds of the previous one, e.g. a request submitted again within a minute.

Each finding shows sample groups and the columns whose values differ inside them.

**9. Referential Integrity**
Checks foreign-key relationships between CSVs. Each relationship is declared in config: a child key, its parent file and columns, `many_to_one` or `one_to_one`, and whether an empty key is allowed. The task reports four kinds of problem:

- **Orphan keys:** child keys that no parent row has. An inner join silently drops these.
- **Empty required keys.**
- **Non-unique parent keys:** a join multiplies child rows.
- **Repeated child keys** in a one-to-one relationship.

The parent's key columns are read in full, not sampled, so a key that exists is never reported missing.

**10. HTML Dashboard**
After all tasks complete, the agent generates a single self-contained HTML file combining every task report into one page — KPI summary cards at the top (colour-coded green/amber by finding count), a sticky sidebar for navigation, and fully styled Markdown tables. Enabled by default; toggled with `html_report.enabled` in config.

**11. LLM Semantic Deduplication (optional, paid)**
When `llm_dedup.enabled: true` is set and `ANTHROPIC_API_KEY` is present, fuzzy near-duplicate label pairs from the categorical cleaning task are sent to `claude-haiku-4-5` alongside the column's dictionary definition. The model returns a verdict (`same` / `different` / `uncertain`) and a one-line reasoning string, surfaced in both Markdown and HTML reports. Gracefully skipped when the package or key is absent. This calls a paid API, so it is off by default and the agent is complete without it.

**12. Rule suggestion from the dictionary**
`python -m agent.suggest_rules` reads the data dictionary and proposes range, enum and pattern rules: "(0–10)" becomes a range, "(email, chat, phone)" an allowed-values list, "(YYYY-MM)" a format. A free domain vocabulary (`agent/rule_vocabulary.yaml`, extendable in the config) adds rules a careful reader knows but the text doesn't state: an hour of the day is 0–23, an NPS 0–10, a percentage 0–100, an ISO currency code three capital letters. Each rule is tried on a sample of the CSV, so you see what it would flag before accepting it. Optionally (a paid API call, off by default), Claude adds rules that follow from well-known definitions. Suggestions are written to a YAML file for review and never added to the config automatically.

**13. CI/CD**
A GitHub Actions workflow (`.github/workflows/data_quality.yml`) runs on every push and pull request. It generates a synthetic 2,000-row CSV covering all dictionary columns, executes all quality tasks, checks that every defect planted in the data was detected (`ci/check_recall.py`), and evaluates minimum and maximum thresholds via `ci/quality_gate.py` — failing the build if a detector finds too little or too much. Reports are uploaded as downloadable workflow artifacts.

Reports are written as timestamped Markdown files so every run is traceable and comparable over time.

---

## Architecture

```
data-quality-agent/
├── agent/
│   ├── runner.py               # CLI orchestrator — task selection, pipeline, HTML dashboard
│   ├── suggest_rules.py        # Suggest rules from the dictionary for review
│   ├── rule_vocabulary.yaml    # Domain terms → rules (hour 0–23, NPS 0–10, ISO codes …)
│   ├── sampling.py             # The row sample every task reads (random, stratified, head)
│   ├── fullscan.py             # execution.backend: duckdb — every row, CSV or Parquet
│   ├── report/
│   │   ├── html_report.py      # Combines all task reports into a single HTML dashboard
│   │   └── json_report.py      # Machine-readable run record (data_quality_run_*.json)
│   ├── review/
│   │   └── reviewer.py         # Interactive terminal review loop + dictionary fix
│   └── tasks/
│       ├── base_task.py            # Abstract base class (BaseTask, RunContext, TaskResult)
│       ├── data_dictionary.py      # Coverage + type consistency checks
│       ├── missing_values.py       # Null profiling
│       ├── data_types.py           # Semantic type, cardinality, stats, sample values
│       ├── impossible_values.py    # Domain rule evaluation: range, date order, logic
│       ├── invalid_entries.py      # Enum, regex, placeholder, whitespace checks
│       ├── outliers.py             # IQR + Z-score + temporal outlier detection
│       ├── categorical_cleaning.py # Case variants, fuzzy near-duplicates, low-frequency
│       ├── duplicate_rows.py       # Exact, near and key-based duplicate rows
│       ├── referential_integrity.py # Orphan keys and cardinality across CSVs
│       └── llm_dedup.py            # Optional LLM semantic deduplication (claude-haiku)
├── ci/
│   ├── generate_ci_data.py     # Synthetic CSV + planted-defect manifest for GitHub Actions
│   ├── ci_agent_config.yaml    # CI-specific agent config
│   ├── check_recall.py         # Fails CI if a planted defect is missing from the run record
│   └── quality_gate.py         # Fails CI if run-record totals fall outside min/max ranges
├── config/
│   └── agent_config.yaml       # Default thresholds and paths — no code changes to reconfigure
├── knowledge/
│   └── knowledge_base.py       # learnings.json; suppression within tolerance of the accepted level
├── tests/                      # pytest: unit, precision, adversarial, property-based (hypothesis)
├── projects/
│   └── new_project_template/   # Copy this to create an isolated per-project config
├── outputs/
│   └── reports/                # Timestamped Markdown + HTML reports written here
└── Documentation/
    └── SaaS_Support_Contact_Data_Dictionary.md  # Sample dictionary (fictional dataset)
```

---

## Setup

```bash
git clone https://github.com/guiarpi/data-quality-agent.git
cd data-quality-agent/data-quality-agent
python -m venv .venv
source .venv/bin/activate       # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Note the doubled path: the repository root contains a folder of the same name,
and the runner must be invoked from the inner one.

To see the agent produce reports immediately — no dataset required — generate
the bundled synthetic data and run every check against it:

```bash
python ci/generate_ci_data.py
python -m agent.runner --config ci/ci_agent_config.yaml
```

[QUICKSTART.md](QUICKSTART.md) walks through this in detail, adds a real-world
public dataset, and covers the common first-run errors.

---

## Configuration

Edit `config/agent_config.yaml`. The file is organised into sections — one per task plus two global sections:

**`data_dictionary`** (core — required for all tasks)

| Key | Description | Default |
|---|---|---|
| `csv_path` | Path to the CSV file to validate (relative to `data-quality-agent/` or absolute) | — |
| `dictionary_path` | Path to the markdown data dictionary (pipe table: Variable, Definition, Data Type) | — |
| `sample_rows` | Rows to sample from the CSV — keeps large files tractable | `50000` |
| `case_insensitive_column_match` | Match dictionary names to CSV headers ignoring case | `true` |
| `inconsistency_threshold` | Min fraction of non-null values violating declared type before flagging | `0.05` |
| `reports_dir` | Output directory for timestamped Markdown + HTML reports | `outputs/reports` |
| `knowledge_base_path` | Path to the learnings JSON file | `knowledge/learnings.json` |

**Other sections** (all optional — sensible defaults apply if omitted):
`missing_values` · `data_types` · `impossible_values` · `invalid_entries` · `outliers` · `categorical_cleaning` · `duplicate_rows` · `referential_integrity` · `datasets` · `html_report` · `json_output` · `trends` · `llm_dedup` · `rule_suggestion` · `knowledge_base` · `sampling` · `execution` · `review`

**Review in the terminal or in a file.** `review.mode: file` writes findings needing a decision to `pending_review.yaml`; set `decision`, `note` and `reviewer` (in a pull request, if you like) and the next run applies them. Every learning records who decided.

**Samples represent the whole file.** `sampling.method` is `random` by default (seeded, read in chunks so large files never load in full), `stratified` to take an equal share per stratum of a column such as `created_date` by month, or `head` for the first rows. Every report header states the method, seed and rows sampled. Only empty cells count as null, so strings like `N/A` reach the placeholder check; list strings in `sampling.na_values` to treat them as null.

**Or check every row.** `execution.backend: duckdb` (or `python -m agent.runner --backend duckdb`) reads the whole file with [DuckDB](https://duckdb.org) — free, open-source, in-process (`pip install duckdb`) — instead of a sample, for CSV and Parquet files, including files larger than memory. DuckDB copies the file once into a temporary on-disk database; each check then loads only the complete columns it needs and runs its usual code on them, so the finding types are the same and the counts cover every row. On a file no larger than the sample, both backends give identical results; CI checks that on every push (`ci/compare_backends.py`). Without the `duckdb` package the run warns and uses the sample. Parquet input (`csv_path: data.parquet`) also needs `duckdb` and is read as if exported to CSV. A full scan is slower (on 500,408 NYC 311 rows, 299 s against 15 s for the sample) but counts what a sample misses, above all duplicate pairs: see [the case study](CASE_STUDY.md#every-row-against-a-sample-duckdb-backend).

**Accepted findings are tied to their size.** A false positive is suppressed only while it stays within the level recorded at review time plus a tolerance (`knowledge_base.tolerance`, e.g. `high_null: 0.10`). If it gets meaningfully worse it is reported again as "previously accepted, now worse", showing both values. An optional `review_after_days` brings accepted findings back for re-review.

See the inline comments in `config/agent_config.yaml` for every key and its default.

---

## Running the agent

```bash
cd data-quality-agent
python -m agent.runner
```

The runner prompts for task selection:

```
Press Enter    → run all tasks
missing_values → run only the missing values check
-data_dictionary → run all tasks except the dictionary check
```

For non-interactive / CI runs, the prompt is skipped and all tasks execute automatically.

Custom config path:

```bash
python -m agent.runner --config /path/to/agent_config.yaml
```

---

## Output

Each run writes timestamped files to `outputs/reports/` (or the `reports_dir` configured for each task):

```
data_dictionary_report_YYYYMMDD_HHMMSS.md
missing_values_report_YYYYMMDD_HHMMSS.md
data_types_report_YYYYMMDD_HHMMSS.md
impossible_values_report_YYYYMMDD_HHMMSS.md
invalid_entries_report_YYYYMMDD_HHMMSS.md
outliers_report_YYYYMMDD_HHMMSS.md
categorical_cleaning_report_YYYYMMDD_HHMMSS.md
duplicate_rows_report_YYYYMMDD_HHMMSS.md
referential_integrity_report_YYYYMMDD_HHMMSS.md
data_quality_dashboard_YYYYMMDD_HHMMSS.html   ← combined dashboard
data_quality_run_YYYYMMDD_HHMMSS.json         ← machine-readable run record
```

Each Markdown report is self-contained — readable in any editor, committable to git, and diffable across runs. The HTML dashboard combines all reports into a single page with KPI cards and sidebar navigation.

The JSON run record holds the same results for tools: run time, a hash of the config, how the sample was drawn, and for each task its summary counts, suppressed and resurfaced counts, and structured findings (schema in `agent/report/json_report.py`). The CI quality gate and recall check read it instead of parsing Markdown. Set `json_output.enabled: false` to turn it off.

**Trends.** From the second run of the same CSV, each run is compared with the previous one. Every task report gains a "Changes since last run" table: which metrics moved (null rates, violation and outlier rates, distinct counts, issue counts), new and resolved findings, columns added or removed, and detected type changes. Moves of 50% or more, and of at least 1 point (or 1 for counts), are marked as alerts; both limits are configurable under `trends:`. The dashboard shows the changes as small charts over the last 10 runs. `python ci/quality_gate.py --max-trend-alerts 0` fails a run that raised any alert, for scheduled jobs that keep their history.

---

## Type checking logic

The dictionary's `Data Type` column is mapped to a coarse category:

| Category | Check applied |
|---|---|
| Boolean | Non-null values must match true/false, yes/no, or 0/1 (case-insensitive) |
| Integer/Number | Integer dtypes pass; object columns checked with `pd.to_numeric`; float columns checked for whole-number values |
| Timestamp | `pd.to_datetime` applied to non-null sample; high parse failure rate is flagged |
| String/Text | Coarse type only; all-null handling is owned by the missing-values task |

Unrecognised `Data Type` text is listed under inconsistencies with a note that the type could not be mapped.

---

## Sample data dictionary

A fictional B2B SaaS customer support contact dictionary (`Documentation/SaaS_Support_Contact_Data_Dictionary.md`) is included to demonstrate the agent on a realistic schema — 60+ columns spanning Booleans, Timestamps, Integers, and Strings across contact routing, agent performance, AI deflection, and customer sentiment fields.

To use your own dictionary, update `dictionary_path` in `agent_config.yaml`. The dictionary must be a Markdown pipe table with at minimum `Variable` and `Data Type` columns.

---

## Roadmap

- [x] Data dictionary coverage & type consistency
- [x] Missing values profiling
- [x] Data type profiling (semantic type inference, cardinality, uniqueness, min/max, sample values)
- [x] Impossible values — range checks, date ordering, logical dependency rules
- [x] Invalid entries — enum checks, regex patterns, placeholder detection, whitespace anomalies
- [x] Outlier detection — IQR + Z-score on numeric columns, temporal outliers on timestamps
- [x] Categorical cleaning — case variants, fuzzy near-duplicates, low-frequency categories

- [x] HTML dashboard — single self-contained HTML file per run combining all task reports with KPI cards, sidebar navigation, and styled tables
- [x] LLM-assisted semantic deduplication — optional claude-haiku-4-5 call to assess fuzzy near-duplicate label pairs with data dictionary context (opt-in via config + `ANTHROPIC_API_KEY`)
- [x] CI/CD — GitHub Actions workflow that generates synthetic data, runs all tasks, and enforces configurable quality gate thresholds

- [x] Duplicate row detection — exact, near and key-based
- [x] Referential integrity checks across multiple CSV files
- [x] Rule suggestion from the data dictionary, with a dry run and human approval
- [x] Full-file execution with DuckDB, for CSV and Parquet (replaces the planned warehouse-native execution: no paid warehouses)

---

## Collaboration

Initial architecture and planning by [Sean McIver](https://github.com/seanmciv) (AI Lead). Agent development, task implementation, and documentation by [Guilherme Arpi](https://github.com/guiarpi).

---

## Tech stack

- **Python** — pandas, PyYAML, markdown, anthropic (optional)
- **Output** — Markdown reports (timestamped) + single-file HTML dashboard + JSON run record
- **Config** — YAML (zero code changes to reconfigure for a new dataset)
