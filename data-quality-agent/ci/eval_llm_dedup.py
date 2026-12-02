"""Measure how often the LLM deduplication agrees with human labels (P1.4).

Run on demand, not on every commit: it calls the paid Claude API once per
labelled pair (42 calls; at Claude Haiku 4.5 prices, a few US cents), and
results can vary between runs and between model versions.

From the data-quality-agent/ directory:
    ANTHROPIC_API_KEY=... python ci/eval_llm_dedup.py
    python ci/eval_llm_dedup.py --model claude-haiku-4-5-20251001 --config config/agent_config.yaml
    python ci/eval_llm_dedup.py --fake      # no API calls: checks the script itself

Scores, against the labels in ci/llm_dedup_eval_set.py:
  agreement   correct / decided — how often a same/different verdict is right
  coverage    decided / all — how often the model commits instead of
              answering "uncertain" (failed calls count as not decided)
  accuracy    correct / all

The model that answered (from each API response) and the scores are written
to ci/outputs/llm_eval/, one JSON file per run, so runs on different models
can be compared.
"""
from __future__ import annotations

import argparse
import difflib
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import yaml  # noqa: E402

from agent.tasks import llm_dedup  # noqa: E402
from agent.tasks.categorical_cleaning import _normalise  # noqa: E402
from ci.llm_dedup_eval_set import CASES  # noqa: E402

OUT_DIR = Path("ci/outputs/llm_eval")


class FakeClient:
    """Answers "same" for every pair: a fixed baseline, and a way to run the
    whole script without network access or cost."""

    def __init__(self) -> None:
        self.messages = self

    def create(self, **kwargs: Any) -> Any:
        return SimpleNamespace(
            stop_reason="end_turn", model="fake-always-same",
            content=[SimpleNamespace(type="text", text='{"verdict": "same", "reasoning": "fake"}')],
        )


def similarity(a: str, b: str) -> float:
    """Same measure as categorical_cleaning._fuzzy_pairs."""
    return round(difflib.SequenceMatcher(None, _normalise(a), _normalise(b)).ratio(), 3)


def ratio(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def scores(rows: list[dict[str, Any]]) -> dict[str, Any]:
    decided = [r for r in rows if r["verdict"] in ("same", "different")]
    correct = [r for r in decided if r["verdict"] == r["label"]]
    return {
        "cases": len(rows),
        "decided": len(decided),
        "correct": len(correct),
        "uncertain": sum(r["verdict"] == "uncertain" and not r["failed"] for r in rows),
        "failed": sum(r["failed"] for r in rows),
        "agreement": ratio(len(correct), len(decided)),
        "coverage": ratio(len(decided), len(rows)),
        "accuracy": ratio(len(correct), len(rows)),
    }


def evaluate(client: Any, model: str, timeout: float = 30) -> dict[str, Any]:
    cfg = {"enabled": True, "model": model, "min_similarity": 0.0,
           "max_pairs_per_column": 1, "timeout": timeout}
    rows = []
    for case in CASES:
        pair = {"a": case["a"], "b": case["b"], "similarity": similarity(case["a"], case["b"]),
                "count_a": case["count_a"], "count_b": case["count_b"]}
        llm_dedup.assess_pairs(pairs=[pair], column=case["column"],
                               dict_definition=case["definition"], cfg=cfg, client=client)
        rows.append({
            **{k: case[k] for k in ("column", "a", "b", "label", "hard")},
            "similarity": pair["similarity"],
            "verdict": pair.get("llm_verdict", "uncertain"),
            "reasoning": pair.get("llm_reasoning", ""),
            "failed": bool(pair.get("llm_failed", "llm_verdict" not in pair)),
            "model": pair.get("llm_model"),
        })

    confusion = Counter(f"{r['label']}->{r['verdict']}" for r in rows)
    return {
        "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model_requested": model,
        "models_answered": sorted({r["model"] for r in rows if r["model"]}),
        "scores": scores(rows),
        "scores_hard": scores([r for r in rows if r["hard"]]),
        "scores_easy": scores([r for r in rows if not r["hard"]]),
        "confusion": dict(sorted(confusion.items())),
        "cases": rows,
    }


def print_summary(result: dict[str, Any]) -> None:
    def line(name: str, s: dict[str, Any]) -> str:
        pct = lambda v: "—" if v is None else f"{v:.0%}"  # noqa: E731
        return (f"  {name:<6} {s['cases']:>3} cases  agreement {pct(s['agreement']):>4} "
                f"({s['correct']}/{s['decided']})  coverage {pct(s['coverage']):>4}  "
                f"uncertain {s['uncertain']}  failed {s['failed']}")

    print(f"LLM dedup eval — requested {result['model_requested']}, "
          f"answered by {', '.join(result['models_answered']) or 'no model'}")
    print(line("all", result["scores"]))
    print(line("hard", result["scores_hard"]))
    print(line("easy", result["scores_easy"]))
    wrong = [r for r in result["cases"] if r["verdict"] in ("same", "different") and r["verdict"] != r["label"]]
    if wrong:
        print("  Disagreements:")
        for r in wrong:
            print(f"    {r['column']}: {r['a']!r} / {r['b']!r} — labelled {r['label']}, "
                  f"model said {r['verdict']} ({r['reasoning']})")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--config", type=Path, default=Path("config/agent_config.yaml"),
                   help="agent config whose llm_dedup.model is evaluated (default: %(default)s)")
    p.add_argument("--model", help="model ID; overrides the config")
    p.add_argument("--fake", action="store_true", help="use a fake client that always says 'same'")
    p.add_argument("--out-dir", type=Path, default=OUT_DIR)
    args = p.parse_args(argv)

    cfg: dict[str, Any] = {}
    if args.config.is_file():
        cfg = (yaml.safe_load(args.config.read_text(encoding="utf-8")) or {}).get("llm_dedup") or {}
    model = args.model or cfg.get("model") or llm_dedup.DEFAULT_MODEL

    if args.fake:
        client: Any = FakeClient()
    else:
        client = llm_dedup.build_client({"timeout": 30})
        if client is None:
            print("ERROR: needs ANTHROPIC_API_KEY and the anthropic package "
                  "(pip install anthropic), or --fake.", file=sys.stderr)
            return 2
        print(f"Calling {model} once per pair: {len(CASES)} API calls.")

    result = evaluate(client, model)
    result["fake"] = args.fake
    print_summary(result)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    label = "fake" if args.fake else model
    out = args.out_dir / f"eval_{label}_{stamp}.json"
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
