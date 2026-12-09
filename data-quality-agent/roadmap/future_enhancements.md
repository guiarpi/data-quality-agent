# Future Enhancements

**Status:** Done: the P0, P1 and P2 tiers, P3.1, and the free-cost plan
(F1–F7), which supersedes P3.2.

> **Free-cost decision (3 December 2026).** The project must cost nothing to
> run: no paid APIs and no paid warehouses. The LLM features stay optional and
> off; their live evaluations are not planned. Work that needed money is
> replaced by free, local alternatives in [the F tier](#f--free-cost-plan).

All seven validation tasks (`v1`–`v7`) and the three shipped enhancements (HTML
dashboard, LLM semantic deduplication, CI/CD) are complete. This backlog
captures the next steps, ordered by priority, each scoped with subtasks, effort,
impact and expected outcome so any item can be picked up cold.

Estimates are in focused working hours, assuming familiarity with the
`BaseTask` / `RunContext` / `TaskResult` architecture.

> **Revision note.** This version reorders the backlog after a review found that
> the agent can be **silently wrong**: a deliberately broken build still passed
> CI (see [P0.1](#p01--ground-truth-manifest-and-two-sided-quality-gate)). Three
> correctness issues now come first, and the test strategy has been expanded
> from unit tests alone into a full approach to testing an agent.

---

## How priority is assigned

| Tier | Meaning | Rule of thumb |
|---|---|---|
| **P0** | The agent can produce wrong results without anyone noticing | Fix before trusting any new finding |
| **P1** | The test foundation that makes every later change safe | Do before adding capability |
| **P2** | New capability with high analytical value | Do once P0–P1 are in place |
| **P3** | Large bets with high effort or high risk | Do last, only with P1 complete |

## Priority overview

| ID | Enhancement | Effort | Impact | Risk | Prerequisite |
|---|---|---|---|---|---|
| ~~**P0.1**~~ | ✅ **Done** (`0b19adb`) — Ground-truth manifest and two-sided quality gate | 3–4 h | **Critical** | Low | — |
| ~~**P0.2**~~ | ✅ **Done** (`98995e7`) — Make suppression react when a problem gets worse | 3–4 h | **Critical** | Medium | — |
| ~~**P0.3**~~ | ✅ **Done** (`e0751c2`) — Representative sampling | 3–4 h | High | Low | — |
| ~~**P1.1**~~ | ✅ **Done** (`6d84df9`) — Core test suite: unit, clean-data precision, property-based | 6–8 h | High | Low | P0.1 |
| ~~**P1.2**~~ | ✅ **Done** (`62a085c`) — Learning-loop tests and file-based review | 4–6 h | High | Medium | — |
| ~~**P1.3**~~ | ✅ **Done** (`1acd3b1`) — Mutation testing in CI | 2–3 h | Medium | Low | P0.1, P1.1 |
| ~~**P1.4**~~ | ✅ **Done** (`f93d4d6`) — LLM component: injectable client, contract tests, eval set | 3–4 h | Medium | Low | — |
| ~~**P2.1**~~ | ✅ **Done** (`9e7ee3d`) — Machine-readable (JSON) report output | 2–3 h | Medium | Low | — |
| ~~**P2.2**~~ | ✅ **Done** (`4141406`) — Trend tracking across runs | 5–7 h | High | Medium | P2.1 |
| ~~**P2.3**~~ | ✅ **Done** (`6353880`) — Duplicate row detection | 3–4 h | Medium | Low | P1.1 |
| ~~**P2.4**~~ | ✅ **Done** (`c4479f6`) — Referential integrity across files | 6–8 h | High | Medium | P1.1 |
| ~~**P3.1**~~ | ✅ **Done** (`282ddcb`) — Rule suggestion from the data dictionary | 4–6 h | Medium | Medium | P1.4 |
| ~~**P3.2**~~ | Superseded by F4 (free-cost plan) — Warehouse-native execution | 15–20 h | High | High | P1.1, P1.3 |
| ~~**F1**~~ | ✅ **Done** (`6e057a8`) — Free-only: retire paid-API work, keep LLM features optional and off | 1 h | Medium | Low | — |
| ~~**F5**~~ | ✅ **Done** (`84eafcb`) — Housekeeping: nightly schedule, mutation coverage of `suggest_rules`, `min_similarity` | 1 h | Low | Low | — |
| ~~**F2**~~ | ✅ **Done** (`6eea66c`) — Free semantic deduplication (initials, abbreviations, synonyms) | 4–6 h | High | Medium | F1 |
| ~~**F3**~~ | ✅ **Done** (`c1f32cf`) — Domain vocabulary for rule suggestion | 2–3 h | Medium | Low | F1 |
| ~~**F4**~~ | ✅ **Done** (`819c219`) — DuckDB execution: full-file checks on CSV and Parquet | 10–15 h | High | High | P1.1, P1.3 |
| ~~**F6**~~ | ✅ **Done** (`07b8e2b`) — Mutation coverage of the full-file backend (`fullscan.py`) | 1–2 h | Low | Low | F4, P1.3 |
| ~~**F7**~~ | ✅ **Done** (`a819e74`) — Raise the lowest mutation scores (`data_types`, `outliers`, `suggest_rules`) | 3–5 h | Low | Low | F6 |

| Tier | Total effort |
|---|---|
| P0 | 9–12 h |
| P1 | 15–21 h |
| P2 | 16–22 h |
| P3 | 19–26 h (P3.2 superseded) |
| F | 22–33 h |
| **All** | **81–114 h** |

**Recommended sequence:** work strictly top to bottom. P0 is about a day and a
half and makes every existing finding trustworthy. P1 makes it safe to change the code.
P2 and P3 add capability on top of a foundation that can now detect its own
regressions.

---

# P0 — The agent can be silently wrong

These three items all share one property: today, the agent can give a wrong
answer and nothing in the project would flag it.

## P0.1 — Ground-truth manifest and two-sided quality gate

**Status:** ✅ Done — commits `3c4be04`–`0b19adb` on `feature/p0-1-ground-truth-gate`.

**Effort:** 3–4 h · **Impact:** Critical · **Risk:** Low · **Prerequisite:** none

### Goal

Make CI fail when a detector stops finding what it should, not only when it
finds too much.

### Evidence

Every rule in `ci/quality_gate.py` is an upper bound (`≤ 20`, `≤ 5`, `= 0`,
`= 0`). It limits how much the agent may find but never requires it to find
anything.

This was tested directly. Case-variant detection, fuzzy matching and range
checks were deliberately broken to return nothing, and CI was run on the
synthetic data — which contains `Email` / `email` / `EMAIL` on purpose. The
categorical task reported **0 case variants**, and the gate printed
**"4 checks, 0 failure(s)"**. The project's headline feature can break entirely
while CI stays green.

The root cause is that `ci/generate_ci_data.py` plants defects but records
nowhere *which* defects it planted, so no test can compare what was found with
what should have been found.

### Subtasks

| Subtask | Est. |
|---|---|
| Make `generate_ci_data.py` write `ci/outputs/planted.json` alongside the CSV, listing every planted defect: task, column, defect type, expected values (e.g. `categorical_cleaning` · `CHANNEL` · case variants · `["Email","email","EMAIL"]`) | 45 min |
| Plant at least one defect for **every** task, including those with none today — `impossible_values` and `invalid_entries` currently report zero violations on CI data, so a broken detector is indistinguishable from a working one | 45 min |
| Add `ci/check_recall.py`: run the agent, compare findings with the manifest, fail on any planted defect not detected | 45 min |
| Add lower bounds to `quality_gate.py` alongside the existing upper bounds | 20 min |
| Fix the stale comment in `quality_gate.py` ("Allow up to 5" while the value is `20`) | 5 min |
| Add the recall step to `.github/workflows/data_quality.yml` | 15 min |
| **Acceptance check:** repeat the sabotage — break each detector in turn and confirm CI now fails each time | 20 min |

### Expected outcome

CI checks the agent's behaviour, not just that it runs. A detector that silently
stops working turns the build red, and the failure names the planted defect that
was missed.

### Result

- `generate_ci_data.py` writes `ci/outputs/planted.json` with 44 known defects
  covering all seven tasks, including new plants for `impossible_values`,
  `invalid_entries`, `outliers` and an always-null column.
- `ci/check_recall.py` runs the tasks and compares their `raw_findings` with the
  manifest: 44/44 detected.
- `quality_gate.py` uses (min, max) ranges across 13 metrics. A missing report
  or unmatched pattern now fails instead of being skipped.
- Acceptance check: 15 detectors were broken one at a time; CI failed for all
  15 (recall caught every one; the gate caught 14, as `data_types` has no gate
  metric).
- **Found by the new recall check on its first GitHub run:** CI installs
  pandas 3, which reads text columns as the `str` dtype instead of `object`.
  Three `dtype == object` checks therefore skipped every text column, so
  categorical cleaning, placeholder and whitespace checks, and temporal outliers
  found nothing — while `main`'s CI stayed green. Fixed with a shared
  `is_text_dtype` helper; findings are now identical on pandas 2.2.3 and 3.1.2.
- **Found along the way:** `pd.read_csv` converts `N/A`, `NA`, `null`, `None`
  and similar strings to NaN by default, so the placeholder check can never see
  the most common placeholders; they are counted as nulls instead. The CI plant
  uses `TBD` to avoid this. Fixing it changes how every task counts nulls, so
  it belongs with the single `load_sample()` helper in P0.3.
- **Not yet covered:** the `date_order` and `not_null_if` impossible-value rule
  types have no rule in the CI config, so they remain untested. They are a
  natural fit for P1.1's unit tests.

---

## P0.2 — Make suppression react when a problem gets worse

**Status:** ✅ Done — commits `56d5aa6`–`98995e7` on `feature/p0-2-suppression-tolerance`.

**Effort:** 3–4 h · **Impact:** Critical · **Risk:** Medium · **Prerequisite:** none

### Goal

Stop the knowledge base from hiding problems that have become worse since a
human reviewed them.

### Evidence

`KnowledgeBase.is_false_positive(column, issue_type)` takes only those two
arguments, and `add_learning` stores only `column_name`, `issue_type`, a note
and a timestamp. Nothing records *how bad the problem was* when it was accepted.

So if a reviewer accepts `vehicle_type` as legitimately high-null at 95%, it stays
silent at 100%. If they accept 3 low-frequency agency codes, it stays silent at 30.
The learning loop is the project's central promise — "each run gets quieter" —
but as built, it can also make a run quieter while the data gets worse. That is
the opposite of its purpose.

### Subtasks

| Subtask | Est. |
|---|---|
| Extend the learning record with `observed_value` (null rate, violation count, distinct count — whichever the issue type uses) and `tolerance` | 30 min |
| Pass the current magnitude into `is_false_positive`; suppress only when it is within the accepted value plus tolerance | 45 min |
| When a suppressed finding exceeds tolerance, raise it again as **"previously accepted, now worse"**, showing both values | 45 min |
| Optional expiry: `review_after_days`, after which a learning is shown for re-review | 30 min |
| Default tolerance per issue type in config (e.g. +10 percentage points for null rate) | 20 min |
| Migrate existing `learnings.json` files: missing `observed_value` keeps today's behaviour, so nothing breaks | 30 min |
| Show "previously accepted, now worse" findings in the Markdown reports and HTML dashboard | 30 min |

### Expected outcome

Accepting a finding means "this is fine *at this level*", not "never mention
this again". Run N+1 stays quiet about everything reviewed — unless it has
meaningfully worsened, in which case it comes back, clearly labelled.

### Risk note

This changes the knowledge-base data format, which is why it is rated medium
risk. The migration subtask keeps existing learnings readable.

### Result

- Learnings store `observed_value`, `tolerance` and optional
  `review_after_days`. `KnowledgeBase.check()` returns `new`, `suppressed`,
  `worse` or `expired`. Magnitudes are rates (null, violation, type-check
  failure) or, for `categorical_cleaning`, a count of issues. Tolerances live in
  a new `knowledge_base:` config section. Old learnings without
  `observed_value` still suppress as before.
- **Beyond the backlog:** the latest decision for a (column, issue type) pair now
  wins. Before, the oldest `false_positive` matched first, so re-reviewing could
  never override it, and re-accepting at a new level would not have worked.
- Reports gain a summary row and an inline "⚠ Previously accepted, now worse"
  label with both values. The reviewer stores magnitudes and asks again about
  findings that resurfaced.
- First test suite: `pytest`, 33 tests, run in CI before the agent. Breaking 15
  behaviours one at a time made the suite fail every time.
- **Found along the way:** 4 of the 7 dashboard cards read summary keys the
  tasks never emit, so they always showed 0 and green. On the CI data, 13
  missing definitions, 3 type issues, 5 null problems, 4 invalid-entry findings
  and 2 outlier columns did not appear on any card. Fixed in `9bf365b` and
  covered by a test that feeds real task output to the cards.
- Still not covered: yes/no issue types (`missing_definition`, `always_null`, …)
  have no size, so an expired learning brings them back without a label.

---

## P0.3 — Representative sampling

**Status:** ✅ Done — commits `e8fff3f`–`e0751c2` on `feature/p0-3-representative-sampling`.

**Effort:** 3–4 h · **Impact:** High · **Risk:** Low · **Prerequisite:** none

### Goal

Analyse a sample that represents the whole file, not just its first rows.

### Evidence

The "sample" is `pd.read_csv(nrows=50_000)` — the top of the file. Any file
sorted by date, ID or region produces a skewed sample. For NYC 311 the API
returns the newest records first, so the published case study covers roughly a
single day.

The 20.4% timestamp-truncation finding is real, but on this evidence it may only
be true of that day, and the case study's figures are less general than they
read.

The read also happens in **eight places** — `runner.py:164` plus a fallback in
every task — and `data_dictionary.py:152` always re-reads the CSV itself rather
than using the frame the runner already loaded.

### Subtasks

| Subtask | Est. |
|---|---|
| Add `sampling.method` to config: `head` (current behaviour), `random` (default), `stratified` | 15 min |
| Random sampling with a fixed `sampling.seed` so runs are reproducible, reading in chunks so large files never load in full | 45 min |
| Stratified option: sample evenly across a configured column (e.g. `created_date` month) | 45 min |
| Move all reading into a single `load_sample()` helper; remove the seven per-task copies | 30 min |
| Make `data_dictionary.py` use `ctx.sample_df` like the other tasks | 15 min |
| Record the method, seed and row count in every report header | 15 min |
| Re-run the NYC 311 case study with random sampling and update `CASE_STUDY.md` if the figures change | 30 min |

### Expected outcome

Findings describe the dataset, not its first page. Every report states how it
was sampled, so figures can be reproduced and their limits are visible.

### Result

- `agent/sampling.py` (`load_sample`) is the only place CSVs are read: `random`
  (default; seeded, one chunked pass, independent of chunk size), `stratified`
  (equal share per stratum, shortfall redistributed) or `head`. Runner, all
  seven tasks and `check_recall.py` use it; `data_dictionary` uses the runner's
  frame. Report headers and the dashboard state method, seed and row counts.
- **The evidence was half right.** The agent's head-sampling was real, but it
  did not cause the case-study skew: that CSV was exactly 50,000 rows, so the
  agent read all of it. The API returns newest records first, even within a date
  filter, so the download itself covered 14–19 August 2026. Added
  `examples/nyc311/download_sample.py` (random 30-minute windows across a year).
- **Case study re-run:** the headline fell from 20.4% to 2.5%. The
  midnight-truncation mechanism holds, but it is concentrated in HPD and recent
  records (12.3% in the final week), which the old sample consisted of.
- **Null handling:** only empty cells are null by default (`sampling.na_values`
  opts strings back in). pandas' default had hidden 9,749 `N/A`-style cells on
  the NYC sample.
- **Found along the way:** enum and pattern rules compared float-parsed codes
  as `"11236.0"`, flagging 100% of valid ZIPs. Fixed in `4495a54`.
- Tests: 58 in total; breaking each of 11 sampling behaviours fails the suite.
  CI findings are unchanged (the CI file has exactly `sample_rows` rows).
- Still open: a float-parsed code column loses leading zeros (`07001` →
  `7001`), which no rule can recover; a per-column text override would fix it.

---

# P1 — Test foundation

The P0 items make the agent's current output trustworthy. P1 makes it safe to
change the code without losing that.

## P1.1 — Core test suite: unit, clean-data precision, property-based

**Status:** ✅ Done — commits `b149cfa`–`6d84df9` on `feature/p1-1-core-test-suite`.

**Effort:** 6–8 h · **Impact:** High · **Risk:** Low · **Prerequisite:** P0.1

### Goal

Pinpoint failures to a single function, prove the agent doesn't invent
problems, and catch crashes automatically.

### Why it matters

P0.1 checks that planted defects are *found*. That alone doesn't show the agent
avoids flagging things that are fine, and an end-to-end failure doesn't say
which component broke. The two crashes found before release — the `.dt` accessor
error on mixed-timezone dates and `OverflowError` on `int(float('inf'))` — came
from a hand-built fixture that was never committed, so it protects nothing today.

### Subtasks

| Subtask | Est. |
|---|---|
| Add `pytest` and `hypothesis` to a new `requirements-dev.txt`; create `tests/` and `conftest.py` | 30 min |
| Commit the adversarial fixtures as shared test data: mixed date formats, mixed UTC offsets, all-null, boolean, unicode, `1e308`, embedded commas and quotes | 45 min |
| **Precision test:** a clean, correct fixture with a matching dictionary must produce zero findings (or stay within an agreed small budget) | 45 min |
| Unit tests for `data_dictionary`: coverage gaps, dictionary-only variables, each of the four type checks, unmappable type | 45 min |
| Unit tests for `missing_values` and `data_types`: null-rate maths and each branch of `_infer_semantic_type` | 45 min |
| Unit tests for `impossible_values`: all three rule types, missing-column skip, `min_violation_rate` boundary | 30 min |
| Unit tests for `invalid_entries`: enum case sensitivity, regex, placeholder list, whitespace variants | 30 min |
| Unit tests for `outliers`: IQR and Z-score disagreeing, `_fmt` on inf/nan, boolean-column skip, temporal range | 30 min |
| Unit tests for `categorical_cleaning`: case grouping, similarity threshold boundary, low-frequency cutoff | 30 min |
| **Property-based tests:** `hypothesis` generates random messy DataFrames; every task must finish without raising | 1 h |
| Add a `pytest` step to CI before the agent run | 15 min |

### Expected outcome

`pytest` runs in seconds and names the function that broke. A clean dataset
provably produces no false alarms. Crash-inducing inputs are found by generated
data rather than by luck.

### Result

- 148 tests in about 2 seconds: shared fixtures (`conftest.py`, `helpers.py`),
  test data as code (`tests/fixtures.py`, since CSVs are never committed), unit
  tests for every detector branch and boundary, clean-data precision under all
  three sampling methods, adversarial inputs, and `hypothesis` property tests
  (`ci` profile: 75 derandomized examples; `dev`: 1,000 random).
- **Bugs found by the new tests**, each fixed with a regression test:
  - `data_types` crashed the whole run on any decimal column containing
    infinity: its formatter called `int(inf)`, the pitfall CLAUDE.md lists as
    fixed (only `outliers` had been). Both now share `format_number`, which
    also stops `1e308` printing as 309 digits.
  - Outliers went blind on columns with many infinities: quartiles and std
    computed over `inf` gave NaN fences, so nothing was flagged. Statistics now
    use finite values and infinities are flagged.
  - Date rules and the timestamp type check parsed raw numbers as nanoseconds
    since 1970 and warned on large values; dates are now parsed from text only.
  - The literal string `nan` is now a placeholder (it reaches the agent since
    P0.3).
- Breaking 24 detector behaviours one at a time fails the suite every time; the
  first pass caught 21, and the three gaps were closed.
- The `pytest` CI step already existed (added in P0.2).

---

## P1.2 — Learning-loop tests and file-based review

**Status:** ✅ Done — commits `0f28668`–`62a085c` on `feature/p1-2-learning-loop-review`.

**Effort:** 4–6 h · **Impact:** High · **Risk:** Medium · **Prerequisite:** none

### Goal

Test the "gets quieter each run" promise automatically, and allow review without
a terminal.

### Evidence

The review loop is the project's core idea and has **zero automated coverage**.
`reviewer.py` collects decisions through five `input()` calls, and
`reviewer.py:313` skips the loop entirely when there's no terminal — so CI never
runs it.

The same design ties review to one person sitting at a terminal. There's no
record of who accepted what, and no way to review asynchronously.

### Subtasks

| Subtask | Est. |
|---|---|
| Put decision collection behind an interface (`ReviewSource`) with a terminal implementation that keeps today's behaviour | 1 h |
| Add a file implementation: the agent writes pending findings to `pending_review.yaml`; the reviewer marks each `accept` / `reject` with a note; the next run applies the decisions | 1.5 h |
| Add a scripted implementation for tests that returns decisions supplied in code | 20 min |
| **Learning-loop test:** run once, accept a chosen subset, run again; assert exactly that subset is suppressed and nothing else | 45 min |
| **Isolation test:** accepting one finding on a column must not suppress a *different* issue type on the same column | 20 min |
| **Interaction with P0.2:** an accepted finding that worsens beyond tolerance must reappear | 20 min |
| Document the file-based workflow in `QUICKSTART.md` | 20 min |

### Expected outcome

The central claim is proven on every commit. Review decisions can go through a
pull request — visible, attributed and reversible — which fits the project's
"settings live in config, not code" principle better than terminal prompts.

### Result

- `reviewer.py` builds the queue as `ReviewItem`s with stable ids
  (`task:issue:column`); a `ReviewSource` supplies decisions — `Terminal`
  (the original prompts, unchanged) or `Scripted` (tests); `apply_decision()`
  is the single place a decision becomes a learning.
- `file_review.py` + `review.mode: file`: findings needing a decision go to
  `pending_review.yaml`; decisions (accept / reject / exception / skip, with
  note and reviewer) are applied on the next run *before* the tasks, so an
  accepted finding is suppressed in that same run. Learnings record
  `reviewed_by` and `review_source`.
- 12 new tests, including the loop end to end through the CLI, isolation
  between issue types, and the P0.2 interaction (an accepted finding that
  worsens comes back). Breaking 13 learning-loop behaviours fails the suite
  each time; the first pass caught 12, and the gap (applying a file twice
  would duplicate learnings) got its own test.
- Verified on CI data: 74 findings written; one accepted in the file; the next
  run applied it and suppressed the column (high-null 4 → 3).

---

## P1.3 — Mutation testing in CI

**Status:** ✅ Done — commits `7c6f7f1`–`1acd3b1` on `feature/p1-3-mutation-testing`.

**Effort:** 2–3 h · **Impact:** Medium · **Risk:** Low · **Prerequisite:** P0.1, P1.1

### Goal

Automatically check that the tests themselves would catch a broken detector.

### Why it matters

This automates the sabotage experiment from P0.1. A mutation tool makes small
changes to the code — flips a comparison, returns early, changes a threshold —
and reruns the tests. A change that no test notices shows a test with no value.
It is the most direct answer to "how do you know your tests work?"

### Subtasks

| Subtask | Est. |
|---|---|
| Add `mutmut`; limit it to `agent/tasks/` and `knowledge/` | 30 min |
| Run it, triage the surviving changes, add tests to catch the meaningful ones | 1–1.5 h |
| Set a minimum mutation score and run it nightly rather than on every push (it is slow) | 30 min |

### Expected outcome

A measured mutation score, and confidence that a silently broken detector would
fail a test rather than reach `main`.

### Result

- `setup.cfg` configures mutmut 3.9 over `agent/tasks/` and `knowledge/`
  (5,114 mutants). `ci/mutation_score.py` reports two scores: **logic** (all
  functions except Markdown report rendering) and **overall**. It fails below
  78% / 70%, and refuses to score an incomplete run. `.github/workflows/mutation.yml`
  runs it nightly at 03:00 UTC and on demand; a full local run takes about an hour.
- **First run:** 2,969 of 5,088 mutants caught (58% overall). `knowledge/` was
  at 72%; each task's `run()` was barely tested: defaults, configured thresholds,
  loop continuation (`continue` → `break`), the size passed to the knowledge
  base and the reviewer's note on a resurfaced finding could all change with
  no test failing.
- **Added:** 23 knowledge-base tests and `tests/test_task_contracts.py`
  (72 tests) pinning every task's contract. Suite: 160 → 255 tests.
- **Final run:** logic 3,295/4,085 = **80.7%**, overall 3,741/5,114 = **73.2%**;
  `knowledge/` 96.6%, `missing_values` 90.9%, `invalid_entries` 88.1%,
  `impossible_values` 87.9%. The gate was seen to fail (exit 1) at a minimum
  above the measured score, and on the first run's 58%.
- **Bugs found:** an `impossible_values` or `invalid_entries` rule without a
  `label` raised `KeyError: 'label'` and failed the whole task (now "unnamed").
  Skip reasons ("AGENT_SITE (too few non-null values: 0)") were collected and
  only counted; reports now list them in a "Skipped" section.
- **Remaining survivors:** `llm_dedup` has 178 mutants and no tests (P1.4).
  The 13 `knowledge/` survivors are equivalent (`"UTF-8"` vs `"utf-8"`, a `.get`
  default that is never used). Most others are report-path and filename
  defaults, timestamp formats in report file names, and report wording.

---

## P1.4 — LLM component: injectable client, contract tests, eval set

**Status:** ✅ Done — commits `f651228`–`f93d4d6` on `feature/p1-4-llm-contract-tests`.

**Effort:** 3–4 h · **Impact:** Medium · **Risk:** Low · **Prerequisite:** none

### Goal

Test the optional LLM deduplication without network access, and measure whether
its judgments are sensible.

### Evidence

`llm_dedup.py:103` creates the `anthropic.Anthropic` client inside the function,
so it cannot be swapped for a fake. The only testing so far has been the
fallback when no key is present. The parsing of model responses, error handling
and judgment quality are all untested.

### Subtasks

| Subtask | Est. |
|---|---|
| Accept the client as a parameter, defaulting to the real one | 20 min |
| **Contract tests** with a fake client: valid response; malformed JSON; a verdict outside `same` / `different` / `uncertain`; timeout; refusal; partial batch failure. Each must fall back cleanly, never crash | 1 h |
| **Labelled eval set:** around 40 label pairs marked same / different by a human, with dictionary context, including deliberately hard cases | 1 h |
| `ci/eval_llm_dedup.py` reports agreement with the labels; run on demand, not on every commit, because it costs money and results vary between runs | 45 min |
| Record the model version and agreement score in the eval output so changes between models are visible | 15 min |

### Expected outcome

The LLM path is covered by fast, free tests on every commit, plus an on-demand
quality score that shows whether a prompt or model change helped or hurt.

### Result

- `assess_pairs(..., client=)` takes any object with `messages.create()`;
  `build_client()` builds the real one. Each assessed pair records
  `llm_model` (the model that answered) and, when it could not be assessed,
  `llm_failed: True`, so a failure is no longer indistinguishable from a
  genuine "uncertain".
- `tests/test_llm_dedup.py` (36 tests, no network) covers a valid answer, code
  fences, a thinking block before the text, malformed JSON, truncation at
  `max_tokens`, out-of-set and non-string verdicts, refusal, empty content,
  timeout, connection and server errors, and a partial batch failure, plus
  the task end to end. 14 deliberate breaks of `llm_dedup.py` each made the
  suite fail. Suite: 255 → 291 tests.
- **Bugs fixed:** a refusal (empty content) or a response that starts with a
  thinking block was read as `content[0].text` and failed with an unrelated
  error; failed calls did not count toward `max_pairs_per_column`, so a column
  whose calls all timed out made more calls than configured.
- **Eval set:** `ci/llm_dedup_eval_set.py`, 42 pairs (21 same / 21 different,
  16 hard). `ci/eval_llm_dedup.py` reports agreement, coverage and accuracy
  overall and for hard and easy cases, plus every disagreement. `--fake`
  (always "same") scores 50%, the floor to beat.
- **Not planned:** the eval has not been run against the real API, and will
  not be: the project uses no paid services (see the free-cost decision at the
  top). No model score is stated. F2 replaces the LLM's role with a free
  deterministic matcher, scored on the same labelled pairs.
- **Found, not changed:** `min_similarity` (default 0.70) is documented as
  letting the LLM see borderline pairs, but `categorical_cleaning` passes only
  pairs at or above its own `similarity_threshold` (0.85), so pairs between
  0.70 and 0.85 never reach the model.

---

# P2 — High-value capability

## P2.1 — Machine-readable (JSON) report output

**Status:** ✅ Done — commit `9e7ee3d` on `feature/p2-1-json-report`.

**Effort:** 2–3 h · **Impact:** Medium · **Risk:** Low · **Prerequisite:** none

### Goal

Write a structured JSON file alongside each Markdown report.

### Why it matters

Every task already returns `raw_findings` in its `TaskResult`, but the data is
thrown away after rendering. Anything that consumes findings — the quality gate,
trend tracking, a BI feed — has to regex-parse Markdown tables. That brittleness
is documented: the gate's patterns once matched nothing and it passed while
checking nothing.

### Subtasks

| Subtask | Est. |
|---|---|
| Define a stable schema: run timestamp, config hash, sampling method and seed, per-task findings, suppression counts | 30 min |
| Add `json_output.enabled` to config (default `true`) | 15 min |
| Write `agent/report/json_report.py` serialising the existing `task_results_ordered` | 45 min |
| Hook it into `runner.py` next to the HTML dashboard | 20 min |
| Custom encoder for numpy types, `NaN` and `Timestamp` | 30 min |
| Move `quality_gate.py` and `check_recall.py` (P0.1) from regex to JSON | 30 min |

### Expected outcome

`data_quality_run_YYYYMMDD_HHMMSS.json` per run, and a quality gate that reads
values exactly instead of pattern-matching text.

### Result

- `agent/report/json_report.py` writes `data_quality_run_<stamp>.json` next to
  the dashboard (schema version 1): UTC run time, config path and SHA-256 hash
  (independent of key order), CSV path, sampling (method, seed, rows sampled
  and in file), task order, and per task `ok`, `message`, `report_path`,
  `summary` (the `TaskResult.findings` counts), `suppressed`, `resurfaced` and
  `findings` (`raw_findings`). Output is strict JSON: NaN/NaT/NA → `null`,
  ±infinity → `"Infinity"`/`"-Infinity"`, numpy scalars and timestamps
  converted. `json_output.enabled` (default `true`) is in all four configs.
- `ci/quality_gate.py` reads exact summary counts from the newest record. On
  the CI data it read the same 13 values the regex version did. A missing
  task or count fails, and so does a non-integer.
- `ci/check_recall.py` reads the run's findings instead of rerunning every
  task, so it checks what the agent actually produced: 44/44. It refuses a
  record from a CSV whose row count differs from the manifest.
- `tests/test_json_report.py` (44 tests): conversion of every awkward type,
  the record on the adversarial fixture (infinities, 1e308, NaN, unicode),
  the runner end to end, and each gate and recall failure path. Suite:
  291 → 335.
- 14 deliberate breaks each failed a check. These included a broken
  always-null detector and a broken placeholder detector, both caught through
  the JSON by recall and by the gate alone, and a runner that no longer writes
  the record. CI sequence: 7/7 tasks, 0 warnings, recall 44/44, gate 13/13.
- **Also fixed:** `data-quality-agent/outputs/reports/` was not gitignored, so
  a local run's reports could be committed by accident. Generated reports
  there and `ci/outputs/reports/*.json` are now ignored.

---

## P2.2 — Trend tracking across runs

**Status:** ✅ Done — commit `4141406` on `feature/p2-2-trend-tracking`.

**Effort:** 5–7 h · **Impact:** High · **Risk:** Medium · **Prerequisite:** P2.1

### Goal

Compare each run with previous runs and report what changed.

### Why it matters

Today the tool answers "is this dataset bad?" but not "is it getting worse?" —
and the second question is what prompts action. "Null rate on `agent_id` tripled
since Tuesday" catches upstream pipeline breakages that fixed thresholds miss.

### Subtasks

| Subtask | Est. |
|---|---|
| Load the most recent N JSON runs from `reports_dir` | 45 min |
| Define comparable metrics per task (null rate, violation count, distinct count, outlier rate) | 45 min |
| Compute changes: absolute and relative, plus new and resolved findings | 1.5 h |
| Configurable alert thresholds (e.g. flag a relative change above 50%) | 45 min |
| "Changes since last run" section in the Markdown reports | 1 h |
| Small trend charts in the HTML dashboard as inline SVG — no external scripts, keeping the file self-contained | 1.5 h |
| Handle columns that appear or disappear between runs | 45 min |

### Expected outcome

Each report shows what changed since the last run, and gate rules can target
changes as well as fixed values. A deteriorating pipeline is visible before it
crosses a fixed threshold.

### Result

- `agent/report/trends.py` compares each run with the previous run record of
  the same CSV (newest `trends.history` records, default 10). It covers:
  - every summary count
  - null rate per column
  - distinct values per column
  - type-check failure rate per column
  - violation rate per rule
  - outlier rate per column
  - categorical issue count per column

  It also reports new and resolved findings, columns added or removed,
  detected type changes, and whether the config or sampling changed.
- **Alerts:** a move of at least `relative_threshold` (50%) and at least
  `min_absolute_change` (1 point for rates, 1 for counts). From zero, only the
  absolute rule applies. Improvements are flagged too.
- **Where it shows:**
  - the run record's `trends` section
  - "Changes since last run" in every task report (alerts first)
  - a Trends section at the top of the dashboard: one stat tile per change,
    with an inline SVG sparkline over the run history. The palette was checked
    with the dataviz validator, every point has a tooltip, and alerts carry an
    icon and a label.
- **Gate:** `ci/quality_gate.py --max-trend-alerts N` fails a run with more
  than N alerts. CI does not use it, because each CI run starts with no history.
- **Columns appearing and disappearing:** a finding on a column that left the
  CSV is reported under the removed column, not as "resolved". Metrics present
  in only one run are new or resolved findings, never changes.
- **Verification:**
  - a three-run demo on the CI data (blanking part of a column, adding one
    column and removing another) gave the expected alert, new findings and
    column changes; the dashboard was checked in a headless Chrome screenshot
  - rerunning on unchanged data reports 0 changes
  - `tests/test_trends.py` has 34 tests; suite 335 → 369
  - 15 deliberate breaks each failed the suite (two survived at first, and
    the tests were strengthened)
- **Bug found by a flaky test:** `run_at` has one-second resolution, so two
  runs in the same second could compare with the wrong previous run. History
  is now ordered by run time, then by file name.

---

## P2.3 — Duplicate row detection

**Status:** ✅ Done — commit `6353880` on `feature/p2-3-duplicate-rows`.

**Effort:** 3–4 h · **Impact:** Medium · **Risk:** Low · **Prerequisite:** P1.1

### Goal

An eighth task detecting exact and near-duplicate rows.

### Why it matters

Duplicates inflate every count and average downstream, and all seven existing
checks work column by column, so none can see them. As the cheapest new task, it
also tests the claim that adding a check takes one class and one registry entry.

### Subtasks

| Subtask | Est. |
|---|---|
| Create `agent/tasks/duplicate_rows.py` implementing `BaseTask` | 20 min |
| Exact duplicates across all columns | 20 min |
| Key-based duplicates on configured columns (the same entity recorded twice with differing metadata) | 40 min |
| Near-duplicates: compare normalised rows (lowercased, trimmed, punctuation removed) | 1 h |
| Report: counts, rates, sample groups with the differing columns highlighted | 45 min |
| Knowledge-base suppression keyed on the duplicate signature | 20 min |
| Register in `runner.py`, add config, and add planted duplicates to the P0.1 manifest | 20 min |

### Expected outcome

An eighth report, covered by recall tests from the start. On NYC 311, expected to
find requests submitted twice within seconds.

### Result

- `agent/tasks/duplicate_rows.py` checks three kinds of duplicate:
  - **exact:** identical across compared columns
  - **near:** equal after normalising case, spaces and punctuation, but not
    exactly equal
  - **key:** sharing configured key columns, optionally only rows within
    `within_seconds` of the previous one by a `time_column`

  `ignore_columns` leaves surrogate IDs out of the exact and near
  comparisons. Reports show sample groups with the columns that differ inside
  each. Suppression is keyed on the check label (`exact`, `near`, rule label),
  with three new rate-measured issue types, each with a 1-point tolerance.
- **"One class and one registry entry" was not true.** It also took entries in
  the knowledge base's `MEASURES` and `DEFAULT_TOLERANCES`, the review queue,
  the dashboard card and trends. Without them a new check's findings never
  reach review or the dashboard. CLAUDE.md now lists every place.
- **CI data:** rows 130–138 hold 3 exact duplicates, 1 near duplicate and 4
  rows reusing a `CONTACT_ID`. They are copied over existing rows, so the row
  count and every earlier number in QUICKSTART are unchanged. Recall 47/47;
  the gate has 3 new exact-range checks (16).
- **NYC 311** (same 50,000-row sample as the case study):
  - 1,404 rows (2.8%) in 973 groups had the same complaint type, descriptor
    and address, each filed within 60 s of the previous one. The largest is
    12 "Loud Music/Party" reports from one address over 7 minutes.
  - 19 rows in 11 groups were identical apart from `unique_key`.
  - Run time for all eight tasks: 21 s.
- **Bug caught on real data:** the first version keyed rows as one string with
  `\0` marking nulls. pandas 2.2 truncates strings at NUL when grouping, so
  NYC 311 showed 340 false "exact duplicates". Rows are now grouped on their
  columns, and NUL bytes in values are escaped. A regression test reproduces
  it, and CLAUDE.md lists it under known pitfalls.
- **Also fixed while testing:** a key rule crashed when a key value was null.
- **Verification:**
  - `tests/test_duplicate_rows.py` has 24 tests; duplicate_rows was also added
    to the precision test and the task contract tests; suite 369 → 398,
    passing on pandas 2.2.3 and 3.1.2
  - 15 deliberate breaks each failed a check, two of them through the CI
    gate
  - CI sequence on both pandas versions: 8/8 tasks, 0 warnings, recall
    47/47, gate 16/16

---

## P2.4 — Referential integrity across files

**Status:** ✅ Done — commit `c4479f6` on `feature/p2-4-referential-integrity`.

**Effort:** 6–8 h · **Impact:** High · **Risk:** Medium · **Prerequisite:** P1.1

### Goal

Check foreign-key relationships between multiple CSVs.

### Why it matters

The largest functional gap. Real datasets arrive as related extracts — contacts
and agents, orders and customers — and orphaned keys are among the most damaging
defects, because joins silently drop rows instead of erroring.

### Architectural note

This needs a change to the core, not just a new task. `RunContext` holds one
`sample_df` and `runner.py` loads one CSV. Supporting several files means
extending both while every existing task keeps working — the reason the test
suite is a prerequisite.

### Subtasks

| Subtask | Est. |
|---|---|
| Extend `RunContext` with `frames: dict[str, DataFrame]`, keeping `sample_df` as the primary for compatibility | 1 h |
| Add a `datasets:` config section mapping names to paths and dictionaries | 45 min |
| Load all configured datasets in `runner.py`, keeping single-file behaviour unchanged | 1 h |
| Confirm all existing tests still pass against the new context | 45 min |
| Create `agent/tasks/referential_integrity.py` | 20 min |
| Orphan detection: child keys missing from the parent | 1 h |
| Cardinality checks: declared one-to-many relationships that hold many-to-many data | 1 h |
| Null foreign keys: distinguish legitimately optional from broken | 30 min |
| Report and knowledge-base suppression keyed on the relationship | 1 h |

### Expected outcome

A `datasets:` block declaring relationships, and a report quantifying orphaned
keys for each. The agent moves from validating single tables to validating a
schema.

### Result

- **Core:**
  - `RunContext.frames` holds samples of the other CSVs named under the new
    `datasets:` section. `sample_df` stays the primary CSV, so all
    single-file tasks are unchanged: the 398 existing tests passed before any
    new test was added.
  - The runner samples each dataset the same way as the primary CSV, and
    rejects a missing file, a missing `csv_path`, or the reserved name
    `primary`.
  - `agent.sampling.load_columns` reads every row of chosen columns.
- **`agent/tasks/referential_integrity.py`** checks each relationship
  (child → parent, `many_to_one` or `one_to_one`, `optional`) for:
  - orphan keys
  - empty keys where the relationship is required
  - parent keys that are not unique
  - repeated child keys in one-to-one relationships

  **The parent's key columns are read in full:** with a sampled parent, keys
  outside the sample would look orphaned. A test with a 500-row parent and
  `sample_rows: 20` checks this. Keys compare as trimmed text, with
  whole-number floats as integers (the ZIP-code lesson from P0.3), and NUL
  bytes escaped (the P2.3 lesson). Composite keys compare together. Four
  rate-measured issue types are keyed on the relationship label in the
  knowledge base. The task is also wired into the review queue, the
  dashboard card and trends.
- **CI data:** `ci/generate_ci_data.py` also writes `agents_ci.csv` (48
  agents; AGT-049 and AGT-050 missing; AGT-007 twice), without touching the
  contacts data. Two relationships are checked:
  - `contact_agent` (required): 78 orphan rows
  - `previous_agent` (optional): 42 orphan rows; its 1,234 empty keys are
    correctly not flagged

  Both relationships report the duplicated parent key. Recall 50/50; the gate
  has 4 new exact-range checks (20).
- **NYC 311:** ships as a single file, so no relationships are declared. All
  nine tasks run, with 0 warnings.
- **Verification:**
  - `tests/test_referential_integrity.py` has 28 tests; suite 398 → 431,
    passing on pandas 2.2.3 and 3.1.2
  - 15 deliberate breaks each failed a check, including sampling the parent
    and the runner ignoring `datasets:`
  - CI sequence on both pandas versions: 9/9 tasks, 0 warnings, recall
    50/50, gate 20/20

---

# P3 — Larger bets

## P3.1 — LLM rule suggestion from the data dictionary

**Status:** ✅ Done — commit `282ddcb` on `feature/p3-1-rule-suggestion`.

**Effort:** 4–6 h · **Impact:** Medium · **Risk:** Medium · **Prerequisite:** P1.4

### Goal

Propose `impossible_values` and `invalid_entries` rules by reading the data
dictionary, for a human to approve.

### Why it matters

The dictionary already says NPS is 0–10 and channel is one of four values.
Copying that into YAML by hand is duplicated effort and the main friction when
onboarding a dataset.

### Subtasks

| Subtask | Est. |
|---|---|
| Extract ranges, allowed values and format hints from definition text | 1 h |
| Prompt design: dictionary rows in, proposed YAML rules out, each with a confidence score | 1 h |
| New command `python -m agent.suggest_rules --config ...` | 45 min |
| Write proposals to `suggested_rules_<timestamp>.yaml` — never merged automatically | 30 min |
| Dry-run mode: show what each proposed rule would flag before it is accepted | 1.5 h |
| Reuse P1.4's injectable client, and add rule suggestion to the eval set | 30 min |

### Expected outcome

Onboarding becomes: write the dictionary, run the suggester, review and accept.
Rules are never applied without approval, in line with the surface-don't-auto-fix
principle.

### Result

- **`python -m agent.suggest_rules --config …`** reads the dictionary and proposes
  `impossible_values` range rules and `invalid_entries` enum and pattern rules.
  Suggestions come from two sources:
  - **the definition text** (deterministic, free, always on):
    - ranges: "(0–10)", "between 1 and 5", "from 0 to 100", "at least / at most"
    - closed value lists: "(email, chat, phone)", "one of a, b or c", "…: A, B or C"
      (example lists such as "e.g.", "such as" and "etc." are ignored)
    - format tokens: YYYY-MM-DD, YYYY-MM, HH:MM
    - well-known kinds of value: counts and durations are non-negative
      (unless the text says the value can be negative), and latitude,
      longitude, ZIP code and email address have standard formats or bounds
  - **Claude** (opt-in: `rule_suggestion.use_llm` or `--llm`), through the
    same injectable client as P1.4. Every proposal is validated: known rule
    type, a column that is in the dictionary, `min` ≤ `max`, a regex that
    compiles, and no rules for Boolean or Timestamp columns. A failed request
    or a rejected proposal is recorded in the file, and the command carries on.
  Each suggestion has a confidence, its sources, the words it was read from
  and the full definition. Identical rules from both sources are merged.
- **Dry run:** each rule is evaluated on the sample with the tasks' own rule
  evaluators, and the file shows how many values it would flag, with
  examples. A rule that would flag 20% or more (`warn_violation_rate`) is
  marked: the rule, the dictionary or the data is wrong.
- **Never merged automatically.** The output is
  `suggested_rules_<stamp>.yaml`, with `accept: false` on every rule.
  `--accepted <file>` validates the accepted rules again (a reviewer may have
  edited them) and prints them as a snippet to paste into the config. Rules
  the config already checks are listed separately, noting where the
  configured rule checks something different from the dictionary.
- **On the project's dictionaries** (no LLM):
  - the main config's 13 range, enum and pattern rules are all suggested, and
    all 13 match the configured rules exactly. One more rule is suggested
    that the config lacks (`HOURS_BETWEEN_CONTACTS` ≥ 0).
  - NYC 311 with its rules removed: 4 suggestions in 2 s, on the columns of 4
    of the 5 hand-written rules. The borough list is not in the dictionary
    text. Latitude and longitude get world bounds; the hand-written rules
    use a tighter box around New York, which only a person (or the LLM) can
    supply. None of the 4 flags anything on the 50,000-row sample.
  - CI data with its rules removed: 14 suggestions. The dry run shows the
    NPS, CSAT, channel and month rules catching the planted defects (2, 2,
    3, 1), and marks 3 enum rules that would flag 24.9% to 100% of rows: the
    synthetic data uses different values from the dictionary.
- **Eval:** `ci/eval_rule_suggestion.py` scores suggestions against 46
  labelled dictionary rows (`ci/rule_suggestion_eval_set.py`; 13 of them
  should get no rule, and 6 are hard because the rule needs domain knowledge).
  From the definition text alone: precision 100% (27/27), recall 100% on the
  27 easy rules and 0 of 6 hard ones, and no rule on any of the 13 no-rule
  rows. These numbers are optimistic, because the eval set was written
  alongside the extractor; the project dictionaries above are the fairer
  test. A test keeps them as a floor.
- **Bugs found by the eval and tests before commit:** "(HH:MM, 24-hour clock)"
  was read as a list of allowed values; "such as: billing, reporting" was read
  as a closed list.
- **Verification:** `tests/test_suggest_rules.py` has 122 tests (suite
  431 → 553, passing on pandas 2.2.3 and 3.1.2); 17 deliberate breaks of
  `suggest_rules.py` each failed the suite; the CI sequence is unchanged
  (9/9 tasks, 0 warnings, recall 50/50, gate 20/20).
- **Not planned:** measuring the LLM's suggestions, which needs the paid API
  (see the free-cost decision at the top). F3 covers the "hard" cases with a
  free domain vocabulary instead.
- `agent/suggest_rules.py` was outside mutmut's `source_paths`; F5 adds it.

---

## P3.2 — Warehouse-native execution

**Status:** Superseded by [F4](#f4--duckdb-execution-full-file-checks-on-csv-and-parquet).
Snowflake and BigQuery cost money; F4 gets the main benefit (every row
checked, no sample) from DuckDB, which is free and runs locally.

**Effort:** 15–20 h · **Impact:** High · **Risk:** High · **Prerequisite:** P1.1, P1.3

### Goal

Run the checks as SQL inside the warehouse instead of on sampled CSV extracts.

### Why it matters

Removes sampling altogether. P0.3 makes samples representative, but they remain
samples: a defect in 0.01% of a 24-million-row table may not appear in 50,000
rows. Running in the warehouse means scanning every row of production tables.

### Why it is rated high risk

Seven checks must be rewritten in SQL across dialects. Behaviour will drift in
subtle ways — null ordering, string comparison rules, percentile definitions —
unless each SQL check is shown to agree with its pandas version. That is why both
the test suite and mutation testing are prerequisites.

### Subtasks

| Subtask | Est. |
|---|---|
| `backend:` config (`pandas` \| `snowflake` \| `bigquery` \| `postgres`) | 45 min |
| Connections via environment variables; never credentials in YAML | 1 h |
| Put task execution behind a backend interface so each task declares its check once | 2 h |
| SQL for `missing_values`: null counts per column | 1 h |
| SQL for `data_types`: cardinality, uniqueness, min / max / mean | 1.5 h |
| SQL for `impossible_values`: range, date-order and dependency rules | 2 h |
| SQL for `invalid_entries`: allowed-value lists, regex, placeholders | 1.5 h |
| SQL for `outliers`: approximate percentiles for IQR, standard deviation for Z-score | 2 h |
| SQL for `categorical_cleaning`: grouped counts with normalisation; fuzzy matching stays in Python on the list of distinct values | 2 h |
| Dialect differences: percentile functions, regex syntax, date arithmetic | 2 h |
| Equivalence tests: each SQL check must agree with its pandas version on the same fixture, and the P0.1 recall tests must pass on every backend | 2 h |

### Expected outcome

`backend: snowflake` runs the full suite against a production table with no row
limit and the same finding types. pandas remains the default, so CSV workflows
are unchanged.

---

# F — Free-cost plan

Decided on 3 December 2026: the project must cost nothing to run. Measured
before planning: on P1.4's 42 labelled pairs, plain string similarity at the
0.85 threshold is right on 29 (69%). It misses abbreviations and initials (UK /
United Kingdom, HR / Human Resources, NYPD / New York Police Department,
Sr. Engineer / Senior Engineer), variants (Gray / Grey, The Bronx / Bronx), and
wrongly merges Austria / Australia, Women's / Men's Shoes and Administrator /
Administration.

**Scoring rule for F2 and F3:** both are scored on labelled sets that were seen
while building them, which flatters the score. Before writing the code, each
item adds fresh held-out cases, and the held-out score is the one reported.

## F1 — Free-only: retire paid-API work

**Status:** ✅ Done — commit `6e057a8` on `feature/f1-free-only`. CI was checked
first: no `ANTHROPIC_API_KEY` secret was ever set and `llm_dedup.enabled` is
false in the CI config, so no run has called the API.

**Effort:** 1 h · **Impact:** Medium · **Risk:** Low · **Prerequisite:** —

- CI no longer passes `ANTHROPIC_API_KEY` to the agent, so no workflow can
  call a paid API, even if a secret is added later.
- The live LLM evaluations (P1.4, P3.1) are marked not planned.
- CLAUDE.md: a project rule that nothing may cost money; the LLM options stay
  optional, off by default, and tested only with fake clients.
- README and QUICKSTART say the agent is complete without the LLM options and
  that those options are paid.

## F5 — Housekeeping

**Status:** ✅ Done — commit `84eafcb` on `feature/f5-housekeeping`.

**Effort:** 1 h · **Impact:** Low · **Risk:** Low · **Prerequisite:** —

- The nightly mutation workflow (03:00 UTC) never fired on its schedule. Move
  it off the hour, where GitHub drops scheduled runs least, and confirm a
  scheduled run happens.
- Add `agent/suggest_rules.py` to mutmut's `source_paths`; run a full mutation
  run and keep the scores above their minimums.
- `min_similarity` does nothing in the shipped configs (`categorical_cleaning`
  only passes pairs at or above 0.85): remove it from the configs and document
  the parameter honestly.

### Result

- The nightly cron is now `17 3 * * *`. Whether a scheduled run fires is only
  visible after the next night; check the Actions tab for a `schedule` event.
- `agent/suggest_rules.py` is in `source_paths`. A full `python -m mutmut run`
  (8,643 mutants; 6,744 killed, 78 timeouts, 1,820 survived) scored:
  logic 6,102/7,268 = **84.0%** (minimum 78%), overall 6,822/8,643 = **78.9%**
  (minimum 70%); `suggest_rules` alone 79.3%. `ci/mutation_score.py` passed.
  This run was on the code before F2; F2 changed `categorical_cleaning`, and
  the nightly run rescores it. (`agent/tasks/semantic_match.py`, added by F2,
  is covered by `agent/tasks/` in `source_paths`; F6 reports its score.)
- `min_similarity` is removed from the four configs; the `llm_dedup` docstring
  says it only matters above 0.85.

## F2 — Free semantic deduplication

**Status:** ✅ Done — commit `6eea66c` on `feature/f2-free-semantic-dedup`.

**Effort:** 4–6 h · **Impact:** High · **Risk:** Medium · **Prerequisite:** F1

### Goal

Catch label variants that string similarity misses, and stop merging lookalikes
that differ, without an LLM.

### Subtasks

| Subtask | Est. |
|---|---|
| Write held-out labelled pairs first (new domains, same and different, hard cases) | 45 min |
| Initials and acronyms: "UK" ↔ "United Kingdom", "NYPD" ↔ "New York Police Department" | 1 h |
| Common abbreviations (Sr., Jr., Dept., St., Ave., Is., Intl.) and leading articles ("The") | 45 min |
| A synonym list in YAML that the reviewer controls (Gray = Grey, F = Female) | 45 min |
| Guards against lookalikes: a different first word, a gendered or negating prefix, a different word ending on a short word | 1 h |
| Feed matches into `categorical_cleaning` as a new reason, with the same review and suppression | 1 h |
| Score on P1.4's set and the held-out set; report both | 30 min |

### Expected outcome

More true variant pairs found and fewer false merges than the 29/42 baseline,
measured on held-out pairs, at no cost and with no network access.

### Result

`agent/tasks/semantic_match.py` judges each pair with ordered rules and gives a
reason. Same: case/punctuation only, configured synonyms, a leading "the",
British/American spelling, singular/plural, abbreviations, initials (an
upper-case code against a label of two or more words), single-letter codes,
one label extending another, a one-letter typo in a long word. Different:
different numbers, opposite words, a meaning-changing prefix (un-, bi-, pre-),
an added qualifier (Sr., Plus), look-alike words. Otherwise string similarity
decides as before. `categorical_cleaning` adds new pairs as `match: semantic`,
dismisses pairs judged different (listed in the report, capped at 10 rows, and
all of them in the run record), and is unchanged with `semantic_matching: false`.

Scores (`python ci/eval_semantic_dedup.py`):

| Set | String similarity ≥ 0.85 | Semantic |
|---|---|---|
| Held-out, 38 pairs (written before the matcher) | 19/38 correct, 4 false merges | **36/38 correct, 0 false merges** |
| Seen, P1.4's 42 pairs (optimistic) | 29/42 correct, 3 false merges | 42/42 correct, 0 false merges |

The two held-out misses are California / CA (a two-letter code of one word is
not guessed: it could as well be Ukraine / UK) and Germany / Deutschland (needs
a synonym entry). Caveat: the same person wrote the held-out set and the rules.

- CI plants `T1` = `Tier 1` (found only by semantic matching) and two
  look-alikes that must be dismissed (`AGT-021` / `AGT-031`,
  `Resolved` / `Unresolved`). On CI data 1,050 look-alike pairs are dismissed,
  most of them IDs and months. Recall 53/53; the gate has 22 checks.
- NYC 311: 9/9 tasks, categorical findings unchanged. A probe of 114,568 pairs
  in columns with up to 400 distinct values gave 12 "same" verdicts, all real
  variants.
- 615 tests on pandas 2 and 3. 18 deliberate breaks of the matcher were all
  caught by tests; with the digits rule disabled, recall (52/53) and the gate
  (2 failures) both fail.

## F3 — Domain vocabulary for rule suggestion

**Status:** ✅ Done — commit `c1f32cf` on `feature/f3-domain-vocabulary`.

**Effort:** 2–3 h · **Impact:** Medium · **Risk:** Low · **Prerequisite:** F1

### Goal

Suggest rules that a careful reader knows but the definition doesn't state
(an NPS is 0–10, a month is 1–12, a percentage is 0–100, weekdays), from an
editable vocabulary instead of an LLM.

### Subtasks

| Subtask | Est. |
|---|---|
| Write held-out dictionary rows first | 30 min |
| A shipped vocabulary file (term patterns → rule), extendable per project in YAML | 1 h |
| Wire into `suggest_rules` as a third source, `vocabulary`, with its own confidence | 45 min |
| Score on the P3.1 eval set (the 6 hard rows) and the held-out rows | 30 min |

### Expected outcome

The hard eval rows are suggested without an LLM, and the held-out rows show no
rise in wrong rules.

### Result

`agent/rule_vocabulary.yaml` ships 15 terms: minute, hour, day of month,
month, quarter, weekday, NPS, NPS group, probability, percentage, distance,
ISO 4217 currency, ISO 3166 alpha-3 and alpha-2 country codes, UUID. Each
term has a column-name regex, a definition regex, an `unless` guard and a
rule. Projects add terms under `rule_suggestion.vocabulary` (tried first);
`use_shipped_vocabulary: false` turns the shipped file off. A term applies
only where the definition text gave no rule of the same kind and never when
the text says the value can be negative. A malformed term stops the command
with the term named. Suggestions carry `sources: [vocabulary]` and
confidence 0.6. Two text-extractor fixes came with it: "on a five-point
scale" is read as 1–5, and "Net Promoter" no longer counts as a signed
quantity ("net").

Scores (`python ci/eval_rule_suggestion.py --deterministic --set holdout|seen`),
without an LLM:

| Set | Definition text alone | Text + vocabulary |
|---|---|---|
| Held-out, 33 rows (written before the vocabulary) | 7/24 expected rules, 1 wrong | **22/24, 1 wrong** (the same one) |
| Seen, P3.1's 46 rows (optimistic) | 27/33, 0 wrong | 32/33, 0 wrong |

- Hard rows: held-out 17/18 found (text alone 2/18); seen 5/6 (text alone
  0/6). The seen miss is `priority` ("1 (highest) to 4 (lowest)"), which no
  term covers.
- Held-out misses: `hours_worked` and `percent_of_target` (both min 0). The
  one wrong rule is `day_of_week_num ≥ 0`, from the existing name guess, not
  the vocabulary. No held-out trap row (hours worked, months since signup, a
  percentage above 100, a change in NPS, a timezone offset) got a vocabulary
  rule.
- Caveat: one person wrote the held-out rows and then the vocabulary, knowing
  the rows' domains; the held-out score is less independent than its name
  suggests.
- The main, CI and NYC 311 dictionaries get the same suggestions as before
  (none of their columns is a vocabulary term).
- 22 deliberate breaks, all caught by tests. One of them (removing the hour
  term's duration guard) was first missed; writing the test for it exposed a
  real false positive (`charge_per_hour` → 0–23, `revenue_per_month` → 1–12),
  fixed with "per …" and "hourly/monthly/quarterly" guards on the time terms.
- 674 tests on pandas 2 and 3; CI: 9/9 tasks, 0 warnings, recall 53/53, gate
  passes.

## F4 — DuckDB execution: full-file checks on CSV and Parquet

**Effort:** 10–15 h · **Impact:** High · **Risk:** High · **Prerequisite:** P1.1, P1.3

### Goal

Count every row instead of a sample, for files larger than memory and for
Parquet, using DuckDB (free, open-source, an ordinary pip package that runs
in-process).

### Subtasks

| Subtask | Est. |
|---|---|
| `backend: pandas \| duckdb` config; pandas stays the default | 45 min |
| Behind an interface, run each check's counting step as SQL on the file | 2 h |
| SQL for null counts, range / enum / pattern rules, date order, placeholders | 3 h |
| SQL for duplicate rows and referential integrity (orphans, key uniqueness) | 2 h |
| Outliers: percentiles and standard deviation in SQL; fuzzy matching stays in Python on distinct values | 2 h |
| Equivalence tests: each SQL check agrees with its pandas version on the same fixtures; recall 100% on the CI data under both backends | 2 h |
| Measure on NYC 311 (full file vs sample): run time and findings | 1 h |

### Expected outcome

`backend: duckdb` gives the same finding types with exact full-file counts,
and the case study states how full-file counts differ from the 50,000-row
sample.

### Result

Built differently from the subtasks: instead of rewriting each check's
counting in SQL (a second implementation of every detector, which could drift
from the first), DuckDB does the reading and the checks keep their pandas code.

- `agent/fullscan.py`: DuckDB copies the file once, every column as text,
  into a temporary database on disk, so the file need not fit in memory.
  Tasks get a `FullFrame` that loads one complete column at a time and types
  it with pandas' CSV reader. Typing is per column, so a column is typed
  exactly as a whole-file `read_csv` would type it. The same code on the same
  rows gives the same answers.
- Loaded columns stay cached up to `execution.cache_mb` (default 512). A
  check that needs more than `df[col]` / `df[[cols]]` fails loudly instead
  of loading the whole file.
- `duplicate_rows` builds its row IDs a column at a time and loads only the
  rows that are in a duplicate group.
- Parquet is read through DuckDB for both the sample and the full scan.
- Turn it on with `execution.backend: duckdb` or `--backend duckdb`. If the
  `duckdb` package is missing, the run falls back to the sample with a
  warning.
- `ci/compare_backends.py` compares two run records. CI runs the agent under
  both backends, then runs recall and the gate after each and compares the
  two.
- Equivalence: `tests/test_fullscan.py` runs every task under both backends
  on four datasets (planted defects, adversarial, clean, Parquet) and
  requires identical findings. CI data: 53/53 recall and the gate passes
  under both, and `compare_backends` agrees on all 9 tasks. On the
  50,099-row NYC 311 file the findings are identical, at 14.1 s vs 14.6 s.
- Measured on a 500,408-row NYC 311 download (see
  [CASE_STUDY.md](../../CASE_STUDY.md#every-row-against-a-sample-duckdb-backend)):
  - Time and peak memory: 15.2 s and 626 MB for the sample, 299 s and
    1,114 MB for the full scan. With `cache_mb: 4096` the checks took 141 s
    instead of 296 s, at about 1 GB.
  - Rates agree within tenths of a point.
  - Pair counts do not: exact duplicates go from 2 to 213, and 60 s
    resubmissions from 167 to 13,514.
  - Rare placeholders appear in 6 more columns.
  - Five columns exceed the categorical cardinality limit on the full file
    and are skipped.
- Fixed along the way:
  - The IQR quartiles overflowed at the float limit, a pre-existing bug the
    property test found on main.
  - Two runs in the same second overwrote each other's run record.
- 21 deliberate breaks of the backend, the duplicate row IDs and the
  comparison script were all caught by tests. Two of them (row IDs that
  confused a value with a null, and overwritten run records) were missed at
  first and now have tests.
- 738 tests on pandas 2 and 3.
- Not covered by mutation testing: `fullscan.py` is copied for mutmut but is
  not in `source_paths`.

## F6 — Mutation coverage of the full-file backend

**Status:** ✅ Done — commit `07b8e2b` on `feature/f6-mutmut-coverage`.

**Effort:** 1–2 h · **Impact:** Low · **Risk:** Low · **Prerequisite:** F4, P1.3

### Goal

`agent/fullscan.py` (F4) is only copied for mutmut, not mutated, so nothing
measures whether the tests notice a change to it. Add it to `source_paths`,
run a full mutation run, and report its score and that of
`agent/tasks/semantic_match.py` (F2), which no full run has scored yet.

### Expected outcome

Both modules are scored, and the logic and overall scores stay above their
minimums (78% and 70%). Surviving mutants that point at untested behaviour
get tests.

### Result

- **A broken measurement, found first.** With `fullscan.py` added, a full run
  reported logic 94.6%, with 1,751 timeouts (78 before F4). Re-running
  timed-out mutants by hand showed most were survivors. Two test helpers
  wrote Parquet with `duckdb.sql()`, DuckDB's shared default connection.
  mutmut runs each mutant in a forked process, and a fork made after that
  connection was used hangs on its next query (reproduced: 0/5 forked
  children finished with the default connection, 5/5 with their own). Every
  mutant whose tests reached a Parquet test hung until killed and was counted
  as caught. The helpers now open and close their own connection, and
  CLAUDE.md lists the pitfall. The nightly runs on `main` before F6 were not
  affected: `fullscan.py` was not mutated then, and they scored 84.0% logic
  with 6 timeouts (4 and 5 December).
- **Clean run** (`fullscan.py` in `source_paths`, before new tests): 10,216
  mutants, 7 timeouts, 3.25 mutants/s (about 10× faster). Logic 83.6%,
  overall 78.8%; `fullscan` 74.8%, `semantic_match` 85.1% (its first full
  score).
- **11 new tests** for what `fullscan`'s survivors showed untested:
  - `memory_limit` and `temp_directory` reaching DuckDB, with the temporary
    database on disk;
  - `close()` releasing everything and running twice;
  - quotes in paths and column names (the test helper itself did not escape
    them);
  - one-row and header-only files, and chunk sizes;
  - a `select()` view sharing its frame's cache, and the cache measuring text
    at its real size;
  - `reset_index()` defaults and `duckdb_available()` without the package.
  Mutants that only change message text or are equivalent were left.
- **Final run:** logic 7,394/8,767 = **84.3%**, overall 8,134/10,216 =
  **79.6%**; `fullscan` **89.0%** (325/365), `semantic_match` 85.1%.
  `ci/mutation_score.py` passes.
  - The machine was heavily loaded during this run (load average about 160),
    and 44 mutants timed out. Two re-run by mutmut were survivors, so treat
    all 44 as possibly not caught.
  - 17 of the 44 are in logic functions. Worst case: logic 84.1%, overall
    79.2%.
- 749 tests on pandas 2 and 3.
- **Nightly runs since F6** (6, 7 and 8 December, commit `a35c523`): logic
  7,377/8,767 = 84.1%, overall 8,096/10,216 = 79.2%, 8 timeouts.

---

## F7 — Raise the lowest mutation scores

**Status:** ✅ Done — commit `a819e74` on `feature/f7-mutation-tests`.

**Effort:** 3–5 h · **Impact:** Low · **Risk:** Low · **Prerequisite:** F6

### Goal

Find what the surviving mutants of the three lowest-scoring modules show is
untested, and add tests for it. Explain why `data_types` scores lower in CI
than locally.

### Evidence

From the nightly run of 8 December (commit `a35c523`, pandas 3.1.2, mutmut
3.10.0). The overall project scores were logic 84.1% and overall 79.2%.

| Module | Logic | Overall | Logic survivors |
|---|---|---|---|
| `agent.tasks.data_types` | 271/369 = 73.4% | 299/471 = 63.5% | 98 |
| `agent.tasks.outliers` | 602/756 = 79.6% | 740/980 = 75.5% | 154 |
| `agent.suggest_rules` | 1,802/2,229 = 80.8% | 1,802/2,229 = 80.8% | 427 |

- `data_types` scored 76.4% logic in the last full local run (F6, pandas
  2.2.3, mutmut 3.9), against 73.4% in CI. The pandas version is the likely
  cause: some code paths differ between pandas 2 and 3. This is not yet
  confirmed.
- On the overall score, which also counts report-formatting code, the
  lowest after `data_types` are `data_dictionary` (73.4%),
  `categorical_cleaning` (74.3%), `missing_values` and `outliers` (75.5%
  each). Their logic scores are 81.2% or higher, so this item leaves them
  out.

### Subtasks

| Task | Effort |
|---|---|
| Run mutmut on pandas 3 locally (the `venv-pd3` setup) and confirm, or rule out, the version as the cause of the `data_types` gap | 30 min |
| List the logic survivors of `data_types` and sort them: untested behaviour, message text only, or equivalent | 45 min |
| Same for `outliers` | 45 min |
| Same for `suggest_rules`, starting with the functions that have the most survivors | 1 h |
| Add unit tests in `test_detectors.py` (or the module's own test file) for the untested behaviour; break each tested branch once to see the new test fail | 1–2 h |
| One full `python -m mutmut run`, then `ci/mutation_score.py`; record the scores here | 30 min (+ run time) |

### Expected outcome

- Each of the three modules reaches at least 85% logic, or the remaining
  survivors are recorded as equivalent or text-only, with examples.
- The project logic score rises above its current 84.1%. The minimums
  (78% logic, 70% overall) are not raised in this item.
- The CI and local difference for `data_types` is explained, with a run that
  shows it.
- Tests only: no change to detector behaviour, so QUICKSTART's planted
  findings stay the same.

### Result

- **Survivors sorted.** Taken from the nightly run's survivor list and read
  with `mutmut show`. Most were untested behaviour, not wording:
  - `data_types`: the inclusive thresholds (identifier, categorical, 80%
    date parse, 95% number parse), every column statistic, the null and
    unique rates, and the config keys and report of `run`.
  - `outliers`: the full result of the edge cases (no numbers, a constant
    column, quartiles that overflow, one value, std of exactly 1), values
    on a fence, the cap of five examples, the year-range settings and the
    report path.
  - `suggest_rules`: the confidence and evidence of each extraction rule,
    the limits of a list (50 values, 40 characters, 3 words), exact
    validation and vocabulary messages, the LLM path (fake clients only),
    the whole written file, the printed summary and the CLI flags.
- **122 new tests** (749 → 871), passing on pandas 2.2.3 and 3.1.2.
- **One code change.** `outliers.py` had a fallback for pandas without
  `format='mixed'`. `requirements.txt` needs pandas 2.0+, which always has
  it, and no input tried (dicts, lists, bytes, mixed time zones, huge
  integers…) makes the call raise on pandas 2.2.3 or 3.1.2. The fallback was
  dead code, and 20 of the survivors. It was removed.
- **Why `data_types` scored lower in CI (73.4%) than locally (76.4%).** The
  difference was 11 mutants in the timestamp statistics of `_column_stats`:
  - 8 were timeouts in the local F6 run (the heavily loaded one), counted as
    caught. In CI they survived.
  - 3 remove `utc=True`. On pandas 2.2.3 that gives a `FutureWarning`, which
    fails the tests. On pandas 3.1.2 it raises `ValueError`, which
    `_column_stats` catches silently, and no test checked the timestamp
    min and max.
  - A test of those statistics now catches all 11 on both versions.
- **Deliberate breaks** (`python -B`), each failing at least one test: the
  80% timestamp threshold and `utc=True` in `outliers`; the IQR rate; the
  mean rounding and `utc=True` in `data_types`; a latitude confidence and
  the `min_confidence` boundary in `suggest_rules`. Breaking the mean
  rounding first failed no test: `format_number` checks for a whole number
  before rounding, so without it a mean of 2.00002 shows as `2.0`, not
  `2`. A test for that was added (`95bf1c6`).
- **Full run** (pandas 3.1.2, mutmut 3.10.0, commit `a819e74`): 10,196
  mutants, 7 timeouts (the nightly run had 8). Logic 7,894/8,747 =
  **90.2%**, overall 8,613/10,196 = **84.5%** (was 84.1% and
  79.2%). `ci/mutation_score.py` passes.

  | Module | Logic before | Logic after | Overall after |
  |---|---|---|---|
  | `agent.tasks.data_types` | 73.4% | 354/369 = **95.9%** | 81.1% |
  | `agent.tasks.outliers` | 79.6% | 714/736 = **97.0%** | 88.8% |
  | `agent.suggest_rules` | 80.8% | 2,126/2,229 = **95.4%** | 95.4% |

  Other modules moved by one or two mutants between runs (for example
  `categorical_cleaning` 597 → 595 caught); their code did not change.
- **What still survives** in the three modules is mostly equivalent or
  invisible in CI: a zero-row branch that an earlier return makes
  unreachable, a datetime column that the text path also types as a
  timestamp, `round(inf)` being `inf`, `encoding="UTF-8"` or `None` for
  `"utf-8"`, `datetime.now(None)` on a UTC machine, and help-text wording.
  Two of the survivors (the mean rounding) are caught by `95bf1c6`, which
  this run predates.
- The CI sequence passes on both backends: 9/9 tasks, 0 warnings with
  `python -W always`, recall 53/53, gate 22/22, backends agree on all 9
  tasks.

---

## Explicitly out of scope

Recorded so these boundaries are decisions rather than oversights:

| Not doing | Reason |
|---|---|
| Auto-fixing findings | Breaks the core principle: surface evidence, let a human decide. Merging `"Amend Booking"` into `"Amend a Booking"` may be wrong, and the tool cannot know. |
| A web UI | The HTML dashboard and file-based review (P1.2) cover the need. A UI adds hosting, accounts and stored state for no analytical gain. |
| Real-time streaming validation | A different problem with a different architecture. This tool validates datasets, not event streams. |
| Paid APIs and paid warehouses | Decided on 3 December 2026: the project must cost nothing to run. Free, local alternatives replace them (F tier). |
| Replacing dbt tests or Great Expectations | Complementary, not competing. This starts from a Markdown dictionary that non-technical stakeholders maintain, and runs before data reaches a warehouse. |
