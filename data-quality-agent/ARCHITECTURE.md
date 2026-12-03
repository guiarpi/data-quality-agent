# Data Quality Agent — Architecture

```mermaid
flowchart TD

    subgraph INPUTS ["  Inputs  "]
        CSV[("CSV File")]
        MD[("Data Dictionary\n.md file")]
        CFG["agent_config.yaml\ncsv_path · dict_path\nsample_rows · thresholds"]
    end

    subgraph ANALYSIS ["  DataDictionaryTask  "]
        PARSE["Parse dictionary\nread markdown pipe table"]
        SAMPLE["Sample CSV\nrandom · stratified · head\nsample_rows, seeded"]
        GAPS["Gap analysis\n① Missing definitions\n   CSV cols with no dict entry\n② Dictionary-only vars\n   dict entries absent from CSV\n③ Type inconsistencies\n   boolean / integer / timestamp / string"]
        FILTER["Filter via Knowledge Base\nsuppress false positives within\ntolerance of the accepted level\nre-raise those now worse\nannotate with prior human notes"]
    end

    subgraph KB_STORE ["  Knowledge Base  "]
        KB[("learnings.json\ncolumn · issue_type\nresolution · note\nobserved_value · tolerance\ncreated_at")]
    end

    subgraph OUTPUTS ["  Outputs  "]
        REPORT[("Markdown Report\noutputs/reports/\ndata_dictionary_report_\nYYYYMMDD_HHMMSS.md")]
    end

    subgraph REVIEW ["  Human Review Loop (terminal)  "]
        SHOW["Show finding\n+ fuzzy match suggestions\n  difflib similarity score"]
        DECIDE{"Human\ndecision"}
        FIX["[m] Fix dictionary\nrename variable in .md\npreserves all other content"]
        LABEL["[f] false positive\n[c] confirmed issue\n[k] known exception\nsave to learnings.json"]
    end

    subgraph NEXT ["  Next Run  "]
        SUPPRESS["Known false positives\nsuppressed automatically\nReport focuses on\nnew / unresolved issues"]
    end

    %% Data flow into analysis
    CFG --> ANALYSIS
    CSV --> SAMPLE
    MD --> PARSE
    KB --> FILTER

    %% Internal analysis flow
    PARSE --> GAPS
    SAMPLE --> GAPS
    GAPS --> FILTER

    %% Analysis outputs
    FILTER --> REPORT
    FILTER --> SHOW

    %% Review loop
    SHOW --> DECIDE
    DECIDE -->|naming mismatch| FIX
    DECIDE -->|label finding| LABEL

    %% Feedback back into source files
    FIX -->|updates| MD
    LABEL -->|persists to| KB

    %% Knowledge base feeds next run
    KB -.->|"loaded at start\nof every run"| FILTER

    %% Next run outcome
    KB --> SUPPRESS
```

## Component summary

| Component | File | Purpose |
| --- | --- | --- |
| Runner | `agent/runner.py` | CLI entry point, loads config, calls tasks then review |
| Task — Data Dictionary | `agent/tasks/data_dictionary.py` | Gap detection: missing definitions, extra vars, type conflicts |
| Task — Missing Values | `agent/tasks/missing_values.py` | Null profiling: always-null, high-null columns |
| Task — Data Types | `agent/tasks/data_types.py` | Column profiling: semantic type, cardinality, stats, samples |
| Task — Impossible Values | `agent/tasks/impossible_values.py` | Domain rule evaluation: range, date order, logical dependency |
| Task — Invalid Entries | `agent/tasks/invalid_entries.py` | Format checks: enum, regex pattern, placeholder detection, whitespace |
| Task — Outliers | `agent/tasks/outliers.py` | IQR + Z-score on numeric columns; temporal outliers on timestamps |
| Task — Categorical Cleaning | `agent/tasks/categorical_cleaning.py` | Case variants, fuzzy near-duplicates (difflib), low-frequency categories |
| Reviewer | `agent/review/reviewer.py` | Review queue (`ReviewItem`), pluggable `ReviewSource` (terminal prompts with fuzzy suggestions and dictionary fix, or scripted), `apply_decision()` |
| File review | `agent/review/file_review.py` | `review.mode: file` — writes `pending_review.yaml`, applies decisions on the next run, before the tasks |
| Knowledge Base | `knowledge/knowledge_base.py` | Load / save / query learnings.json; `check()` suppresses a false positive only within tolerance of its accepted magnitude |
| HTML Reporter | `agent/report/html_report.py` | Single self-contained HTML dashboard combining all task reports with KPI cards |
| LLM Dedup | `agent/tasks/llm_dedup.py` | Optional claude-haiku-4-5 semantic assessment of fuzzy label pairs |
| Rule Suggestion | `agent/suggest_rules.py` | `python -m agent.suggest_rules`: range / enum / pattern rules from the dictionary text (and optionally Claude), dry-run on the sample, written to `suggested_rules_<stamp>.yaml` for review; never applied automatically |
| Sampling | `agent/sampling.py` | `load_sample()` — the only place CSVs are read; random / stratified / head, seeded, chunked; only empty cells are null |
| CI Data Generator | `ci/generate_ci_data.py` | Synthetic 2,000-row CSV for GitHub Actions runs, plus `planted.json` listing every planted defect |
| CI Config | `ci/ci_agent_config.yaml` | Agent config used in CI (points at synthetic CSV) |
| Recall Check | `ci/check_recall.py` | Runs the tasks and exits non-zero if any defect in `planted.json` was not detected |
| Quality Gate | `ci/quality_gate.py` | Parses reports and exits non-zero if a total falls outside its (min, max) range |
| GitHub Actions | `.github/workflows/data_quality.yml` | CI/CD workflow: runs on push/PR, enforces gate, uploads artifacts |
| Config | `projects/<name>/agent_config.yaml` | Per-project paths and thresholds |
| Learnings | `projects/<name>/knowledge/learnings.json` | Human decisions, isolated per project |

## The feedback loop in plain English

1. **Run** — agent compares CSV against dictionary, filters anything already reviewed, writes report
2. **Review** — human labels each finding; naming mismatches can fix the dictionary in place
3. **Learn** — labels persist to `learnings.json`, with the finding's magnitude (null rate, violation rate, …) at review time
4. **Next run** — false positives are suppressed while they stay within tolerance of that magnitude; the report shrinks to only what is new, unresolved, or **previously accepted but now worse** (shown with both values)
