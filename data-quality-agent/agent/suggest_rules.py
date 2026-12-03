"""Suggest validation rules from the data dictionary (backlog P3.1).

Reads the Markdown data dictionary and proposes `impossible_values` range
rules and `invalid_entries` enum and pattern rules, for a person to approve.
Nothing is ever added to a config automatically.

    python -m agent.suggest_rules --config config/agent_config.yaml
    python -m agent.suggest_rules --config ... --llm        # also ask Claude
    python -m agent.suggest_rules --accepted outputs/suggestions/suggested_rules_<stamp>.yaml

Three sources of suggestions:

  dictionary_text  deterministic extraction from the definition text: ranges
                   ("(0–10)", "between 1 and 5", "on a 5-point scale"), closed value lists
                   ("(email, chat, phone)", "one of a, b or c", "…: A, B or C"),
                   format tokens (YYYY-MM-DD, YYYY-MM, HH:MM), and a few
                   well-known kinds of value (counts and durations are
                   non-negative; latitude, longitude, ZIP code, email address).
                   Free, offline, always on.
  vocabulary       rules a reader knows from what a value is, when the text
                   doesn't state them (an hour of the day is 0-23, an NPS is
                   0-10, an ISO currency code is three capital letters), from
                   agent/rule_vocabulary.yaml plus the project's own terms
                   under rule_suggestion.vocabulary. Free, offline, on unless
                   rule_suggestion.use_shipped_vocabulary is false and the
                   project lists no terms. Used only where the definition text
                   gave no rule of the same kind.
  llm              Claude reads the dictionary rows and proposes rules with a
                   confidence. Opt-in (`rule_suggestion.use_llm` or --llm);
                   needs ANTHROPIC_API_KEY and the anthropic package. Every
                   proposal is validated; a failed or malformed answer is
                   recorded and the command carries on without it.

Each suggestion is dry-run against the configured CSV's sample with the
tasks' own rule evaluators, so the reviewer sees what it would flag before
accepting it. Suggestions for a column and rule type that the config already
checks are listed, not repeated.

Output: `suggested_rules_<stamp>.yaml` in `rule_suggestion.output_dir`. Set
`accept: true` on the rules you want, then run with --accepted to print them
as a config snippet to paste under `impossible_values:` / `invalid_entries:`.
"""
from __future__ import annotations

import argparse
import logging
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import yaml

log = logging.getLogger(__name__)

DEFAULT_OUTPUT_DIR = "outputs/suggestions"
DEFAULT_MIN_CONFIDENCE = 0.5
DEFAULT_WARN_RATE = 0.2
DEFAULT_ROWS_PER_REQUEST = 40
LLM_MAX_TOKENS = 4096
FILE_PREFIX = "suggested_rules_"

# Which rule types each task accepts from the suggester.
RULE_TYPES: dict[str, tuple[str, ...]] = {
    "impossible_values": ("range",),
    "invalid_entries": ("enum", "pattern"),
}
TASK_OF_TYPE = {t: task for task, types in RULE_TYPES.items() for t in types}

MAX_ENUM_VALUES = 50
MAX_ENUM_ITEM_CHARS = 40
MAX_PATTERN_CHARS = 300

# ---------------------------------------------------------------------------
# Deterministic extraction from definition text
# ---------------------------------------------------------------------------

_NUM = r"[-−]?\d+(?:\.\d+)?"
_DASH = r"(?:–|—|-|to)"
_RANGE_PATTERNS: list[tuple[re.Pattern[str], float]] = [
    (re.compile(rf"\(\s*({_NUM})\s*{_DASH}\s*({_NUM})\s*\)"), 0.9),
    (re.compile(rf"\bbetween\s+({_NUM})\s+and\s+({_NUM})\b", re.I), 0.85),
    (re.compile(rf"\bfrom\s+({_NUM})\s+to\s+({_NUM})\b", re.I), 0.8),
]
_WORD_NUMBERS = {"three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
# "on a five-point scale", "a 7-point scale": 1 to N.
_SCALE = re.compile(r"\b(\d+|three|four|five|six|seven|eight|nine|ten)[- ]point (?:rating |likert )?scale\b", re.I)
_AT_LEAST = re.compile(rf"\b(?:at least|minimum of|no less than)\s+({_NUM})\b", re.I)
_AT_MOST = re.compile(rf"\b(?:at most|maximum of|no more than|up to)\s+({_NUM})\b", re.I)

# Definitions describing a count or a duration: the value cannot be negative.
_NON_NEGATIVE_TEXT = re.compile(
    r"\b(?:number of|count of|how many|"
    r"(?:time|duration|age|tenure|length)\b[^.;]*?\bin (?:milli)?(?:seconds|minutes|hours|days|weeks|months|years)|"
    r"in (?:milli)?(?:seconds|minutes|hours|days|weeks|months|years)\b|"
    r"(?:seconds|minutes|hours|days|weeks|months|years) (?:between|since|spent|until))",
    re.I,
)
# Column names ending in a unit or count.
_NON_NEGATIVE_NAME = re.compile(
    r"(?:^|_)(?:count|cnt|num|sec|secs|seconds|ms|minutes|mins|hours|hrs|days|months|years|tenure)$",
    re.I,
)
# Words that say a quantity can be negative, which vetoes the min-0 guess.
_SIGNED = re.compile(r"\b(?:negative|change in|difference|delta|offset|balance|net(?! promoter))\b", re.I)

_FORMAT_TOKENS: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(r"\bYYYY-MM-DD\b"), r"^\d{4}-\d{2}-\d{2}$", "YYYY-MM-DD"),
    (re.compile(r"\bYYYY-MM\b(?!-DD)"), r"^\d{4}-\d{2}$", "YYYY-MM"),
    (re.compile(r"\bHH:MM\b(?!:SS)"), r"^\d{2}:\d{2}$", "HH:MM"),
    (re.compile(r"\bHH:MM:SS\b"), r"^\d{2}:\d{2}:\d{2}$", "HH:MM:SS"),
]
_ZIP = re.compile(r"\bzip(?: |_|-)?code\b|^zip$|(?:^|_)zip(?:_|$)", re.I)
_EMAIL = re.compile(r"\be-?mail address\b", re.I)
ZIP_PATTERN = r"^\d{5}(-\d{4})?$"
EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"

