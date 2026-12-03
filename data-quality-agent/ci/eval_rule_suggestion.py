"""Measure rule suggestion against labelled dictionary rows (P3.1).

From the data-quality-agent/ directory:
    python ci/eval_rule_suggestion.py --deterministic   # definition text and vocabulary: free, offline
    python ci/eval_rule_suggestion.py --deterministic --set holdout   # F3's held-out rows
    python ci/eval_rule_suggestion.py --fake            # whole script with a fake LLM, no API calls
    ANTHROPIC_API_KEY=... python ci/eval_rule_suggestion.py   # with Claude: paid API

The live run sends the eval rows as dictionary tables, rows_per_request at a
time (2 requests for the 46 rows at the default 40), and scores the merged
suggestions exactly as `python -m agent.suggest_rules` would produce them
(validated, merged, at or above min_confidence), plus the LLM's alone.

Two labelled sets (--set):
  seen      ci/rule_suggestion_eval_set.py (P3.1): looked at while writing the
            vocabulary, so its vocabulary score is optimistic. The default.
  holdout   ci/rule_vocabulary_holdout_set.py (F3): written before the
            vocabulary and never used to tune it.

Scores:
  precision   suggested rules that match an expected rule / all suggested
  recall      expected rules that were suggested / all expected
  no-rule rows given a rule   rows that should get none but got one

A range matches when both bounds are equal; an enum when the values are equal
as a case-folded set; a pattern when it accepts every valid example and
rejects every invalid one. Results are written to ci/outputs/rule_eval/.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import yaml  # noqa: E402

from agent import suggest_rules  # noqa: E402
from agent.tasks import llm_dedup  # noqa: E402
from ci.rule_suggestion_eval_set import CASES  # noqa: E402
from ci.rule_vocabulary_holdout_set import CASES as HOLDOUT  # noqa: E402

SETS = {"seen": CASES, "holdout": HOLDOUT}

OUT_DIR = Path("ci/outputs/rule_eval")


class FakeClient:
    """Proposes no rules: the LLM path runs end to end, and the merged score
    equals the deterministic one."""

    def __init__(self) -> None:
        self.messages = self
        self.calls = 0

    def create(self, **kwargs: Any) -> Any:
        self.calls += 1
        return SimpleNamespace(stop_reason="end_turn", model="fake-no-rules",
                               content=[SimpleNamespace(type="text", text='{"rules": []}')])


def matches(rule: dict[str, Any], expected: tuple) -> bool:
    kind = expected[0]
    if rule["type"] != kind:
        return False
    if kind == "range":
        def same(a: Any, b: Any) -> bool:
            return (a is None and b is None) or (a is not None and b is not None and float(a) == float(b))
        return same(rule.get("min"), expected[1]) and same(rule.get("max"), expected[2])
    if kind == "enum":
        return {str(v).casefold() for v in rule["allowed"]} == {str(v).casefold() for v in expected[1]}
    regex = re.compile(rule["pattern"])
    return all(regex.match(v) for v in expected[1]) and not any(regex.match(v) for v in expected[2])


def score_case(case: dict[str, Any], suggested: list[dict[str, Any]]) -> dict[str, Any]:
    rules = [s["rule"] for s in suggested]
    unmatched_expected = list(case["expected"])
    tp = 0
    false_rules = []
    for rule in rules:
        hit = next((e for e in unmatched_expected if matches(rule, e)), None)
        if hit is None:
            false_rules.append(rule)
        else:
            unmatched_expected.remove(hit)
            tp += 1
    return {"column": case["column"], "hard": case["hard"], "expected": len(case["expected"]),
            "suggested": len(rules), "matched": tp, "missed": [list(e[:1]) + [str(x) for x in e[1:]]
                                                              for e in unmatched_expected],
            "false_rules": false_rules,
            "rules": rules}


def ratio(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    matched = sum(r["matched"] for r in rows)
    suggested = sum(r["suggested"] for r in rows)
    expected = sum(r["expected"] for r in rows)
    return {"cases": len(rows), "expected": expected, "suggested": suggested, "matched": matched,
            "precision": ratio(matched, suggested), "recall": ratio(matched, expected),
            "no_rule_rows": sum(r["expected"] == 0 for r in rows),
            "no_rule_rows_given_a_rule": sum(r["expected"] == 0 and r["suggested"] > 0 for r in rows)}


def score(suggestions: list[dict[str, Any]], cases: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    cases = CASES if cases is None else cases
    by_column: dict[str, list[dict[str, Any]]] = {}
    for s in suggestions:
        by_column.setdefault(s["rule"]["column"], []).append(s)
    rows = [score_case(c, by_column.get(c["column"], [])) for c in cases]
    return {"all": totals(rows), "hard": totals([r for r in rows if r["hard"]]),
            "easy": totals([r for r in rows if not r["hard"]]), "cases": rows}


def evaluate(cfg: dict[str, Any], client: Any | None, cases: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    cases = CASES if cases is None else cases
    entries = {c["column"]: {"definition": c["definition"], "data_type": c["data_type"]} for c in cases}
    min_conf = float(cfg.get("min_confidence", suggest_rules.DEFAULT_MIN_CONFIDENCE))

    def kept(suggestions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [s for s in suggest_rules.merge(suggestions) if s["confidence"] >= min_conf]

    text = suggest_rules.extract_all(entries)
    vocab = suggest_rules.extract_vocabulary(entries, suggest_rules.load_vocabulary(cfg), text)
    result: dict[str, Any] = {
        "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rows": len(cases),
        "min_confidence": min_conf,
        "dictionary_text": score(kept(text), cases),
        "with_vocabulary": score(kept(text + vocab), cases),
    }
    if client is not None:
        llm, info = suggest_rules.suggest_with_llm(entries, cfg, client)
        result["llm_info"] = info
        result["llm_only"] = score(kept(llm), cases)
        result["merged"] = score(kept(text + vocab + llm), cases)
    return result


def print_summary(result: dict[str, Any]) -> None:
    pct = lambda v: "—" if v is None else f"{v:.0%}"  # noqa: E731

    def block(name: str, s: dict[str, Any]) -> None:
        print(f"{name}")
        for part in ("all", "easy", "hard"):
            t = s[part]
            print(f"  {part:<5} precision {pct(t['precision']):>4} ({t['matched']}/{t['suggested']})  "
                  f"recall {pct(t['recall']):>4} ({t['matched']}/{t['expected']})  "
                  f"no-rule rows given a rule {t['no_rule_rows_given_a_rule']}/{t['no_rule_rows']}")
        for row in s["cases"]:
            for rule in row["false_rules"]:
                print(f"    wrong:  {row['column']}: {suggest_rules._description(rule)}")
            for miss in row["missed"]:
                print(f"    missed: {row['column']}: {' '.join(miss)}" + ("  (hard)" if row["hard"] else ""))

    print(f"Rule suggestion eval ({result.get('set', 'seen')}) — {result['rows']} dictionary rows, "
          f"min_confidence {result['min_confidence']}")
    block("Definition text (deterministic):", result["dictionary_text"])
    block("Definition text + vocabulary (what suggest_rules writes without an LLM):", result["with_vocabulary"])
    if "llm_info" in result:
        info = result["llm_info"]
        print(f"LLM: requested {info['model_requested']}, answered by "
              f"{', '.join(info['models_answered']) or 'no model'}; {info['requests']} request(s), "
              f"{len(info['failed_requests'])} failed, {len(info['rejected'])} proposal(s) rejected")
        block("LLM alone:", result["llm_only"])
        block("Merged (what suggest_rules writes):", result["merged"])


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--config", type=Path, default=Path("config/agent_config.yaml"),
                   help="agent config whose rule_suggestion section is used (default: %(default)s)")
    p.add_argument("--model", help="model ID; overrides the config")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--deterministic", action="store_true", help="definition-text extraction only")
    mode.add_argument("--fake", action="store_true", help="fake LLM that proposes nothing; no API calls")
    p.add_argument("--set", dest="set_name", choices=sorted(SETS), default="seen",
                   help="labelled rows to score against (default: %(default)s)")
    p.add_argument("--out-dir", type=Path, default=OUT_DIR)
    args = p.parse_args(argv)

    cfg: dict[str, Any] = {}
    if args.config.is_file():
        cfg = (yaml.safe_load(args.config.read_text(encoding="utf-8")) or {}).get("rule_suggestion") or {}
    if args.model:
        cfg["model"] = args.model
    cfg.setdefault("model", llm_dedup.DEFAULT_MODEL)

    if args.deterministic:
        client: Any = None
        label = "deterministic"
    elif args.fake:
        client, label = FakeClient(), "fake"
    else:
        client = llm_dedup.build_client({"timeout": cfg.get("timeout", 60)})
        if client is None:
            print("ERROR: needs ANTHROPIC_API_KEY and the anthropic package "
                  "(pip install anthropic), or --deterministic / --fake.", file=sys.stderr)
            return 2
        label = cfg["model"]
        per = int(cfg.get("rows_per_request", suggest_rules.DEFAULT_ROWS_PER_REQUEST))
        n = len(SETS[args.set_name])
        print(f"Calling {label}: {-(-n // per)} request(s) for {n} rows.")

    result = evaluate(cfg, client, SETS[args.set_name])
    result["mode"], result["set"] = label, args.set_name
    print_summary(result)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out = args.out_dir / f"rule_eval_{args.set_name}_{label}_{stamp}.json"
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    print(f"Wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
