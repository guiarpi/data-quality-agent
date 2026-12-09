# Quickstart

Get the Data Quality Agent running and producing reports in about two minutes —
no data download required for the first run.

Every command below has been executed end-to-end against a clean copy of this
repository. Copy them one block at a time.

---

## Before you start

You need **Python 3.10 or newer**. Check:

```bash
python3 --version
```

> **The single most common mistake:** almost every command in this guide must be
> run from the **inner** `data-quality-agent/` directory, not the repository
> root. The repository root also contains a folder called `data-quality-agent`,
> so the path you want looks doubled — that is correct and intentional.
>
> If you see `ModuleNotFoundError: No module named 'agent'`, you are in the
> wrong directory. Jump to [Troubleshooting](#troubleshooting).

---

## Step 1 — Get the code

```bash
git clone https://github.com/guiarpi/data-quality-agent.git
cd data-quality-agent/data-quality-agent
```

That second `cd` is the doubled path described above. Confirm you are in the
right place — you should see an `agent` folder listed:

```bash
ls
```

Expected output includes: `agent`, `ci`, `config`, `knowledge`, `requirements.txt`

---

## Step 2 — Install dependencies

Using a virtual environment (recommended, keeps things isolated):

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Prefer to skip the virtual environment? This works too:

```bash
pip install pandas PyYAML markdown
```

Three packages are required: `pandas`, `PyYAML`, `markdown`. Two are optional:
`duckdb` (free) checks every row instead of a sample and reads Parquet files
(see "Check every row" below), and `anthropic` is only needed for the paid
LLM feature in Step 5.

---

## Step 3 — First run, no download needed

The repository ships a generator that builds a 2,000-row synthetic dataset with
data quality problems deliberately planted in it. This is the fastest way to see
the agent work.

**Generate the data:**

```bash
python3 ci/generate_ci_data.py
```

Expected output:

```
Generated 2,000 rows → ci/outputs/contacts_ci.csv
Generated 49 agents → ci/outputs/agents_ci.csv
Wrote 50 planted defects → ci/outputs/planted.json
```

`planted.json` is the answer key: every defect the data is known to contain,
with the task that should find it.

**Run all nine checks:**

```bash
python3 -m agent.runner --config ci/ci_agent_config.yaml
```

When run in an interactive terminal, you will first be asked which tasks to run.
**Press Enter** to run all of them.

You should then see nine blocks scroll past, one per task, ending with a line
pointing at the HTML dashboard.

**Open the dashboard:**

```bash
open ci/outputs/reports/data_quality_dashboard_*.html      # macOS
# xdg-open on Linux, start on Windows
```

You now have a single self-contained HTML page with KPI cards, a sidebar, and
every finding from all nine tasks.

### What the agent should find

The synthetic data has known problems planted in it, at least one for every
task, so you can confirm the agent is working correctly:

| Task | What it should report |
|---|---|
| `data_dictionary` | 13 columns missing a dictionary definition; 3 type inconsistencies |
| `missing_values` | 37 columns profiled; 4 high-null; 1 always-null (`AGENT_SITE`) |
| `data_types` | 37 columns profiled and classified by semantic type |
| `impossible_values` | 3 of 4 rules violated — NPS of 11, CSAT of 0, a negative wait time |
| `invalid_entries` | 2 rule violations (channel `sms`, month `2024/03`); 1 column with placeholders (`TBD`); 1 with whitespace |
| `outliers` | 1 numeric column with outliers (`WAIT_TIME_SEC` = 99999); 1 timestamp column with a 1999 date |
| `categorical_cleaning` | 3 columns with case variants; 3 with near-duplicate pairs, 1 of them found by semantic matching (`T1` = `Tier 1`); 1,050 look-alike pairs dismissed (IDs such as `AGT-021` / `AGT-031`, and `Resolved` / `Unresolved`); 4 with low-frequency categories |
| `duplicate_rows` | 3 exact duplicate rows; 1 near duplicate (`CHANNEL` `email` / `EMAIL`); 4 rows reusing a `CONTACT_ID` |
| `referential_integrity` | Contacts checked against `agents_ci.csv`: 78 contacts and 42 previous-agent references point at `AGT-049` / `AGT-050`, which it does not list; `AGT-007` is listed twice |

The headline result is `categorical_cleaning`: it should catch that `Email`,
`email` and `EMAIL` are the same value, and likewise `chat` and `Chat`.

**Optional — run the CI checks.** The recall check confirms the agent found
every planted defect, naming any it missed:

```bash
python3 ci/check_recall.py
```

Expected: `Recall check: 53/53 planted defects detected` and exit code 0.

The quality gate reads the run record the agent wrote
(`ci/outputs/reports/data_quality_run_*.json`) and checks each task's totals
against a minimum and a maximum, so it fails if the agent finds too little as
well as too much:

```bash
python3 ci/quality_gate.py
```

Expected: `Quality gate: 22 checks, 0 failure(s)` and exit code 0.

**Optional — the same run reading every row with DuckDB** (`pip install duckdb`).
The CI file has 2,000 rows, no more than `sample_rows`, so the pandas sample
already holds every row and the two backends must agree exactly:

```bash
python3 -m agent.runner --config ci/ci_agent_config.yaml --backend duckdb
python3 ci/check_recall.py && python3 ci/quality_gate.py
python3 ci/compare_backends.py
```

Expected: the report headers say `all 2,000 rows (full file, DuckDB backend)`,
the same recall and gate results as above, and `Backends agree on all 9 tasks.`

**Optional — run the test suite:**

```bash
pip install -r requirements-dev.txt
python3 -m pytest
```

Expected: `871 passed`, in a few seconds.

---

## Step 4 — Run against real public data

Now point the agent at a genuinely messy real-world dataset: [NYC 311 Service
Requests][nyc311], roughly 24 million rows, updated daily. A ready-made data
dictionary and config are bundled in `examples/nyc311/`.

**Download a representative sample.** The bundled script picks random
30-minute windows across the last 12 complete months and downloads every
request in each, stopping at about 50,000 rows. Note the `cd` moves you to the
example folder and back — run this as one block:

```bash
cd ../examples/nyc311 && python3 download_sample.py && cd ../../data-quality-agent
```

The file is about 41 MB. Requests run one at a time; the run behind the case
study took 23 minutes.

> Why not a single `curl ...?$limit=50000`? The API returns the newest records
> first, so that file covers only the last few days. The script also uses the
> API's snake_case headers (`unique_key`, `created_date`), which match the
> bundled dictionary; the portal's Export button returns Title Case headers,
> which will not.

**Run the agent:**

```bash
python3 -m agent.runner --config ../examples/nyc311/agent_config.yaml
```

Reports are written to `examples/nyc311/reports/`.

### What to look for

On the year-wide sample behind [CASE_STUDY.md](CASE_STUDY.md) the agent found:

- **Midnight-truncated timestamps** — `resolution_action_updated_date` earlier
  than `created_date` in 2.5% of rows, mostly HPD and recent requests
- **Placeholder values** — `Unspecified`, `N/A` and `UNKNOWN` in 11 columns;
  non-null strings that are functionally missing
- **Padded addresses** — double spaces such as `EAST   94 STREET` in 9.2% of
  street names
- **High-null columns** — the taxi and bridge/highway fields only apply to
  specific complaint types, so they are empty for most rows

That last category is a good illustration of why the review loop exists: those
columns are not *wrong*, they are conditional. Mark them as false positives once
and they stay suppressed on every future run.

For findings that have a size — a null rate, a violation rate, a count of
category variants — accepting one means "this is fine *at this level*". The
level is saved with your decision, and if a later run finds it meaningfully
worse (by default, 10 percentage points more nulls or 5 more points of rule
violations) the finding comes back, labelled **"Previously accepted, now
worse"** with both values. Tolerances are set in the `knowledge_base:` section
of the config.

### Reviewing in a file instead of the terminal

By default the review loop prompts in the terminal after each run (and is
skipped when there is no terminal, as in CI). To review asynchronously — or
through a pull request — set this in your config:

```yaml
review:
  mode: file
```

Each run then writes the findings that still need a decision to
`pending_review.yaml`, next to the knowledge base:

```
[review] 74 finding(s) awaiting a decision in …/pending_review.yaml
```

Fill in `decision`, `note` and `reviewer` for the ones you have an answer for:

```yaml
- id: missing_values:high_null:AI_CONVERSATION_SUMMARY
  task: missing_values
  column: AI_CONVERSATION_SUMMARY
  issue: high_null
  detail: Column is 83.4% null (threshold exceeded)
  observed_value: 0.8335
  decision: accept        # accept | reject | exception | skip
  note: Summaries only exist for AI-handled contacts
  reviewer: ana
```

The next run applies the decisions *before* the checks run, so an accepted
finding is already suppressed in that run, and removes them from the file:

```
[review] Applied 1 decision(s) from …/pending_review.yaml; 73 still pending
```

Each learning records who decided (`reviewed_by`) and how (`review_source`).
Undecided entries, and notes you have typed without a decision yet, are kept.
An unrecognised decision is reported and left in place rather than guessed at.

---

**See what changed between runs.** Run the agent a second time on the same
CSV. Each report then ends with "Changes since last run", and the dashboard
opens with a Trends section. On unchanged data it reports no changes; edit the
CSV (blank out part of a column, add a column) and run again to see alerts.

## Step 5 — Optional and paid: LLM-assisted deduplication

**You can skip this step.** Everything above is free and complete without it.
This option calls the paid Claude API, so it is off by default, CI never
enables it, and the project's own development does not use it.

The categorical cleaning task can send near-duplicate label pairs to Claude,
along with the column's dictionary definition, to judge whether two labels mean
the same thing.

```bash
pip install anthropic
export ANTHROPIC_API_KEY="sk-ant-..."
```

Then set `enabled: true` under `llm_dedup` in whichever config you are using.

Each pair costs a small Haiku call; `max_pairs_per_column` caps the calls per
column, failed ones included. If the key or package is missing, the agent
silently falls back to plain string similarity rather than failing; if a call
fails or the answer can't be read, that pair is marked "uncertain".

**Check the model's judgement before relying on it.** `ci/eval_llm_dedup.py`
asks the configured model about 42 human-labelled pairs (21 same, 21 different,
16 deliberately hard) and reports how often it agrees:

```bash
python3 ci/eval_llm_dedup.py --fake   # free: checks the script, always answers "same"
python3 ci/eval_llm_dedup.py          # 42 real API calls (paid)
```

The always-"same" fake scores 50% agreement, which is the floor to beat. Each
run writes the model that answered and the scores to `ci/outputs/llm_eval/`.

---

## Using your own data

1. Write a data dictionary as a Markdown pipe table with at minimum `Variable`
   and `Data Type` columns. See `examples/nyc311/NYC_311_Data_Dictionary.md` for
   a complete worked example.
2. Copy the project template:

   ```bash
   cp -r projects/new_project_template projects/my_project
   ```

3. Edit `projects/my_project/agent_config.yaml` — set `csv_path` and
   `dictionary_path`.
4. Let the agent suggest rules from your dictionary, then review them:

   ```bash
   python3 -m agent.suggest_rules --config projects/my_project/agent_config.yaml
   ```

   It reads ranges ("(0–10)"), closed value lists ("(email, chat, phone)") and
   formats ("YYYY-MM") from the definitions, adds rules a reader knows from
   what a value is (an hour of the day is 0–23, an NPS 0–10) from a free,
   editable vocabulary (`rule_suggestion.vocabulary`), tries each rule on a sample of
   your CSV, and writes `suggested_rules_<timestamp>.yaml` showing what each
   rule would flag. Nothing is added to your config. Set `accept: true` on
   the rules you want, then print them as a snippet to paste under
   `impossible_values:` / `invalid_entries:`:

   ```bash
   python3 -m agent.suggest_rules --accepted projects/my_project/outputs/suggestions/suggested_rules_<timestamp>.yaml
   ```

   On the CI config from Step 3 it suggests 9 rules and lists 5 the config
   already has; 3 of the 9 are marked because they would flag a quarter or
   more of the values, since the synthetic data uses different labels from
   the dictionary. `--llm` also asks Claude; it is paid and needs the API key
   from Step 5. Add the rules the dictionary can't express (date
   order, conditional nulls) by hand.