# Parenthesised or introduced lists that are examples, not the full set.
_EXAMPLES = re.compile(r"^\s*(?:e\.?\s?g\.?|eg|for example|for instance|such as|including|like)\b", re.I)
_EXAMPLES_BEFORE = re.compile(r"\b(?:e\.?\s?g\.?|for example|for instance|such as|including|like)\s*$", re.I)
_PAREN = re.compile(r"\(([^()]*)\)")
_ONE_OF = re.compile(r"\bone of[:\s]+([^.;()]+)", re.I)
_COLON_LIST = re.compile(r":\s*([^.;:()]+)$")
_LIST_SPLIT = re.compile(r"\s*,\s*(?:or\s+|and\s+)?|\s+or\s+|\s*/\s*")


def _number(text: str) -> float | int:
    value = float(text.replace("−", "-"))
    return int(value) if value.is_integer() else value


def _list_items(text: str) -> list[str] | None:
    """Values of a closed list such as "email, chat, phone or portal"."""
    if _EXAMPLES.match(text) or re.search(r"\betc\b|\.\.\.|…", text, re.I):
        return None
    if not re.search(r",|\bor\b|/", text):
        return None
    items = [i.strip().strip("'\"`").strip() for i in _LIST_SPLIT.split(text.strip())]
    items = [i for i in items if i]
    if len(items) < 2 or len(items) > MAX_ENUM_VALUES:
        return None
    for item in items:
        # A list of values, not a phrase: short items without sentence words.
        if len(item) > MAX_ENUM_ITEM_CHARS or len(item.split()) > 3:
            return None
        if re.search(r"\b(?:if|when|the|of|for|was|is|are|applicable)\b", item, re.I):
            return None
        if re.fullmatch(_NUM, item):
            return None  # "(0, 10)" is not an enum of labels
    if len({i.casefold() for i in items}) != len(items):
        return None
    return items


def _hint(task: str, rule: dict[str, Any], confidence: float, evidence: str) -> dict[str, Any]:
    return {"task": task, "rule": rule, "confidence": confidence,
            "sources": ["dictionary_text"], "evidence": evidence}


def extract_from_definition(column: str, definition: str, data_type: str) -> list[dict[str, Any]]:
    """Rule suggestions read directly from one dictionary row.

    Returns a list of suggestion dicts (task, rule, confidence, sources,
    evidence). Labels and descriptions are filled in later by `finish`.
    """
    from agent.tasks.data_dictionary import _classify_expected

    kind = _classify_expected(data_type or "")
    text = definition or ""
    out: list[dict[str, Any]] = []

    if kind == "integer":  # covers "Number" too
        lo = hi = None
        conf, evidence = 0.0, ""
        for pattern, c in _RANGE_PATTERNS:
            m = pattern.search(text)
            if m:
                a, b = _number(m.group(1)), _number(m.group(2))
                if a <= b:
                    lo, hi, conf, evidence = a, b, c, m.group(0)
                break
        if lo is None and hi is None:
            m = _SCALE.search(text)
            if m:
                n = _WORD_NUMBERS.get(m.group(1).casefold()) or int(m.group(1))
                if 2 <= n <= 100:
                    lo, hi, conf, evidence = 1, n, 0.8, m.group(0)
        if lo is None and hi is None:
            m_lo, m_hi = _AT_LEAST.search(text), _AT_MOST.search(text)
            if m_lo:
                lo, conf, evidence = _number(m_lo.group(1)), 0.75, m_lo.group(0)
            if m_hi:
                hi, conf = _number(m_hi.group(1)), 0.75
                evidence = f"{evidence}; {m_hi.group(0)}" if evidence else m_hi.group(0)
            if lo is not None and hi is not None and lo > hi:
                lo = hi = None
        name = column.casefold()
        if lo is None and hi is None:
            if re.search(r"\blatitude\b", text, re.I) or name in ("lat", "latitude") or name.endswith("_latitude"):
                lo, hi, conf, evidence = -90, 90, 0.7, "latitude"
            elif re.search(r"\blongitude\b", text, re.I) or name in ("lon", "lng", "longitude") or name.endswith("_longitude"):
                lo, hi, conf, evidence = -180, 180, 0.7, "longitude"
        if lo is None and hi is None and not _SIGNED.search(text):
            m = _NON_NEGATIVE_TEXT.search(text)
            if m:
                lo, conf, evidence = 0, 0.6, m.group(0)
            elif _NON_NEGATIVE_NAME.search(column):
                lo, conf, evidence = 0, 0.5, f"column name {column}"
        if lo is not None or hi is not None:
            rule: dict[str, Any] = {"type": "range", "column": column}
            if lo is not None:
                rule["min"] = lo
            if hi is not None:
                rule["max"] = hi
            out.append(_hint("impossible_values", rule, conf, evidence))
        return out

    if kind in ("boolean", "timestamp"):
        return out  # data_types already checks these

    # Text (or an unrecognised type): closed lists and formats.
    for pattern, regex, token in _FORMAT_TOKENS:
        if pattern.search(text):
            out.append(_hint("invalid_entries", {"type": "pattern", "column": column, "pattern": regex},
                             0.9, token))
            break
    else:
        if _ZIP.search(text) or _ZIP.search(column):
            out.append(_hint("invalid_entries", {"type": "pattern", "column": column, "pattern": ZIP_PATTERN},
                             0.6, "zip code (US 5-digit or ZIP+4)"))
        elif _EMAIL.search(text):
            out.append(_hint("invalid_entries", {"type": "pattern", "column": column, "pattern": EMAIL_PATTERN},
                             0.6, "email address"))

    if out:
        return out  # a column with a format is not also a list: "(HH:MM, 24-hour clock)"
    candidates: list[tuple[str, float, str]] = []
    m = _ONE_OF.search(text)
    if m:
        candidates.append((m.group(1), 0.85, m.group(0)))
    for m in _PAREN.finditer(text):
        candidates.append((m.group(1), 0.85, m.group(0)))
    m = _COLON_LIST.search(text)
    if m and not _EXAMPLES_BEFORE.search(text[:m.start()]):
        candidates.append((m.group(1), 0.75, m.group(0).lstrip(": ")))
    for body, conf, evidence in candidates:
        items = _list_items(body)
        if items:
            out.append(_hint("invalid_entries", {"type": "enum", "column": column, "allowed": items,
                                                 "case_insensitive": True}, conf, evidence.strip()))
            break
    return out


