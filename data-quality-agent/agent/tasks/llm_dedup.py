"""LLM-assisted semantic deduplication.

When ``llm_dedup.enabled`` is true in agent_config.yaml and an
``ANTHROPIC_API_KEY`` environment variable is set, this module passes
fuzzy near-duplicate label pairs to the configured Claude model with the
column's dictionary definition for context.  The model returns a verdict
(same / different / uncertain) and a one-line reasoning string.

The anthropic package is an optional dependency — when it is not installed
or the API key is absent, this module returns early and findings are
unchanged. No response, error or timeout can raise out of `assess_pairs`:
a pair that cannot be assessed gets the verdict "uncertain".

Usage (from categorical_cleaning.py):
    from agent.tasks.llm_dedup import assess_pairs
    fuzzy_pairs = assess_pairs(
        pairs=fuzzy_pairs,
        column=col,
        dict_definition="Human-readable definition from data dictionary",
        cfg=config.get("llm_dedup", {}),
    )

Tests and the evaluation script pass `client=` (anything with
``client.messages.create(**kwargs)``) instead of building the real one.

Each assessed pair dict gains:
    "llm_verdict":    "same" | "different" | "uncertain"
    "llm_reasoning":  one-line explanation
    "llm_model":      the model that answered (from the response)
    "llm_failed":     True when the pair could not be assessed (error,
                      refusal, unreadable answer) rather than judged uncertain
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any

log = logging.getLogger(__name__)

_VERDICTS = frozenset({"same", "different", "uncertain"})
DEFAULT_MODEL = "claude-haiku-4-5-20251001"
MAX_TOKENS = 120

_SYSTEM_PROMPT = """\
You are a data quality expert reviewing label variants in a categorical column.
For each pair of labels, decide whether they represent the same concept and
should be merged in the data.

Respond with a JSON object matching this schema exactly:
{
  "verdict": "same" | "different" | "uncertain",
  "reasoning": "<one sentence, max 20 words>"
}

Rules:
- "same"      — the labels clearly refer to the same real-world concept.
- "different" — the labels clearly refer to distinct real-world concepts.
- "uncertain" — not enough context to be sure; a domain expert should decide.
"""


class AssessmentError(Exception):
    """A response that does not contain a usable verdict."""


def build_client(cfg: dict[str, Any]) -> Any | None:
    """The real Anthropic client, or None when the key or package is missing."""
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        log.debug("llm_dedup: ANTHROPIC_API_KEY not set — skipping LLM assessment")
        return None
    try:
        import anthropic  # optional dependency
    except ImportError:
        log.warning("llm_dedup: 'anthropic' package not installed — run: pip install anthropic")
        return None
    return anthropic.Anthropic(api_key=api_key, timeout=float(cfg.get("timeout", 10)))


def user_message(pair: dict[str, Any], column: str, dict_definition: str) -> str:
    return (
        f"Column: {column}\n"
        f"Definition: {dict_definition or 'No definition available.'}\n"
        f"\nPair to evaluate:\n"
        f"  Label A: {pair['a']!r}  (appears {pair['count_a']:,} times)\n"
        f"  Label B: {pair['b']!r}  (appears {pair['count_b']:,} times)\n"
        f"  String similarity score: {pair['similarity']:.0%}\n"
    )


def response_json(response: Any) -> Any:
    """The JSON value in a Messages API response's first text block.

    Raises AssessmentError for a refusal, no text block, or text that is not
    JSON (noting when the answer was cut off at max_tokens). Shared with
    agent.suggest_rules.
    """
    stop = getattr(response, "stop_reason", None)
    if stop == "refusal":
        raise AssessmentError("the model declined to answer (refusal)")
    # The answer is the first text block; thinking blocks may come before it.
    text = next((b.text for b in (getattr(response, "content", None) or [])
                 if getattr(b, "type", None) == "text"), None)
    if text is None:
        raise AssessmentError(f"no text in the response (stop_reason={stop})")
    raw = text.strip()
    # Strip markdown code fences if the model wraps the JSON.
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
        raw = raw.strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        hint = " (answer cut off at max_tokens)" if stop == "max_tokens" else ""
        raise AssessmentError(f"answer is not JSON{hint}: {raw[:80]!r}") from exc


def parse_response(response: Any) -> tuple[str, str]:
    """(verdict, reasoning) from a Messages API response.

    Raises AssessmentError for a refusal, a truncated answer, no text block,
    or text that is not the requested JSON object.
    """
    parsed = response_json(response)
    if not isinstance(parsed, dict):
        raw = json.dumps(parsed)
        raise AssessmentError(f"answer is not a JSON object: {raw[:80]!r}")
    verdict = str(parsed.get("verdict", "")).strip().lower()
    if verdict not in _VERDICTS:
        raise AssessmentError(f"verdict {parsed.get('verdict')!r} is not same/different/uncertain")
    return verdict, str(parsed.get("reasoning", "") or "")


def assess_pairs(
    *,
    pairs: list[dict[str, Any]],
    column: str,
    dict_definition: str,
    cfg: dict[str, Any],
    client: Any | None = None,
) -> list[dict[str, Any]]:
    """Return `pairs` with llm_* keys added to the pairs that were sent.

    Parameters
    ----------
    pairs:
        Output of ``_fuzzy_pairs()`` — list of dicts with keys
        'a', 'b', 'similarity', 'count_a', 'count_b'.
    column:
        Column name (used in the prompt for context).
    dict_definition:
        Dictionary definition for this column (may be empty string).
    cfg:
        The ``llm_dedup`` config block.  Expected keys:
        - enabled (bool, default False)
        - model (str, default DEFAULT_MODEL)
        - min_similarity (float, default 0.70) — pairs below it are not sent.
          Not in the shipped configs: categorical_cleaning only passes pairs
          that already meet its own similarity_threshold (0.85 by default),
          so this floor only matters when it is set above that threshold.
        - max_pairs_per_column (int, default 10) — API calls per column,
          counting failed calls, since they cost time and possibly money
        - timeout (int seconds, default 10)
    client:
        Anything with ``messages.create(**kwargs)``. Defaults to the real
        Anthropic client built from the environment.
    """
    if not cfg.get("enabled", False):
        return pairs
    if client is None:
        client = build_client(cfg)
        if client is None:
            return pairs

    model = cfg.get("model", DEFAULT_MODEL)
    min_sim = float(cfg.get("min_similarity", 0.70))
    max_pairs = int(cfg.get("max_pairs_per_column", 10))
    calls = 0

    for pair in pairs:
        if calls >= max_pairs:
            break
        if pair.get("similarity", 0) < min_sim:
            continue
        if "llm_verdict" in pair:
            continue  # already assessed (e.g. from cache)

        calls += 1
        try:
            response = client.messages.create(
                model=model,
                max_tokens=MAX_TOKENS,
                system=_SYSTEM_PROMPT,
                messages=[{"role": "user", "content": user_message(pair, column, dict_definition)}],
            )
            pair["llm_model"] = getattr(response, "model", None) or model
            pair["llm_verdict"], pair["llm_reasoning"] = parse_response(response)
        except Exception as exc:  # anything at all: the core pipeline must keep running
            log.warning("llm_dedup: could not assess pair (%r, %r): %s", pair["a"], pair["b"], exc)
            pair["llm_verdict"] = "uncertain"
            pair["llm_reasoning"] = f"Assessment failed: {exc}"
            pair["llm_failed"] = True

    return pairs