5. Run it:

   ```bash
   python3 -m agent.runner --config projects/my_project/agent_config.yaml
   ```

To check every row rather than a sample, add `--backend duckdb` (or set
`execution.backend: duckdb` in the config). It needs `pip install duckdb`, works
for files larger than memory, and also reads Parquet: point `csv_path` at a
`.parquet` file.

Each project keeps its own `learnings.json`, so false-positive decisions made on
one dataset never leak into another.

Recognised `Data Type` values are `Boolean`, `Integer`, `Number`, `Timestamp`,
`String` and `Text`. Anything else is reported as an unmappable type rather than
silently ignored.

---

## Troubleshooting

**`ModuleNotFoundError: No module named 'agent'`**

You are in the wrong directory. The runner must be invoked from the inner
`data-quality-agent/` folder. Check with `ls` — you should see an `agent`
folder. If you see a folder named `data-quality-agent` instead, go one level
deeper with `cd data-quality-agent`.

**`CSV not found:` / `Data dictionary not found:`**

The agent tells you the exact path it tried and which config key to fix.
Relative paths in a config are resolved against the inner
`data-quality-agent/` directory, not your current working directory.

**`cd: no such file or directory`, then later commands fail strangely**

If a `cd` fails, subsequent commands still run — in whatever directory you were
already in. This can drop downloads and copies in unexpected places. Chain
commands with `&&` so a failed `cd` stops the rest:

