# CLAUDE.md — Data Quality Agent

Project rules and context for Claude Code. Read this before changing anything.

## What this is

A dataset-agnostic Python agent that validates a CSV against a Markdown data
dictionary using nine checks, with a human review loop whose decisions are
stored in a knowledge base so confirmed false positives are suppressed on later
runs.

## Layout — the doubled path is intentional

```
data-quality-agent/              ← repo root (README, QUICKSTART, CASE_STUDY, examples/)
└── data-quality-agent/          ← Python package root — RUN ALL COMMANDS FROM HERE
    ├── agent/runner.py          ← CLI entry point; tasks registered in TASK_FACTORIES
    ├── agent/tasks/             ← one BaseTask subclass per check
    ├── agent/report/            ← HTML dashboard
    ├── agent/review/            ← interactive review loop
    ├── knowledge/               ← KnowledgeBase (learnings.json)
    ├── ci/                      ← synthetic data generator, CI config, quality gate
    └── roadmap/                 ← design docs and the backlog
```

Running from the repo root fails with `ModuleNotFoundError: No module named 'agent'`.

## Commands (from the inner `data-quality-agent/` directory)

```bash
pip install -r requirements-dev.txt                            # runtime + pytest + mutmut
python -m pytest                                               # 749 tests, a few seconds
HYPOTHESIS_PROFILE=dev python -m pytest tests/test_properties.py  # 1,000 random tables
python ci/generate_ci_data.py                                  # seeded synthetic CSV
python -m agent.runner --config ci/ci_agent_config.yaml        # all 9 tasks
python -m agent.runner --config ci/ci_agent_config.yaml --backend duckdb  # same, every row via DuckDB
python ci/compare_backends.py                                  # both backends found exactly the same
python ci/check_recall.py                                      # every planted defect in the run record
python ci/quality_gate.py                                      # CI thresholds (min and max), from the JSON
python -m agent.runner --config ../examples/nyc311/agent_config.yaml   # real data (needs nyc311.csv)
python -m mutmut run && python ci/mutation_score.py            # mutation score, ~1 h (nightly in CI)
python ci/eval_llm_dedup.py --fake                             # LLM eval offline; never run it without --fake (paid API)
python -m agent.suggest_rules --config ci/ci_agent_config.yaml # rule suggestions from the dictionary (never --llm: paid API)
python ci/eval_rule_suggestion.py --deterministic             # rule-suggestion eval offline (--fake too); never without one (paid API)
python ci/eval_rule_suggestion.py --deterministic --set holdout  # F3 vocabulary on its held-out rows
python ci/eval_semantic_dedup.py                               # free semantic dedup vs string similarity (held-out and seen pairs)
```

A healthy run: all tests pass, 9/9 tasks complete, zero warnings with
`python -W always`, the recall check and quality gate both exit 0 (after each
backend), `ci/compare_backends.py` exits 0, and an HTML dashboard is written.

## Architecture

- Every check implements `BaseTask` (`name`, `run(ctx) -> TaskResult`).
  `RunContext` carries `base_dir`, `config`, `sample_df` (the primary CSV),
  `sampling`, and `frames` (samples of the other CSVs under `datasets:`, used by
  referential_integrity). A check that needs every row of some columns, not a
  sample, uses `agent.sampling.load_columns`. With `execution.backend: duckdb`
  (`agent/fullscan.py`), `sample_df` and `frames` are `FullFrame`s: every row,
  loaded a column at a time. A check may use only `df.columns`, `len(df)`,
  `df[col]` and `df[[cols]]` on them (anything else raises); `duplicate_rows`
  uses `FullFrame.select`/`take`. `tests/test_fullscan.py` runs every task
  under both backends and requires identical findings. `TaskResult` carries
  `ok`, `message`, `findings`, `report_path`, `raw_findings`.
- New checks: add one class and one entry in `TASK_FACTORIES` in `runner.py`, then
  the parts that read its findings by task name: issue types in `MEASURES` /
  `DEFAULT_TOLERANCES`, `build_review_queue` (reviewer.py), `_card_metrics`
  (html_report.py), `metrics_of` / `findings_of` (trends.py), CI plants, recall
  checkers and gate thresholds. P2.3 (duplicate_rows) is the worked example.
- Each run writes `data_quality_run_<stamp>.json` (`agent/report/json_report.py`,
  schema version 1). CI checks read it, never the Markdown. Renaming a
  `TaskResult.findings` key breaks `ci/quality_gate.py` THRESHOLDS; bump
  `SCHEMA_VERSION` when a record field is renamed or removed.
- Trends (`agent/report/trends.py`) compare the run with the previous record of
  the same CSV in the reports folder. A new metric or finding for trends goes
  in `metrics_of` / `findings_of`; names ending in `rate` are fractions 0–1.
- Suppression goes through `kb.check(column, issue_type, magnitude)` and the
  finding carries `observed_value` and `previously_accepted`. A new issue type
  with a size needs an entry in `MEASURES` and `DEFAULT_TOLERANCES` in
  `knowledge/knowledge_base.py`; without a magnitude it is suppressed forever.
