"""Mutation score and gate (backlog P1.3).

Run after `python -m mutmut run`, from the data-quality-agent/ directory:
    python ci/mutation_score.py
    python ci/mutation_score.py --min-logic 0.78 --min-overall 0.70

mutmut changes the code one small edit at a time (flips a comparison, swaps a
default, drops an argument) and reruns the tests. A change no test notices
"survives": that line could be broken without CI failing.

Two scores are reported:
  logic    every function except report rendering. These mutants change what
           the agent finds, suppresses or passes to the review loop, so the
           gate is strict here.
  overall  everything, including the Markdown report wording, which is checked
           by targeted tests (sections, counts, order) rather than word for word.

A mutant counts as caught when a test failed (killed) or it hung (timeout).
Mutants with no covering test count as not caught.

Exits 1 when a score is below its minimum, 2 when mutmut has no results or
the run was incomplete.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections import Counter, defaultdict

# Functions whose mutants only change report text. Matched against the mangled
# mutant name, e.g. agent.tasks.outliers.x__render_report__mutmut_12.
REPORT_FUNCTIONS = re.compile(r"\.x_+(render_report|findings_table)__mutmut_")
CAUGHT = {"killed", "timeout"}

DEFAULT_MIN_LOGIC = 0.78
DEFAULT_MIN_OVERALL = 0.70


def load_results() -> dict[str, str]:
    """{mutant name: status} from `mutmut results --all true`."""
    out = subprocess.run(
        [sys.executable, "-m", "mutmut", "results", "--all", "true"],
        capture_output=True, text=True, check=False,
    ).stdout
    results = {}
    for line in out.splitlines():
        name, sep, status = line.strip().rpartition(": ")
        if sep and "__mutmut_" in name:
            results[name] = status.strip()
    return results


def module_of(name: str) -> str:
    return name.split(".x", 1)[0]


def score(statuses: list[str]) -> tuple[int, int, float]:
    caught = sum(s in CAUGHT for s in statuses)
    total = sum(s != "skipped" for s in statuses)
    return caught, total, (caught / total if total else 1.0)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--min-logic", type=float, default=DEFAULT_MIN_LOGIC)
    p.add_argument("--min-overall", type=float, default=DEFAULT_MIN_OVERALL)
    args = p.parse_args(argv)

    results = load_results()
    if not results:
        print("ERROR: no mutmut results found — run `python -m mutmut run` first.", file=sys.stderr)
        return 2
    unchecked = sum(s == "not checked" for s in results.values())
    if unchecked:
        # A run limited to some mutants (`mutmut run "agent.tasks.x*"`) resets
        # the rest to "not checked"; a score over that would be meaningless.
        print(f"ERROR: {unchecked:,} mutants are not checked — run the full "
              "`python -m mutmut run` before scoring.", file=sys.stderr)
        return 2

    logic = {n: s for n, s in results.items() if not REPORT_FUNCTIONS.search(n)}
    print(f"Mutation testing: {len(results):,} mutants")
    print(f"  statuses: {dict(Counter(results.values()).most_common())}")
    print()
    print(f"  {'module':<40} {'logic':>16} {'overall':>16}")
    by_module: dict[str, list[str]] = defaultdict(list)
    for name in results:
        by_module[module_of(name)].append(name)
    for module in sorted(by_module):
        names = by_module[module]
        lc, lt, ls = score([logic[n] for n in names if n in logic])
        oc, ot, os_ = score([results[n] for n in names])
        print(f"  {module:<40} {lc:>5}/{lt:<5} {ls:>5.1%} {oc:>5}/{ot:<5} {os_:>5.1%}")

    lc, lt, ls = score(list(logic.values()))
    oc, ot, os_ = score(list(results.values()))
    print()
    print(f"  logic score:   {lc:,}/{lt:,} = {ls:.1%}  (minimum {args.min_logic:.0%})")
    print(f"  overall score: {oc:,}/{ot:,} = {os_:.1%}  (minimum {args.min_overall:.0%})")

    failed = []
    if ls < args.min_logic:
        failed.append(f"logic score {ls:.1%} < {args.min_logic:.0%}")
    if os_ < args.min_overall:
        failed.append(f"overall score {os_:.1%} < {args.min_overall:.0%}")
    if failed:
        print("\nFAIL: " + "; ".join(failed))
        print("List survivors with `python -m mutmut results` and inspect one with "
              "`python -m mutmut show <name>`.")
        return 1
    print("\nPASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