```bash
cd ../examples/nyc311 && python3 download_sample.py
```

**`ModuleNotFoundError: No module named 'pandas'` (or `yaml`, or `markdown`)**

Dependencies are not installed, or your virtual environment is not active.
Re-run Step 2. If you used a venv, activate it first with
`source .venv/bin/activate`.

**The task selection prompt never appears**

By design. The prompt only shows in an interactive terminal; when output is
piped or redirected, or in CI, all tasks run automatically.

**`CSV contains no data rows`**

The file was found but has only a header. A truncated or failed download is the
usual cause — check the file size and download again.

---

## Where things end up

| Path | Contents |
|---|---|
| `data-quality-agent/outputs/reports/` | Default output — timestamped Markdown reports, the HTML dashboard and the JSON run record |
| `data-quality-agent/ci/outputs/reports/` | Output from the synthetic CI run in Step 3 |
| `examples/nyc311/reports/` | Output from the NYC 311 run in Step 4 |
| `data-quality-agent/knowledge/learnings.json` | Human-reviewed false positives, created after your first review session |
| `…/pending_review.yaml` | Findings awaiting a decision, with `review.mode: file` (next to the knowledge base) |
| `…/suggestions/suggested_rules_*.yaml` | Rules suggested from the dictionary, waiting for review (`rule_suggestion.output_dir`) |

Reports are timestamped rather than overwritten, so runs stay comparable over
time and diff cleanly in git.

[nyc311]: https://data.cityofnewyork.us/Social-Services/311-Service-Requests-from-2010-to-Present/erm2-nwe9
