"""Free, deterministic judgement of whether two category labels mean the same
thing (backlog F2). No model, no network.

`judge(a, b)` returns a Verdict:
  "same"       with the reason: spacing or punctuation, a listed synonym,
               a leading article, a British/American spelling, singular and
               plural, an abbreviation (St. = Saint), initials (UK = United
               Kingdom), a single-letter code (F = Female), one label
               extending the other (New York / New York City), or a typo
  "different"  with the reason: different numbers (AGT-031 / AGT-021,
               Q1 / Q2), opposite words (North / South, Inbound /
               Outbound), a negating or narrowing prefix (Unpaid / Paid,
               Female / Male), a qualifier (Senior Manager / Manager), or
               different words that only look alike (Austria / Australia)
  None         no rule applies: string similarity decides, as before

categorical_cleaning uses it to dismiss look-alike pairs that string similarity
flagged, and to find same-meaning pairs it missed. Every result is a finding
for a person to review; nothing is merged automatically.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from typing import Iterable

SAME = "same"
DIFFERENT = "different"


@dataclass(frozen=True)
class Verdict:
    verdict: str | None
    reason: str = ""


NO_OPINION = Verdict(None)
# Words this similar (difflib ratio) that are not a typo of each other are
# judged different (Austria / Australia); less similar words get no opinion.
LOOK_ALIKE_RATIO = 0.6

_ARTICLES = frozenset({"the"})
_INITIAL_STOPWORDS = frozenset({"of", "the", "and", "for", "de", "du", "da", "del", "la", "le"})

# Short forms that are abbreviations even without a full stop.
_KNOWN_ABBREVIATIONS = frozenset({
    "sr", "jr", "st", "mt", "ft", "dr", "mr", "mrs", "ms", "prof", "ave", "av", "blvd", "rd", "ln",
    "hwy", "pkwy", "sq", "dept", "div", "intl", "natl", "govt", "univ", "inst", "assn", "assoc",
    "co", "corp", "inc", "ltd", "llc", "mgr", "mgmt", "acct", "admin", "cust", "svc", "svcs",
    "tech", "eng", "engr", "info", "dev", "ops", "dist", "ctr", "hosp", "med", "edu",
})

# Word pairs with opposite meanings. Two labels that differ only in one of
# these words are different things, however similar the strings look.
_OPPOSITES: tuple[frozenset[str], ...] = tuple(frozenset(p) for p in (
    ("north", "south"), ("east", "west"), ("northeast", "southwest"), ("northwest", "southeast"),
    ("pre", "post"), ("before", "after"), ("in", "out"), ("inbound", "outbound"),
    ("incoming", "outgoing"), ("import", "export"), ("imports", "exports"), ("input", "output"),
    ("senior", "junior"), ("sr", "jr"), ("upper", "lower"), ("min", "max"), ("minimum", "maximum"),
    ("high", "low"), ("debit", "credit"), ("buy", "sell"), ("income", "expense"), ("open", "closed"),
    ("on", "off"), ("yes", "no"), ("true", "false"), ("pass", "fail"), ("win", "loss"),
    ("male", "female"), ("men", "women"), ("mens", "womens"), ("boys", "girls"), ("left", "right"),
    ("internal", "external"), ("domestic", "international"), ("public", "private"),
    ("primary", "secondary"), ("major", "minor"), ("start", "end"), ("first", "last"),
    ("active", "inactive"), ("paid", "unpaid"),
))

# A label that is another label plus one of these prefixes means something else
# (Unpaid / Paid, Undergraduate / Graduate, Female / Male, Biweekly / Weekly).
_CHANGING_PREFIXES = ("un", "non", "in", "dis", "mis", "anti", "under", "over", "sub", "super",
                      "bi", "semi", "multi", "fe", "wo", "re", "de", "co", "ex", "post", "pre")

# Words that narrow or rank a label: "Senior Manager" is not "Manager".
_QUALIFIERS = frozenset({
    "senior", "sr", "junior", "jr", "assistant", "asst", "associate", "deputy", "vice", "chief",
    "head", "lead", "principal", "intern", "trainee", "acting", "former", "ex", "interim", "sub",
    "mini", "micro", "max", "plus", "pro", "premium", "lite", "basic", "extra", "x", "xx",
})

# British -> American spellings, applied to whole words.
_SPELLING_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^grey$"), "gray"),
    (re.compile(r"(\w{2,})our$"), r"\1or"),           # colour, behaviour, labour
    (re.compile(r"(\w{3,})isation$"), r"\1ization"),   # organisation
    (re.compile(r"(\w{3,})ise$"), r"\1ize"),           # organise
    (re.compile(r"(\w{3,})ised$"), r"\1ized"),
    (re.compile(r"(\w{3,})ising$"), r"\1izing"),
    (re.compile(r"(\w{2,})tre$"), r"\1ter"),           # centre, metre
    (re.compile(r"(\w{3,})ogue$"), r"\1og"),           # catalogue
    (re.compile(r"(\w{3,})elled$"), r"\1eled"),        # cancelled, travelled
    (re.compile(r"(\w{3,})elling$"), r"\1eling"),
    (re.compile(r"^licence$"), "license"),
    (re.compile(r"^defence$"), "defense"),
    (re.compile(r"^offence$"), "offense"),
)

_PUNCT = re.compile(r"[^\w\s]|_")


@dataclass(frozen=True)
class _Label:
    raw: str
    tokens: tuple[str, ...]          # casefolded words, punctuation removed
    abbreviated: tuple[bool, ...]    # the word ended with "." in the original

    @property
    def compact(self) -> str:
        return "".join(self.tokens)


def _parse(value: str) -> _Label:
    text = value.strip().replace("&", " and ")
    text = re.sub(r"['’`]", "", text)               # Women's -> Womens
    tokens: list[str] = []
    abbreviated: list[bool] = []
    for raw_word in re.split(r"[\s\-/,;:()+]+", text):
        if not raw_word:
            continue
        dotted = raw_word.endswith(".") and len(raw_word) > 1
        word = _PUNCT.sub("", raw_word).casefold()
        if word:
            tokens.append(word)
            abbreviated.append(dotted)
    return _Label(value, tuple(tokens), tuple(abbreviated))


def _spelling(word: str) -> str:
    for pattern, replacement in _SPELLING_RULES:
        new = pattern.sub(replacement, word)
        if new != word:
            return new
    return word


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("ses", "xes", "ches", "shes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _is_subsequence(short: str, long: str) -> bool:
    it = iter(long)
    return all(ch in it for ch in short)


def _abbreviates(short: str, short_dotted: bool, long: str) -> bool:
    """`short` is an abbreviation of `long`: Sr./senior, Ave/avenue, Ltd/limited."""
    if len(short) < 2 or len(short) >= len(long) or short[0] != long[0]:
        return False
    if not (short_dotted or short in _KNOWN_ABBREVIATIONS):
        return False
    return _is_subsequence(short, long)


def _initials(tokens: Iterable[str], skip_stopwords: bool) -> str:
    return "".join(t[0] for t in tokens if not (skip_stopwords and t in _INITIAL_STOPWORDS))


def _edit_distance(a: str, b: str) -> int:
    """Optimal string alignment distance (insert, delete, substitute, swap)."""
    prev2: list[int] = []
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        prev2, prev = prev, cur
    return prev[-1]


def _changed_by_prefix(x: str, y: str) -> bool:
    """One word is the other with a meaning-changing prefix (unpaid / paid),
    or both share a stem behind different such prefixes (inbound / outbound)."""
    for longer, shorter in ((x, y), (y, x)):
        for prefix in _CHANGING_PREFIXES:
            if longer == prefix + shorter and len(shorter) >= 3:
                return True
    for p in _CHANGING_PREFIXES + ("out", "im", "ex", "in"):
        for q in _CHANGING_PREFIXES + ("out", "im", "ex", "in"):
            if p != q and x.startswith(p) and y.startswith(q) and x[len(p):] == y[len(q):] \
                    and len(x) - len(p) >= 3:
                return True
    return False


def _synonym_groups(synonyms: Iterable[Iterable[str]] | None) -> dict[str, int]:
    index: dict[str, int] = {}
    for i, group in enumerate(synonyms or []):
        for value in group:
            index[_parse(str(value)).compact] = i
    return index


def judge(a: str, b: str, synonyms: Iterable[Iterable[str]] | None = None,
          *, _index: dict[str, int] | None = None) -> Verdict:
    """Whether labels `a` and `b` mean the same thing; see the module docstring."""
    la, lb = _parse(a), _parse(b)
    if not la.tokens or not lb.tokens:
        return NO_OPINION
    if la.compact == lb.compact:
        return Verdict(SAME, "differs only in case, spacing or punctuation")

    index = _index if _index is not None else _synonym_groups(synonyms)
    if la.compact in index and index.get(lb.compact) == index[la.compact]:
        return Verdict(SAME, "listed as synonyms")

    ta, tb = la.tokens, lb.tokens
    da, db = la.abbreviated, lb.abbreviated
    if ta[0] in _ARTICLES and len(ta) > 1:
        ta, da = ta[1:], da[1:]
    if tb[0] in _ARTICLES and len(tb) > 1:
        tb, db = tb[1:], db[1:]
    if ta == tb:
        return Verdict(SAME, "differs only by a leading article")

    sa, sb = tuple(map(_spelling, ta)), tuple(map(_spelling, tb))
    if sa == sb:
        return Verdict(SAME, "British and American spelling")
    if tuple(map(_singular, sa)) == tuple(map(_singular, sb)):
        return Verdict(SAME, "singular and plural")

    # --- Different, however alike they look --------------------------------
    if len(sa) == len(sb):
        diffs = [(x, y) for x, y in zip(sa, sb) if x != y]
        if len(diffs) == 1:
            x, y = diffs[0]
            if re.search(r"\d", x + y) and re.sub(r"\d+", "#", x) == re.sub(r"\d+", "#", y):
                return Verdict(DIFFERENT, f"different numbers: {x} / {y}")
            if frozenset((x, y)) in _OPPOSITES:
                return Verdict(DIFFERENT, f"opposite words: {x} / {y}")
            if _changed_by_prefix(x, y):
                return Verdict(DIFFERENT, f"a prefix changes the meaning: {x} / {y}")
    for short, long in ((sa, sb), (sb, sa)):
        if len(long) == len(short) + 1:
            for i in range(len(long)):
                if long[:i] + long[i + 1:] == short and long[i] in _QUALIFIERS:
                    return Verdict(DIFFERENT, f"a qualifier makes it narrower: {long[i]}")

    # --- Same, written differently -----------------------------------------
    if len(ta) == len(tb):
        used = False
        for x, dx, y, dy in zip(ta, da, tb, db):
            if x == y or _spelling(x) == _spelling(y):
                continue
            if _abbreviates(x, dx, y) or _abbreviates(y, dy, x):
                used = True
                continue
            break
        else:
            if used:
                return Verdict(SAME, "abbreviation")

    raw_a, raw_b = a.strip(), b.strip()
    for code, raw_code, full in ((la, raw_a, lb), (lb, raw_b, la)):
        if len(code.tokens) == 1 and 2 <= len(code.tokens[0]) <= 6 and raw_code.isupper() \
                and len(full.tokens) >= 2:
            if code.tokens[0] in (_initials(full.tokens, False), _initials(full.tokens, True)):
                return Verdict(SAME, "initials")
        if len(raw_code) == 1 and raw_code.isalpha() and raw_code.isupper() \
                and len(full.tokens) == 1 and full.tokens[0][0] == raw_code.casefold():
            return Verdict(SAME, "single-letter code")

    for short, long in ((sa, sb), (sb, sa)):
        if len(short) >= 2 and len(long) - len(short) in (1, 2) and long[:len(short)] == short:
            return Verdict(SAME, "one label extends the other")

    # --- Look-alike single words -------------------------------------------
    if len(sa) == len(sb):
        diffs = [(x, y) for x, y in zip(sa, sb) if x != y]
        if len(diffs) == 1:
            x, y = diffs[0]
            distance = _edit_distance(x, y)
            last_letter_only = len(x) == len(y) and x[:-1] == y[:-1]
            looks_alike = difflib.SequenceMatcher(None, x, y).ratio() >= LOOK_ALIKE_RATIO
            # A word and its longer form (electric / electrical, south /
            # southbound) may well be the same: leave it to string similarity.
            extends = x.startswith(y) or y.startswith(x)
            if looks_alike and not extends and (distance >= 2 or last_letter_only):
                return Verdict(DIFFERENT, f"different words that look alike: {x} / {y}")
            if distance == 1 and min(len(x), len(y)) >= 5:
                return Verdict(SAME, "likely typo (one letter)")
    return NO_OPINION


class Judge:
    """`judge` with the synonym list prepared once, for many pairs."""

    def __init__(self, synonyms: Iterable[Iterable[str]] | None = None) -> None:
        self._index = _synonym_groups(synonyms)

    def __call__(self, a: str, b: str) -> Verdict:
        return judge(a, b, _index=self._index)