def extract_all(entries: dict[str, dict[str, str]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for column, entry in entries.items():
        out.extend(extract_from_definition(column, entry.get("definition", ""), entry.get("data_type", "")))
    return out


# ---------------------------------------------------------------------------
# Domain vocabulary (backlog F3)
# ---------------------------------------------------------------------------

VOCABULARY_PATH = Path(__file__).with_name("rule_vocabulary.yaml")
DEFAULT_VOCABULARY_CONFIDENCE = 0.6
_VOCABULARY_KINDS = ("number", "text")


class VocabularyError(ValueError):
    """A vocabulary term that cannot be used: the message names the term."""


def _column_key(column: str) -> str:
    return re.sub(r"[^0-9a-z]+", "_", column.casefold()).strip("_")


def _compile_term(entry: Any, where: str) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise VocabularyError(f"{where}: a term must be a mapping, got {entry!r}")
    name = entry.get("name")
    if not isinstance(name, str) or not name.strip():
        raise VocabularyError(f"{where}: a term needs a name")
    where = f"{where} {name!r}"
    applies_to = entry.get("applies_to")
    if applies_to not in _VOCABULARY_KINDS:
        raise VocabularyError(f"{where}: applies_to must be one of {list(_VOCABULARY_KINDS)}, got {applies_to!r}")
    compiled: dict[str, Any] = {"name": name.strip(), "applies_to": applies_to}
    for key in ("column", "definition", "unless"):
        value = entry.get(key)
        if value is None:
            compiled[key] = None
            continue
        if not isinstance(value, str) or not value:
            raise VocabularyError(f"{where}: {key} must be a regex string")
        try:
            compiled[key] = re.compile(value, re.I)
        except re.error as exc:
            raise VocabularyError(f"{where}: {key} does not compile: {exc}") from exc
    if compiled["column"] is None and compiled["definition"] is None:
        raise VocabularyError(f"{where}: needs a column regex, a definition regex or both")
    rule = entry.get("rule")
    if not isinstance(rule, dict) or "column" in rule:
        raise VocabularyError(f"{where}: rule must be a mapping without a column")
    try:
        task, clean = validate_rule(None, {**rule, "column": "_"})
    except InvalidRule as exc:
        raise VocabularyError(f"{where}: {exc}") from exc
    if (task == "impossible_values") != (applies_to == "number"):
        raise VocabularyError(f"{where}: a {clean['type']} rule does not apply to {applies_to} columns")
    del clean["column"]
    compiled["task"], compiled["rule"] = task, clean
    confidence = entry.get("confidence", DEFAULT_VOCABULARY_CONFIDENCE)
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 < confidence <= 1:
        raise VocabularyError(f"{where}: confidence must be a number above 0 and at most 1")
    compiled["confidence"] = round(float(confidence), 2)
    return compiled


def load_vocabulary(cfg: dict[str, Any], path: Path = VOCABULARY_PATH) -> list[dict[str, Any]]:
    """Compiled terms: the project's (rule_suggestion.vocabulary) first, then
    the shipped file unless rule_suggestion.use_shipped_vocabulary is false.
    Raises VocabularyError for a term that cannot be used."""
    project = cfg.get("vocabulary") or []
    if not isinstance(project, list):
        raise VocabularyError("rule_suggestion.vocabulary must be a list of terms")
    terms = [_compile_term(e, f"rule_suggestion.vocabulary[{i}]") for i, e in enumerate(project)]
    if cfg.get("use_shipped_vocabulary", True):
        shipped = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("terms") or []
        terms += [_compile_term(e, f"{path.name}[{i}]") for i, e in enumerate(shipped)]
    return terms


def extract_vocabulary(
    entries: dict[str, dict[str, str]],
    terms: list[dict[str, Any]],
    existing: Iterable[dict[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Suggestions from the vocabulary, for columns where `existing` (the
    definition-text suggestions) has no rule for the same task."""
    covered = {(s["task"], s["rule"]["column"].casefold()) for s in existing}
    out: list[dict[str, Any]] = []
    for column, entry in entries.items():
        kind = _classify_type(entry.get("data_type", ""))
        if kind in ("boolean", "timestamp"):
            continue
        applies_to = "number" if kind == "integer" else "text"
        definition = entry.get("definition", "") or ""
        if _SIGNED.search(definition):
            continue
        key = _column_key(column)
        for term in terms:
            if term["applies_to"] != applies_to or (term["task"], column.casefold()) in covered:
                continue
            hit = ((term["column"] and term["column"].search(key))
                   or (term["definition"] and term["definition"].search(definition)))
            if not hit:
                continue
            if term["unless"] and (term["unless"].search(definition) or term["unless"].search(key)):
                continue
            out.append({"task": term["task"], "rule": {**term["rule"], "column": column},
                        "confidence": term["confidence"], "sources": ["vocabulary"],
                        "evidence": f"vocabulary: {term['name']} ({hit.group(0)!r})"})
            covered.add((term["task"], column.casefold()))
    return out


# ---------------------------------------------------------------------------
# Validation (every LLM proposal, and accepted rules read back from a file)
# ---------------------------------------------------------------------------

class InvalidRule(ValueError):
    pass


def _finite_number(value: Any, key: str) -> float | int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidRule(f"{key} must be a number, got {value!r}")
    if not math.isfinite(value):
        raise InvalidRule(f"{key} must be finite")
    return _number(str(value)) if isinstance(value, float) else value


def validate_rule(task: Any, rule: Any, columns: dict[str, str] | None = None) -> tuple[str, dict[str, Any]]:
    """A clean (task, rule) or InvalidRule.

    `columns` maps casefolded column names to the dictionary spelling; when
    given, the rule's column must be one of them.
    """
    if not isinstance(rule, dict):
        raise InvalidRule("rule is not an object")
    rtype = rule.get("type")
    if rtype not in TASK_OF_TYPE:
        raise InvalidRule(f"type {rtype!r} is not one of {sorted(TASK_OF_TYPE)}")
    if task is None:
        task = TASK_OF_TYPE[rtype]
    if task not in RULE_TYPES or rtype not in RULE_TYPES[task]:
        raise InvalidRule(f"type {rtype!r} does not belong to task {task!r}")
    column = rule.get("column")
    if not isinstance(column, str) or not column.strip():
        raise InvalidRule("column is missing")
    column = column.strip()
    if columns is not None:
        if column.casefold() not in columns:
            raise InvalidRule(f"column {column!r} is not in the data dictionary")
        column = columns[column.casefold()]

    clean: dict[str, Any] = {"type": rtype, "column": column}
    if rtype == "range":
        lo = _finite_number(rule.get("min"), "min")
        hi = _finite_number(rule.get("max"), "max")
        if lo is None and hi is None:
            raise InvalidRule("a range needs min, max or both")
        if lo is not None and hi is not None and lo > hi:
            raise InvalidRule(f"min {lo} is greater than max {hi}")
        if lo is not None:
            clean["min"] = lo
        if hi is not None:
            clean["max"] = hi
    elif rtype == "enum":
        allowed = rule.get("allowed")
        if not isinstance(allowed, list) or not 2 <= len(allowed) <= MAX_ENUM_VALUES:
            raise InvalidRule(f"allowed must be a list of 2 to {MAX_ENUM_VALUES} values")
        values: list[str] = []
        for v in allowed:
            if isinstance(v, bool) or not isinstance(v, (str, int, float)) or str(v).strip() == "":
                raise InvalidRule(f"allowed value {v!r} is not a non-empty string or number")
            values.append(str(v).strip())
        if len({v.casefold() for v in values}) != len(values):
            raise InvalidRule("allowed values repeat")
        clean["allowed"] = values
        clean["case_insensitive"] = bool(rule.get("case_insensitive", True))
    else:  # pattern
        pattern = rule.get("pattern")
        if not isinstance(pattern, str) or not pattern or len(pattern) > MAX_PATTERN_CHARS:
            raise InvalidRule(f"pattern must be a regex of 1 to {MAX_PATTERN_CHARS} characters")
        try:
            re.compile(pattern)
        except re.error as exc:
            raise InvalidRule(f"pattern does not compile: {exc}") from exc
        clean["pattern"] = pattern
    for key in ("label", "description"):
        if isinstance(rule.get(key), str) and rule[key].strip():
            clean[key] = rule[key].strip()
    return task, clean


def _confidence(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return 0.5
    return round(min(1.0, max(0.0, float(value))), 2)


# ---------------------------------------------------------------------------
# LLM suggestions
# ---------------------------------------------------------------------------

_SYSTEM_PROMPT = """\
You help configure a data quality tool. You read rows of a data dictionary
and propose validation rules for a person to review. Propose a rule only when
the definition states the constraint, or when it follows from a well-known
definition (a Net Promoter Score is 0-10, a latitude is -90 to 90, a count
cannot be negative). Never guess allowed values from examples ("e.g.",
"such as") - an example list is not the full set. Most columns need no rule.

Rule types:
  range    numeric bounds:     {"type": "range", "column": C, "min": n, "max": n}
           (min or max may be omitted when only one bound is known)
  enum     closed value list:  {"type": "enum", "column": C, "allowed": [...]}
  pattern  text format regex:  {"type": "pattern", "column": C, "pattern": "^...$"}

Do not propose rules for Boolean or Timestamp columns.

Answer with one JSON object and nothing else:
{"rules": [{"type": ..., "column": ..., ..., "confidence": 0.0-1.0,
            "evidence": "<the words in the definition that justify it>"}]}
confidence: 0.9 when the definition states the rule explicitly, 0.6-0.8 when
it follows from a well-known definition, lower when unsure.
"""


def _llm_rows(entries: dict[str, dict[str, str]]) -> str:
    lines = ["| Variable | Definition | Data Type |", "| --- | --- | --- |"]
    for column, entry in entries.items():
        definition = (entry.get("definition") or "").replace("|", "/")
        lines.append(f"| {column} | {definition} | {entry.get('data_type', '')} |")
    return "\n".join(lines)


def suggest_with_llm(
    entries: dict[str, dict[str, str]],
    cfg: dict[str, Any],
    client: Any,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """(suggestions, info) from Claude. Never raises.

    info records the model that answered, how many requests were made and
    failed, and every proposal that was rejected, with the reason.
    """
    from agent.tasks import llm_dedup

    model = cfg.get("model") or llm_dedup.DEFAULT_MODEL
    per_request = max(1, int(cfg.get("rows_per_request", DEFAULT_ROWS_PER_REQUEST)))
    columns = {c.casefold(): c for c in entries}
    items = list(entries.items())
    out: list[dict[str, Any]] = []
    info: dict[str, Any] = {"used": True, "model_requested": model, "models_answered": [],
                            "requests": 0, "failed_requests": [], "rejected": []}

    for start in range(0, len(items), per_request):
        chunk = dict(items[start:start + per_request])
        info["requests"] += 1
        try:
            response = client.messages.create(
                model=model,
                max_tokens=int(cfg.get("max_tokens", LLM_MAX_TOKENS)),
                system=_SYSTEM_PROMPT,
                messages=[{"role": "user", "content": _llm_rows(chunk)}],
            )
            answered = getattr(response, "model", None) or model
            if answered not in info["models_answered"]:
                info["models_answered"].append(answered)
            parsed = llm_dedup.response_json(response)
            if not isinstance(parsed, dict) or not isinstance(parsed.get("rules"), list):
                raise llm_dedup.AssessmentError('answer has no "rules" list')
        except Exception as exc:  # the command must keep running without the LLM
            log.warning("suggest_rules: LLM request %d failed: %s", info["requests"], exc)
            info["failed_requests"].append({"columns": list(chunk), "error": str(exc)})
            continue
        for proposal in parsed["rules"]:
            try:
                if not isinstance(proposal, dict):
                    raise InvalidRule("proposal is not an object")
                task, rule = validate_rule(None, proposal, columns)
                if _classify_type(entries[rule["column"]].get("data_type", "")) in ("boolean", "timestamp"):
                    raise InvalidRule(f"{rule['column']} is a {entries[rule['column']]['data_type']} column")
            except InvalidRule as exc:
                info["rejected"].append({"proposal": proposal, "reason": str(exc)})
                continue
            evidence = proposal.get("evidence")
            out.append({"task": task, "rule": rule, "confidence": _confidence(proposal.get("confidence")),
                        "sources": ["llm"],
                        "evidence": evidence.strip()[:200] if isinstance(evidence, str) else ""})
    return out, info


def _classify_type(data_type: str) -> str | None:
    from agent.tasks.data_dictionary import _classify_expected
    return _classify_expected(data_type or "")


# ---------------------------------------------------------------------------
# Merge, label, compare with the config
# ---------------------------------------------------------------------------

def rule_content(rule: dict[str, Any]) -> tuple:
    """What a rule checks, ignoring label, description and spelling of values."""
    if rule["type"] == "range":
        return ("range", rule.get("min"), rule.get("max"))
    if rule["type"] == "enum":
        return ("enum", frozenset(str(v).casefold() for v in rule["allowed"]))
    return ("pattern", rule["pattern"])


def merge(suggestions: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """One suggestion per distinct rule: identical rules from both sources are
    merged (sources combined, highest confidence kept); different rules for
    the same column and type are both kept and noted as alternatives."""
    merged: list[dict[str, Any]] = []
    by_key: dict[tuple, dict[str, Any]] = {}
    for s in suggestions:
        key = (s["task"], s["rule"]["column"].casefold(), rule_content(s["rule"]))
        if key in by_key:
            kept = by_key[key]
            kept["sources"] = sorted(set(kept["sources"]) | set(s["sources"]))
            if s["confidence"] > kept["confidence"]:
                kept["confidence"] = s["confidence"]
            if s.get("evidence") and s["evidence"] not in kept["evidence"]:
                kept["evidence"] = f"{kept['evidence']} | {s['evidence']}" if kept["evidence"] else s["evidence"]
            continue
        s = {**s, "sources": sorted(s["sources"])}
        by_key[key] = s
        merged.append(s)
    return merged


def _label(rule: dict[str, Any]) -> str:
    base = re.sub(r"[^0-9a-z]+", "_", rule["column"].casefold()).strip("_") or "column"
    if rule["type"] == "range":
        suffix = "non_negative" if rule.get("min") == 0 and "max" not in rule else "range"
    elif rule["type"] == "enum":
        suffix = "enum"
    else:
        suffix = "format"
    return f"{base}_{suffix}"


def _description(rule: dict[str, Any]) -> str:
    c = rule["column"]
    if rule["type"] == "range":
        lo, hi = rule.get("min"), rule.get("max")
        if lo is not None and hi is not None:
            return f"{c} must be between {lo} and {hi}"
        return f"{c} must be at least {lo}" if lo is not None else f"{c} must be at most {hi}"
    if rule["type"] == "enum":
        return f"{c} must be one of: {', '.join(rule['allowed'])}"
    return f"{c} must match {rule['pattern']}"


def finish(suggestions: list[dict[str, Any]], used_labels: Iterable[str]) -> None:
    """Give every rule a unique label and a description, in place."""
    taken = set(used_labels)
    for s in suggestions:
        rule = s["rule"]
        label = rule.get("label") or _label(rule)
        if label in taken:
            n = 2
            while f"{label}_{n}" in taken:
                n += 1
            label = f"{label}_{n}"
        taken.add(label)
        rule["label"] = label
        rule.setdefault("description", _description(rule))
        # Readable key order: label, type, column, the check, description.
        order = ["label", "type", "column", "min", "max", "allowed", "case_insensitive", "pattern", "description"]
        s["rule"] = {k: rule[k] for k in order if k in rule}


def configured_rules(config: dict[str, Any]) -> list[tuple[str, str, str, dict[str, Any]]]:
    """(task, rule type, column casefolded, rule) for each rule in the config."""
    from agent.tasks.impossible_values import _detect_rule_type as iv_type
    from agent.tasks.invalid_entries import _detect_rule_type as ie_type

    out = []
    for task, detect in (("impossible_values", iv_type), ("invalid_entries", ie_type)):
        for rule in (config.get(task) or {}).get("rules") or []:
            if isinstance(rule, dict) and isinstance(rule.get("column"), str):
                out.append((task, detect(rule), rule["column"].casefold(), rule))
    return out


def _same_check(configured: dict[str, Any], suggested: dict[str, Any]) -> bool:
    """Whether a configured rule checks what the suggestion would. Lenient
    about spelling: enum values compare as a case-folded set, numbers by value."""
    try:
        if suggested["type"] == "range":
            def bound(v: Any) -> Any:
                return None if v is None else float(v)
            return (bound(configured.get("min")), bound(configured.get("max"))) == \
                (bound(suggested.get("min")), bound(suggested.get("max")))
        if suggested["type"] == "enum":
            return {str(v).casefold() for v in configured.get("allowed") or []} == \
                {str(v).casefold() for v in suggested["allowed"]}
        return configured.get("pattern") == suggested["pattern"]
    except (TypeError, ValueError):
        return False


def split_configured(
    suggestions: list[dict[str, Any]], config: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(new, already covered): a suggestion is covered when the config already
    has a rule of the same type on the same column. Each covered entry says
    whether the configured rule checks the same thing (`same_as_dictionary`):
    when it does not, the config or the dictionary may be out of date."""
    existing = {(t, rt, c): rule for t, rt, c, rule in configured_rules(config)}
    new, covered = [], []
    for s in suggestions:
        rule = existing.get((s["task"], s["rule"]["type"], s["rule"]["column"].casefold()))
        if rule is None:
            new.append(s)
        else:
            covered.append({"column": s["rule"]["column"], "type": s["rule"]["type"],
                            "configured_label": str(rule.get("label", "unnamed")),
                            "same_as_dictionary": _same_check(rule, s["rule"]),
                            "suggested": s["rule"]})
    return new, covered


# ---------------------------------------------------------------------------
# Dry run
# ---------------------------------------------------------------------------

def dry_run(suggestions: list[dict[str, Any]], df: Any, warn_rate: float) -> None:
    """Add what each rule would flag on `df`, using the tasks' evaluators."""
    from agent.tasks import impossible_values, invalid_entries

    evaluators = {"impossible_values": impossible_values._RULE_EVALUATORS,
                  "invalid_entries": invalid_entries._RULE_EVALUATORS}
    for s in suggestions:
        rule = s["rule"]
        try:
            result = evaluators[s["task"]][rule["type"]](df, rule)
        except Exception as exc:  # a suggested rule must not stop the others
            s["dry_run"] = {"status": f"error: {exc}"}
            continue
        if result is None:
            present = rule["column"].casefold() in {str(c).casefold() for c in df.columns}
            s["dry_run"] = {"status": "no values to check" if present else "column not in CSV"}
            continue
        rate = float(result["violation_rate"])
        s["dry_run"] = {
            "status": "checked",
            "values_checked": int(result["denominator"]),
            "would_flag": int(result["violation_count"]),
            "would_flag_rate": round(rate, 4),
            "examples": result["sample_values"],
        }
        if rate >= warn_rate:
            s["dry_run"]["warning"] = (
                f"would flag {rate:.0%} of values: the rule or the dictionary may be wrong, "
                "or the data really is this bad"
            )


# ---------------------------------------------------------------------------
# Command
# ---------------------------------------------------------------------------

_HEADER = """\
# Suggested validation rules, generated by: python -m agent.suggest_rules
#
# Nothing in this file is applied. For each rule you want:
#   1. read its evidence and dry_run (what it would flag on the current sample)
#   2. edit the rule if needed and set  accept: true
# Then print the accepted rules as a config snippet:
#   python -m agent.suggest_rules --accepted {path}
# and paste them under impossible_values.rules / invalid_entries.rules.
"""


def suggestion_config(config: dict[str, Any]) -> dict[str, Any]:
    return dict(config.get("rule_suggestion") or {})


def run_suggestions(
    config: dict[str, Any],
    base_dir: Path,
    *,
    use_llm: bool | None = None,
    do_dry_run: bool | None = None,
    client: Any = None,
    out_dir: Path | None = None,
    config_path: str = "",
) -> tuple[Path, dict[str, Any]]:
    """Write a suggestions file; returns (path, document)."""
    from agent.tasks.data_dictionary import parse_markdown_dictionary

    cfg = suggestion_config(config)
    dd = config.get("data_dictionary") or {}
    dict_path = (base_dir / dd["dictionary_path"]).resolve()
    entries = parse_markdown_dictionary(dict_path)

    suggestions = extract_all(entries)
    suggestions += extract_vocabulary(entries, load_vocabulary(cfg), suggestions)

    use_llm = bool(cfg.get("use_llm", False)) if use_llm is None else use_llm
    llm_info: dict[str, Any] = {"used": False}
    if use_llm:
        if client is None:
            from agent.tasks import llm_dedup
            client = llm_dedup.build_client({"timeout": cfg.get("timeout", 60)})
        if client is None:
            llm_info["reason"] = "needs ANTHROPIC_API_KEY and the anthropic package"
        else:
            llm_suggestions, llm_info = suggest_with_llm(entries, cfg, client)
            suggestions += llm_suggestions
    else:
        llm_info["reason"] = "off (rule_suggestion.use_llm or --llm)"

    suggestions = merge(suggestions)
    for s in suggestions:
        s["definition"] = entries.get(s["rule"]["column"], {}).get("definition", "")
    min_conf = float(cfg.get("min_confidence", DEFAULT_MIN_CONFIDENCE))
    below = [s for s in suggestions if s["confidence"] < min_conf]
    suggestions = [s for s in suggestions if s["confidence"] >= min_conf]
    suggestions, covered = split_configured(suggestions, config)
    finish(suggestions, (str(r.get("label", "unnamed")) for *_, r in configured_rules(config)))

    order = {c.casefold(): i for i, c in enumerate(entries)}
    suggestions.sort(key=lambda s: (list(RULE_TYPES).index(s["task"]),
                                    order.get(s["rule"]["column"].casefold(), len(order))))

    sample_text = "not needed: no new suggestions"
    do_dry_run = bool(cfg.get("dry_run", True)) if do_dry_run is None else do_dry_run
    csv_path = (base_dir / dd["csv_path"]).resolve() if dd.get("csv_path") else None
    if do_dry_run and suggestions:
        if csv_path is not None and csv_path.is_file():
            from agent.sampling import describe_sample, load_sample
            df, info = load_sample(csv_path, config)
            sample_text = describe_sample(info, df)
            dry_run(suggestions, df, float(cfg.get("warn_violation_rate", DEFAULT_WARN_RATE)))
        else:
            sample_text = f"not run: CSV not found ({csv_path})"

    document = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "config": config_path,
        "dictionary": str(dict_path),
        "csv": str(csv_path) if csv_path else None,
        "dry_run_sample": sample_text if do_dry_run else "off",
        "llm": llm_info,
        "summary": {
            "dictionary_rows": len(entries),
            "suggested": len(suggestions),
            "from_dictionary_text": sum("dictionary_text" in s["sources"] for s in suggestions),
            "from_vocabulary": sum("vocabulary" in s["sources"] for s in suggestions),
            "from_llm": sum("llm" in s["sources"] for s in suggestions),
            "from_both": sum(len(s["sources"]) > 1 for s in suggestions),
            "already_configured": len(covered),
            "configured_differs_from_dictionary": sum(not c["same_as_dictionary"] for c in covered),
            "below_min_confidence": len(below),
            "would_flag_warnings": sum("warning" in s.get("dry_run", {}) for s in suggestions),
        },
        "suggestions": [
            {"accept": False, "task": s["task"], "confidence": s["confidence"], "sources": s["sources"],
             "evidence": s["evidence"], "definition": s["definition"], **({"dry_run": s["dry_run"]} if "dry_run" in s else {}),
             "rule": s["rule"]}
            for s in suggestions
        ],
        "already_configured": covered,
        "below_min_confidence": [{"task": s["task"], "confidence": s["confidence"], "rule": s["rule"]}
                                 for s in below],
    }

    out_dir = out_dir or (base_dir / cfg.get("output_dir", DEFAULT_OUTPUT_DIR))
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    path = out_dir / f"{FILE_PREFIX}{stamp}.yaml"
    n = 2
    while path.exists():
        path = out_dir / f"{FILE_PREFIX}{stamp}_{n}.yaml"
        n += 1
    body = yaml.safe_dump(document, sort_keys=False, allow_unicode=True, width=100)
    path.write_text(_HEADER.format(path=path) + body, encoding="utf-8")
    return path, document


def accepted_snippet(path: Path) -> tuple[str, int, list[str]]:
    """(YAML snippet, number of accepted rules, problems) from a reviewed file.

    Accepted rules are validated again, since a reviewer may have edited them;
    an invalid one is reported and left out.
    """
    document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    grouped: dict[str, list[dict[str, Any]]] = {task: [] for task in RULE_TYPES}
    problems: list[str] = []
    labels: set[str] = set()
    for i, s in enumerate(document.get("suggestions") or [], start=1):
        if not isinstance(s, dict) or s.get("accept") is not True:
            continue
        try:
            task, rule = validate_rule(s.get("task"), s.get("rule"))
        except InvalidRule as exc:
            problems.append(f"suggestion {i}: {exc}")
            continue
        label = rule.get("label") or _label(rule)
        if label in labels:
            problems.append(f"suggestion {i}: label {label!r} is used twice")
            continue
        labels.add(label)
        rule = {"label": label, **{k: v for k, v in rule.items() if k != "label"}}
        grouped[task].append(rule)
    count = sum(len(v) for v in grouped.values())
    parts = []
    for task, rules in grouped.items():
        if rules:
            parts.append(yaml.safe_dump({task: {"rules": rules}}, sort_keys=False,
                                        allow_unicode=True, width=100))
    return "".join(parts), count, problems


def _print_summary(path: Path, document: dict[str, Any]) -> None:
    s = document["summary"]
    print(f"Read {s['dictionary_rows']} dictionary rows; {s['suggested']} rules suggested "
          f"({s['from_dictionary_text']} from the definition text, {s['from_vocabulary']} from the vocabulary, "
          f"{s['from_llm']} from the LLM, {s['from_both']} from more than one).")
    llm = document["llm"]
    if llm.get("used"):
        print(f"LLM: {', '.join(llm['models_answered']) or 'no answer'}, {llm['requests']} request(s), "
              f"{len(llm['failed_requests'])} failed, {len(llm['rejected'])} proposal(s) rejected.")
    else:
        print(f"LLM: not used ({llm.get('reason', 'off')}).")
    print(f"{s['already_configured']} already checked by the config "
          f"({s['configured_differs_from_dictionary']} checking something different from the dictionary); "
          f"{s['below_min_confidence']} below min_confidence. Both are listed in the file.")
    print(f"Dry run: {document['dry_run_sample']}")
    for item in document["suggestions"]:
        rule, dr = item["rule"], item.get("dry_run", {})
        flag = ""
        if dr.get("status") == "checked":
            flag = f"would flag {dr['would_flag']}/{dr['values_checked']}"
            if "warning" in dr:
                flag += "  ⚠"
        elif dr:
            flag = dr["status"]
        print(f"  {item['confidence']:.2f}  {rule['label']:<34} {_description(rule)[:60]:<60}  {flag}")
    print(f"Wrote {path}")
    print("Set accept: true on the rules you want, then run with --accepted <file>.")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Suggest validation rules from the data dictionary.")
    p.add_argument("--config", type=Path, default=Path("config/agent_config.yaml"))
    llm = p.add_mutually_exclusive_group()
    llm.add_argument("--llm", dest="use_llm", action="store_true", default=None,
                     help="also ask Claude (paid API; needs ANTHROPIC_API_KEY)")
    llm.add_argument("--no-llm", dest="use_llm", action="store_false")
    p.add_argument("--no-dry-run", dest="dry_run", action="store_false", default=None)
    p.add_argument("--out-dir", type=Path)
    p.add_argument("--accepted", type=Path, metavar="FILE",
                   help="print the accepted rules of a reviewed suggestions file as a config snippet")
    args = p.parse_args(argv)

    if args.accepted:
        if not args.accepted.is_file():
            print(f"ERROR: {args.accepted} not found", file=sys.stderr)
            return 2
        snippet, count, problems = accepted_snippet(args.accepted)
        for problem in problems:
            print(f"WARNING: {problem}", file=sys.stderr)
        if not count:
            print("No suggestions have accept: true.", file=sys.stderr)
            return 1 if problems else 0
        print(f"# {count} accepted rule(s) from {args.accepted.name}: paste under the matching sections.")
        print(snippet, end="")
        return 1 if problems else 0

    if not args.config.is_file():
        print(f"ERROR: config not found: {args.config}", file=sys.stderr)
        return 2
    config = yaml.safe_load(args.config.read_text(encoding="utf-8")) or {}
    dd = config.get("data_dictionary") or {}
    base_dir = Path.cwd()
    if not dd.get("dictionary_path") or not (base_dir / dd["dictionary_path"]).is_file():
        print(f"ERROR: data dictionary not found: {dd.get('dictionary_path')}", file=sys.stderr)
        return 2
    try:
        path, document = run_suggestions(config, base_dir, use_llm=args.use_llm, do_dry_run=args.dry_run,
                                         out_dir=args.out_dir, config_path=str(args.config))
    except VocabularyError as exc:
        print(f"ERROR: vocabulary: {exc}", file=sys.stderr)
        return 2
    _print_summary(path, document)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
