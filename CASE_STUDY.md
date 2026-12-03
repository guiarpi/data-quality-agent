# Case study: NYC 311 Service Requests

A record of what the Data Quality Agent found when pointed at real public data,
and what building it taught us. Every figure below comes from an actual run —
the reports are reproducible by following [QUICKSTART.md](QUICKSTART.md).

**Dataset:** [NYC 311 Service Requests from 2010 to Present][nyc311] (asset
`erm2-nwe9`)
**Sample:** 50,000 rows drawn at random (seed 42) from 50,099 downloaded by
[`download_sample.py`](examples/nyc311/download_sample.py): every request
created in 224 random 30-minute windows between 1 December 2025 and
1 December 2026, so the sample spans all twelve months and every hour of the
day. 44 columns, downloaded 1 December 2026.
**Configuration:** [`examples/nyc311/agent_config.yaml`](examples/nyc311/agent_config.yaml) —
5 domain rules, 3 validation rules

> **Earlier version of this study.** The first run used the API's default
> download, which returns the newest records first: its 50,000 rows covered only
> 14–19 August 2026. Several figures were artefacts of that window — most
> importantly the headline, which fell from 20.4% to 2.5% on a year-wide
> sample. See [the headline finding](#the-headline-finding) and
> [A sample of the newest rows is not a sample](#a-sample-of-the-newest-rows-is-not-a-sample).

---

## Summary of findings

| Finding | Scale | Why it matters |
|---|---|---|
| `resolution_action_updated_date` earlier than `created_date` | 1,218 rows (2.5%) | Resolution timestamps truncated to midnight. Concentrated in HPD and in recent records (12.3% in the final week). Resolution-time metrics on recent data are wrong. |
| `park_facility_name` = `"Unspecified"` / `"N/A"` | 49,985 of 50,000 rows | A column that is 0% null and carries almost no information. |
| `open_data_channel_type` = `"UNKNOWN"` | 4,232 rows (8.5%) | Channel attribution unreliable for roughly 1 in 12 requests. |
| Padded street numbers (`EAST   94 STREET`) | 4,451 rows (9.2%) in `incident_address` and `street_name` | Address joins and deduplication on raw strings will miss matches. |
| `police_precinct` = `"Unspecified"` | 905 rows (1.8%) | Geographic joins will silently drop or misgroup these. |
| `closed_date` earlier than `created_date` | 21 of 47,466 rows (<0.1%) | Mostly sub-minute clock differences between systems. |
| `longitude` outliers | 1,833 rows by IQR, 686 by Z-score | The two methods disagree by a factor of almost three; see [Outliers](#other-findings-worth-noting). |
| Dictionary coverage | 44/44 columns matched | No schema drift between published dictionary and delivered data. |
| Same complaint, same address, each filed within 60 s of the previous | 1,404 rows (2.8%) in 973 groups | Repeat reports of one incident, often by several callers. Counting requests overstates incidents. The largest group is 12 "Loud Music/Party" reports from one address over 7 minutes. |
| Exact duplicate requests (identical apart from `unique_key`) | 19 rows (<0.1%) in 11 groups | One group is 9 identical requests. Small, but every count and average downstream includes them. |

---

## The headline finding

The most consequential result is still the date-ordering violation — but its
size depends entirely on *which* rows you look at.

The rule is simple — a request cannot be *updated* before it was *created* — and
it fired on 1,218 of 49,114 evaluable rows (2.5%). The samples show the cause:

```
2026-11-20 05:37:16  >  2026-11-20 00:00:00   (HPD)
2026-06-03 07:50:10  >  2026-06-03 00:00:00   (DOB)
2026-11-29 01:34:04  >  2026-11-29 00:00:00   (HPD)
```

`created_date` carries full precision. `resolution_action_updated_date` is
often truncated to midnight: 90.1% of the violating resolution timestamps are
exactly `00:00:00`, and 95.3% fall on the same calendar day as creation. For
any such request, the resolution appears to precede creation.

It is not spread evenly:

- **By agency.** HPD accounts for 860 of the 1,218 violations (71%) but only 23%
  of requests; DOB and DSNY account for most of the rest. NYPD, the largest
  agency (43% of requests), contributes none.
- **By age.** The rate is 0.7–4.0% for most months, 9.2% for requests created in
  November 2026 and 12.3% for the final week. Recent, still-open requests carry
  a date-only resolution stamp far more often than settled ones.

That second point explains the first version of this study, which reported
**20.4%**. Its sample was the newest five days of data, exactly where the
problem is most concentrated. The defect is real; its prevalence was overstated
eightfold by the sample.

**Why this is the interesting kind of bug:** every affected record looks
complete. Both fields are populated, both are valid dates, nothing is null. A
completeness check passes. A type check passes. Only a *relational* rule — one
field compared against another — catches it. Any dashboard reporting resolution
time for recent HPD requests produces plausible-looking numbers that are wrong.

---

## Nulls are a weaker signal than they look

The run surfaced 10 high-null columns (over 50% empty) and zero always-null
columns:

| Column | Null rate |
|---|---|
| `taxi_company_borough` | 99.9% |
| `road_ramp` | 99.7% |
| `bridge_highway_direction` | 99.7% |
| `due_date` | 99.6% |
| `bridge_highway_name` | 99.5% |
| `bridge_highway_segment` | 99.5% |
| `taxi_pick_up_location` | 99.0% |
| `vehicle_type` | 95.5% |
| `facility_type` | 94.0% |
| `descriptor_2` | 50.1% |

None of these is a defect. They are *conditional* fields — `vehicle_type` only
applies to taxi complaints, `bridge_highway_name` only to bridge incidents. A
tool that reports ten critical issues here is generating noise, and a reviewer
who sees noise ten runs in a row stops reading the reports.

Set that against `park_facility_name`, which is **0% null, and 49,985 of its
50,000 values are `"Unspecified"` or `"N/A"`**. By null rate it is the
healthiest column in the dataset. It contains almost no information.

Two lessons follow:

1. **Null rate alone cannot distinguish broken from conditional.** That judgment
   requires domain knowledge, which is why the agent surfaces candidates with
   evidence and defers the decision to a human, recording it once in the
   knowledge base rather than re-asking every run.
2. **Placeholder detection is not optional.** Functional nulls disguised as
   values — `"Unspecified"`, `"N/A"`, `"UNKNOWN"`, `"Missing"` — are invisible to
   null checks and appeared in eleven separate columns in this dataset.

---

## Other findings worth noting

**Type inconsistencies (2).** `latitude` and `longitude` are declared as `Number`
in the published dictionary but hold non-integer floats. This is a dictionary
imprecision rather than a data defect — a good example of a finding a human
should mark as a false positive once, after which it stays suppressed — unless
the share of failing values later grows beyond the configured tolerance, in
which case it is raised again as "previously accepted, now worse".

**Categorical inconsistencies.** One column with case variants (`city`:
`BROOKLYN` and `Brooklyn`), no fuzzy near-duplicate pairs, and fourteen columns
with low-frequency categories. The low-frequency findings in `agency` are
legitimate small agencies (`OTI`, 5 records; `OOS`, the Office of the Sheriff,
66 records) rather than data-entry errors — again, exactly the kind of call
that needs a human and only needs making once.

**Outliers.** IQR flagged 1,833 `longitude` values while Z-score flagged 686.
The divergence is the point: longitude here is strongly skewed by geography, so
IQR's robustness to skew makes it the more trustworthy signal. Reporting both
side by side lets the reviewer make that call instead of the tool silently
picking a statistical assumption.

---

## Every row against a sample (DuckDB backend)

With `--backend duckdb` the agent counts every row of the file instead of a
sample (backlog F4). To see what that changes, a larger file was downloaded:
500,408 rows from 178 six-hour windows over the same year
(`download_sample.py --start 2025-12-01 --end 2026-12-01 --window-minutes 360
--target-rows 500000 --seed 42`, 413 MB). The same configuration was run
twice on it: the default backend, which reads a random 50,000-row sample
(seed 42), and DuckDB, which reads all 500,408 rows.

| | Sample (50,000 rows) | Full file (500,408 rows) |
|---|---|---|
| `created_before_closed` | 15 (0.03%) | 183 (0.04%) |
| `created_before_resolution_update` | 942 (1.91%) | 9,286 (1.88%) |
| Columns with placeholders | 11 | 17 |
| `zip_format` violations | 0 | 2 (`N/A`, `n/a`) |
| `longitude` outliers (IQR) | 1,946 (3.98%) | 18,219 (3.72%) |
| `incident_zip` outliers | 2 | none (column read as text) |
| Exact duplicate rows | 2 | 213 |
| Resubmitted within 60 s | 167 (0.33%) | 13,514 (2.70%) |
| Categorical columns analysed | 15 | 10 |
| Case variants / fuzzy pairs | 1 / 2 | 0 / 0 |

Dictionary, null-rate and referential checks agree; null rates move by at most
about 0.3 points (`descriptor_2`: 50.5% → 50.8%).

**Rates are what a sample gets right.** Date-order violations, placeholder
rates and outlier rates are within a few tenths of a point. A 10% sample is a
good estimate of anything that is a share of rows.

**Pairs are what it gets wrong.** A duplicate is only visible when both rows
are drawn; at a 10% sample that is about 1% of pairs. The sample found 2 exact
duplicate rows and 167 resubmissions; the full file has 213 and 13,514 —
resubmissions are 2.7% of all requests, not 0.3%. Any check that compares rows
with each other needs every row.

**Rare values appear.** Six more columns contain a placeholder somewhere, and
two cells (`N/A`, `n/a`) break the ZIP pattern. Those two cells also make
`incident_zip` a text column, so the numeric outlier check no longer runs on
it — a full scan can stop a check that a sample ran.

**Limits tuned on a sample do not carry over.** Five columns pass the
categorical limit (`max_cardinality: 60`) in the sample but not in the full
file — `city` has 71 distinct values, `bridge_highway_direction` 150 — so they
are skipped, and with them the `BRONX`/`Bronx` case variant and both fuzzy
pairs the sample found. Raise cardinality limits when switching to a full
scan.

**Cost.** On the 50,099-row file both backends give identical findings and
take about the same time (14.1 s sample, 14.6 s DuckDB). On 500,408 rows the
sample run took 15.2 s and 626 MB peak memory; the full scan took 299 s and
1,114 MB, most of it in the duplicate-row check (151 s), which works a column
at a time to keep memory bounded. Much of that time is columns read again
after leaving the default 512 MB column cache: with `execution.cache_mb: 4096`
every column was read once and the checks took 141 s instead of 296 s, at
about 1 GB peak memory. Use the sample for routine runs and the full scan when
counts must be exact or pairs matter.

---

## Engineering learnings

### A sample of the newest rows is not a sample

The first version of this study downloaded 50,000 rows with the API's default
query. The API returns the newest records first — even inside a date filter —
so the file covered five days. The agent then read the first 50,000 rows of
whatever file it was given, which would have skewed any file sorted by date, ID
or region even with a better download.

Both are now fixed. The agent draws a seeded random sample (or a stratified one,
e.g. an equal share per month) and states the method, seed and row counts in
every report header. The NYC download script spreads its sample over a year.
The effect on the headline figure — 20.4% became 2.5% — is the argument for
doing this before trusting any number.

### pandas' default nulls hide placeholders

`pd.read_csv` turns `N/A`, `NA`, `NULL`, `None` and similar strings into NaN by
default. On this sample that silently converted 9,749 cells across six columns
into nulls, so the placeholder check never saw them and the null rates were
inflated (`facility_type` read as 99.7% null instead of 94.0%; `descriptor_2` as
60.8% instead of 50.1%). Only empty cells are now null; strings can be opted
back in through config.

### pandas 2 truncates strings at a NUL byte

The first duplicate-row check keyed each row as one string, with `\0` marking
nulls. On NYC 311 it reported 340 exact duplicates in 197 groups, and the
sample groups showed rows with different complaint types. pandas 2.2 cuts
strings at a NUL byte when grouping, counting distinct values and even hashing,
so every row with the same `created_date` and a null `closed_date` became one
"duplicate". pandas 3 does not do this, and the synthetic CI data could not
show it because its first column is unique. After grouping on the columns
themselves, the count is 19 rows in 11 groups. Reading the sample groups, not
only the totals, is what caught it.

### Codes with blanks are parsed as floats

`incident_zip` has blank cells, so pandas reads it as `float64` and `11236`
becomes `11236.0`. The ZIP pattern rule then flagged 100% of rows, although
every non-blank raw value is a valid five-digit ZIP. The original sample only
escaped because one row held the string `"No"`, which kept the column as text.
Enum and pattern rules now compare whole-number floats as integers.

### Adversarial fixtures find what normal use does not

Before release, the agent was run against a deliberately hostile dataset: mixed
date formats and timezone offsets in one column, all-null columns, single-valued
columns, unicode and emoji, embedded commas and quotes, leading and trailing
whitespace, placeholder strings, and float values at `1e308`.

It crashed twice. Neither crash was reachable through ordinary use; both were
reachable on the first contact with genuinely messy real data.

### pandas `format="mixed"` needs `utc=True`

Parsing heterogeneous date strings with `format="mixed"` but no `utc=True`
returns **object dtype** rather than `datetime64` whenever UTC offsets vary. Any
downstream `.dt` access then raises `AttributeError`, and pandas emits a
`FutureWarning` warning that this will become a hard error.

```python
# Fails on mixed offsets — returns object dtype
pd.to_datetime(s, errors="coerce", format="mixed")

# Correct
pd.to_datetime(s, errors="coerce", format="mixed", utc=True)
```

Standardised across all 12 parsing sites. Normalising to UTC is safe in this
codebase because every check compares ordering or year ranges rather than local
wall-clock time — a decision worth stating explicitly rather than leaving
implicit.

### Non-finite floats break naive formatting

A display helper contained `if isinstance(v, float) and v == int(v)`. Both
`int(float('inf'))` and `int(float('nan'))` raise. Aggregating columns with
extreme magnitudes overflows to infinity, so this is reachable on real data.
Guard non-finite values before any integer conversion.

### Booleans are numeric to pandas

`pd.api.types.is_numeric_dtype` returns `True` for boolean columns, so boolean
columns flow into IQR computation and fail with
`numpy boolean subtract not supported`. Check `is_bool_dtype` first.

### A quality gate you have never seen fail is not a quality gate

The CI gate's regex patterns were first written against *assumed* report text.
They matched nothing — so the gate passed unconditionally while verifying
nothing, which is worse than having no gate at all, because it looks green.

Patterns were rewritten against actual generated report output, then deliberately
fed data breaching each threshold to confirm the gate fails when it should.

That fix was still one-sided. Every threshold was an upper bound, so the gate
could catch a detector finding too much but never one finding nothing: with
case-variant detection broken, CI stayed green. The synthetic generator now
writes a manifest of every defect it plants, a recall check fails CI on any
planted defect that goes undetected, and the gate has minimums as well as
maximums. Breaking each of 15 detectors in turn now fails CI every time.

### Optional dependencies must degrade silently

The LLM-assisted deduplication feature degrades through three independent
layers: config disabled, no API key present, package not installed. Any of the
three results in a clean fallback to string similarity. An optional enhancement
should never be capable of breaking the core pipeline.

### Deterministic fixtures make documentation testable

The synthetic data generator is seeded, producing byte-identical output across
runs. That means the expected-findings table in QUICKSTART.md can state exact
numbers rather than approximations, which turns the documentation into a
self-test: if a reader's output differs, something is genuinely wrong.

---

## Design conclusions

**The review loop is the product.** Nine checks that produce findings are
straightforward to build. The hard part is ensuring the findings stay worth
reading by run five. Recording human review decisions and suppressing
confirmed false positives — while they stay at the level that was accepted — is
what separates a tool that gets adopted from one that gets muted.

**Surface evidence, don't auto-fix.** The agent reports that `"Amend Booking"`
and `"Amend a Booking"` are 92% similar and occur 340 and 12 times respectively.
It does not merge them. Those might be the same disposition entered two ways, or
two genuinely distinct outcomes. The tool cannot know; the analyst can.

**Config over code.** Every threshold, rule, path and exclusion lives in YAML.
The same codebase ran against a fictional SaaS support dataset and against NYC
311 without a line of Python changing. That constraint is what makes the tool
reusable rather than a one-off script.

---

## Reproducing this

```bash
cd examples/nyc311
python download_sample.py --start 2025-12-01 --end 2026-12-01 --seed 42
cd ../../data-quality-agent
python -m agent.runner --config ../examples/nyc311/agent_config.yaml
```

The window choice is reproducible from the seed, but 311 records are updated
daily, so a later download returns slightly different rows and exact figures
will differ. The *classes* of finding are stable, and the midnight-truncation
pattern in particular reproduces consistently.

See [QUICKSTART.md](QUICKSTART.md) for full setup, and
[examples/nyc311/README.md](examples/nyc311/README.md) for details on the
configuration.

[nyc311]: https://data.cityofnewyork.us/Social-Services/311-Service-Requests-from-2010-to-Present/erm2-nwe9