- All behaviour is configured in YAML. Do not hard-code columns, thresholds or
  paths in Python.
- Optional dependencies (the `anthropic` package, API keys) must fall back
  gracefully — they must never be able to break the core pipeline.
- LLM code takes its client as a parameter (`assess_pairs(..., client=)`).
  Tests use a fake client and never call the network.
- **Nothing may cost money.** No paid APIs, no paid warehouses or services
  (owner's decision, 3 December 2026). The LLM options stay optional and off;
  never run `--llm`, a live eval, or anything that needs an API key. Prefer
  free, local tools (deterministic code, DuckDB).

## Known pitfalls — already fixed once, do not reintroduce

- `pd.to_datetime` must always use `errors="coerce", format="mixed", utc=True`.
  Without `utc=True`, mixed UTC offsets give object dtype and `.dt` crashes.
- Read data only through `agent.sampling.load_sample` (or `agent.fullscan.load_data`,
  which picks the backend); never `pd.read_parquet`: Parquet is read as text via DuckDB.
  For CSVs, a plain `pd.read_csv`
  reads the first rows (skewed for sorted files) and turns `N/A`, `NULL`,
  `None` into NaN, hiding placeholders. Tasks use `ctx.sample_df`.
- `is_numeric_dtype` is true for booleans: check `is_bool_dtype` first.
- Never test `dtype == object` to find text columns: pandas 3 reads text as the
  `str` dtype, so the check skips them all. Use `agent.tasks.dtypes.is_text_dtype`.
- Never call `int()` on a float without guarding NaN and infinity.
- Never build a row or key as one string with a NUL (`\0`) separator or
  marker: pandas 2 truncates strings at NUL when grouping, counting distinct
  values or hashing, so unrelated rows compare equal. Group on the columns
  (`duplicate_rows._row_ids`).
- `mutmut run "<pattern>"` (a partial run) resets every other mutant to
  "not checked". Score only after a full `python -m mutmut run`;
  `ci/mutation_score.py` refuses an incomplete run.
- Never call `duckdb.sql()` / `duckdb.query()` (the shared default connection),
  in code or tests: open a connection with `duckdb.connect()` and close it.
  mutmut runs each mutant in a forked process, and a fork made after the
  default connection was used hangs on its next query. Every such mutant then
  "times out", which counts as caught: the score rises while testing nothing.
- Shared module-level config dicts in tests must be deep-copied before a test
  changes them: mutmut runs tests in a different order and exposed one leak.
- `runner.py` and `reviewer.py` skip interactive prompts when stdin isn't a
  terminal. Piping input does not exercise them — test review logic with
  `ScriptedReviewSource` or `review.mode: file` instead.

## Backlog

The single source of truth is `data-quality-agent/roadmap/future_enhancements.md`.
Items have IDs (P0.1, P0.2 … P3.2) and are ordered by priority.

- Work on **one item per session**, in priority order, unless told otherwise.
- Check its prerequisite column first. If a prerequisite isn't done, stop and say so.
- When an item is finished, mark it done in both `future_enhancements.md` and the
  table in `roadmap/README.md`, with the commit hash.

## Keep documentation in sync — these numbers are checked by readers

- `ci/generate_ci_data.py` uses a fixed seed (`SEED = 42`), so its output is
  identical every run and `QUICKSTART.md` ("What the agent should find", under
  Step 3) states **exact** findings. Any change to planted data, sampling or a
  detector that alters those numbers must update that table in the same commit.
- Changing default sampling (backlog P0.3) also changes `CASE_STUDY.md` figures.
  Re-run NYC 311 and update them, or note clearly that they came from the older
  first-rows sample.
- Never state a number in docs that wasn't produced by an actual run.

## Verification — required before calling an item done

1. `python -m pytest` passes, and the full CI command sequence above runs
   cleanly with `python -W always`. New behaviour gets tests in `tests/`:
   unit tests in `test_detectors.py`, and a clean-data case in
   `test_precision.py` if the change could create false positives. Test data
   lives as code in `tests/fixtures.py` — never as committed CSV files.
2. For any change to a detector or the gate: deliberately break the relevant
   detector, confirm CI or a test now **fails**, then restore it. Run these
   experiments with `python -B` (or `PYTHONDONTWRITEBYTECODE=1`): restoring a
   file within the same second can leave a stale `.pyc` of the broken version.
   A check that has never been seen to fail is not trusted.
3. Report what you ran and the actual output — not "should work".

## Git rules

- One item per branch: `feature/p0-1-ground-truth-gate`. Small commits with
  descriptive messages.
- Run `git pull --rebase origin main` before pushing — the owner sometimes edits
  on GitHub's website.
- Never force-push. Never rewrite pushed history.
- Before committing, run `git status` and confirm none of these are staged:
  `_private/`, any `*.csv`, generated reports (`outputs/reports/*.md|html`,
  `ci/outputs/reports/*`, `examples/nyc311/reports/*`), `learnings.json` from
  real runs, `.venv/`.
- Ask before pushing to `main`.

## Out of scope — do not build

Auto-fixing findings, a web UI, streaming validation, anything paid. See the "Explicitly out of
scope" section of the backlog for the reasoning.
