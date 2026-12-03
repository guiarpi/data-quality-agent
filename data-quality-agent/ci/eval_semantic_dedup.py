"""Score the free semantic deduplication against labelled pairs (F2).

Free and offline. From the data-quality-agent/ directory:
    python ci/eval_semantic_dedup.py

Two labelled sets:
  held-out   ci/dedup_holdout_set.py: written before the matcher and never
             used to tune it. This is the score to report.
  seen       ci/llm_dedup_eval_set.py (P1.4's set): looked at while building
             the matcher, so its score is optimistic.

Two ways of deciding, as categorical_cleaning does:
  string     the pair is "same" when string similarity >= the threshold (0.85)
  semantic   agent.tasks.semantic_match decides when a rule applies;
             otherwise string similarity decides, as before

accuracy = pairs decided correctly / all pairs. Also reported: same-meaning
pairs found (recall of "same") and look-alikes wrongly merged (false merges).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.tasks.semantic_match import Judge  # noqa: E402
from ci.dedup_holdout_set import CASES as HOLDOUT  # noqa: E402
from ci.eval_llm_dedup import similarity  # noqa: E402
from ci.llm_dedup_eval_set import CASES as SEEN  # noqa: E402

THRESHOLD = 0.85


def decide(case: dict[str, Any], judge: Judge | None, threshold: float = THRESHOLD) -> tuple[str, str]:
    if judge is not None:
        v = judge(case["a"], case["b"])
        if v.verdict is not None:
            return v.verdict, v.reason
    sim = similarity(case["a"], case["b"])
    return ("same" if sim >= threshold else "different"), f"string similarity {sim:.2f}"


def score(cases: list[dict[str, Any]], judge: Judge | None) -> dict[str, Any]:
    rows = []
    for case in cases:
        verdict, reason = decide(case, judge)
        rows.append({**case, "verdict": verdict, "reason": reason})
    same = [r for r in rows if r["label"] == "same"]
    diff = [r for r in rows if r["label"] == "different"]
    return {
        "cases": len(rows),
        "correct": sum(r["verdict"] == r["label"] for r in rows),
        "same_found": sum(r["verdict"] == "same" for r in same), "same_total": len(same),
        "false_merges": sum(r["verdict"] == "same" for r in diff), "different_total": len(diff),
        "rows": rows,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--show", choices=["wrong", "all", "none"], default="wrong",
                   help="which pairs to list for the semantic method (default: %(default)s)")
    args = p.parse_args(argv)
    judge = Judge()
    for name, cases in (("held-out", HOLDOUT), ("seen (optimistic)", SEEN)):
        print(f"{name}: {len(cases)} pairs")
        for method, j in (("string", None), ("semantic", judge)):
            s = score(cases, j)
            print(f"  {method:<9} accuracy {s['correct']}/{s['cases']} ({s['correct'] / s['cases']:.0%})  "
                  f"same found {s['same_found']}/{s['same_total']}  "
                  f"false merges {s['false_merges']}/{s['different_total']}")
            if j is not None and args.show != "none":
                for r in s["rows"]:
                    if args.show == "all" or r["verdict"] != r["label"]:
                        mark = "ok   " if r["verdict"] == r["label"] else "WRONG"
                        print(f"    {mark} {r['a']!r} / {r['b']!r}: labelled {r['label']}, "
                              f"decided {r['verdict']} ({r['reason']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
