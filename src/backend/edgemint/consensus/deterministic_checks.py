"""Deterministic conflict checks that run alongside lexical similarity.

A conflict rejects agreement regardless of how similar two responses look. The
checks prefer a false disagreement to a false consensus, with one deliberate
exception: a response that only *adds* a detail the other does not mention
(an extra number, date, identifier, field or negated aside) is not a conflict.
Two values conflict only when both responses state a value of the same kind and
neither set contains the other.

These are string and structure rules. They cannot read meaning: a paraphrase,
an antonym missing from the lexicon, a swapped pair of numbers ("3 apples and
5 oranges" versus "5 apples and 3 oranges") or an implied negation can pass.
Persian and Arabic-Indic digits and letters are folded before comparison.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

from edgemint.consensus.similarity import canonical_number, fold_characters, normalize, tokenize

MAXIMUM_NEGATION_SCOPE = 3


@dataclass(frozen=True, slots=True)
class _Lexicon:
    number_words: dict[str, str]
    units: dict[str, str]
    unit_factors: dict[str, tuple[str, Decimal]]
    true_words: frozenset[str]
    false_words: frozenset[str]
    negation_forward: frozenset[str]
    negation_backward: frozenset[str]
    contraction_suffixes: tuple[str, ...]
    clause_breakers: frozenset[str]
    scope_breakers: frozenset[str]
    stopwords: frozenset[str]
    antonyms: tuple[tuple[frozenset[str], frozenset[str]], ...]


def _lexicon_path() -> Path:
    # Persian words live in src/shared (LANGUAGE-POLICY.md allows RTL text there, not in backend source).
    return Path(__file__).resolve().parents[3] / "shared" / "consensus" / "lexicon-v1.json"


def _key(word: str) -> str:
    return fold_characters(word).casefold()


def stem(token: str) -> str:
    """A deliberately crude suffix stripper for English tokens; other scripts are returned unchanged."""
    if not (token.isascii() and token.isalpha()) or len(token) <= 3:
        return token
    for suffix in ("ing", "ed", "es", "s"):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            token = token[: -len(suffix)]
            break
    if token.endswith("e") and len(token) > 3:
        token = token[:-1]
    return token


@lru_cache
def _lexicon() -> _Lexicon:
    document = json.loads(_lexicon_path().read_text(encoding="utf-8"))
    negation = document["negation"]
    return _Lexicon(
        number_words={_key(word): value for word, value in document["numberWords"].items()},
        units={_key(word): value for word, value in document["units"].items()},
        unit_factors={
            unit: (dimension, Decimal(factor)) for unit, (dimension, factor) in document["unitFactors"].items()
        },
        true_words=frozenset(_key(word) for word in document["trueWords"]),
        false_words=frozenset(_key(word) for word in document["falseWords"]),
        negation_forward=frozenset(_key(word) for word in negation["forward"]),
        negation_backward=frozenset(_key(word) for word in negation["backward"]),
        contraction_suffixes=tuple(_key(word) for word in negation["contractionSuffixes"]),
        clause_breakers=frozenset(_key(word) for word in document["clauseBreakers"]),
        scope_breakers=frozenset(_key(word) for word in document["scopeBreakers"]),
        stopwords=frozenset(_key(word) for word in document["stopwords"]),
        antonyms=tuple(
            (
                frozenset(stem(_key(word)) for word in left),
                frozenset(stem(_key(word)) for word in right),
            )
            for left, right in document["antonyms"]
        ),
    )


def normalize_text(text: str) -> str:
    """Character folding only: digits, Persian/Arabic letters and separators. Case and words are kept."""
    return fold_characters(text)


_DATE_ISO = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
_DATE_SLASH = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
_DATE_SLASH_YEAR_FIRST = re.compile(r"(\d{4})/(\d{1,2})/(\d{1,2})")
_HOUR_ONLY = re.compile(r"\d{1,2}")
_TIME = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2}))?")
_NUMERIC_TOKEN = re.compile(r"-?\d+(?:[.,:/\-]\d+)*")
_LETTERS_THEN_DIGITS = re.compile(r"[^\W\d_]{2,}\d{3,}")
_CLAUSE_SPLIT = re.compile(r"[,;:!?\n]+|(?<!\d)\.|\.(?!\d)")
_CURRENCY_SYMBOLS = frozenset({"$", "\u20ac", "\u00a3", "\u00a5"})
_CURRENCY_BY_SYMBOL = {"$": "usd", "\u20ac": "eur", "\u00a3": "gbp"}


def _plain(value: Decimal) -> str:
    text = format(value.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in {"", "-0", "0"} else text


@dataclass(frozen=True, slots=True)
class Facts:
    numbers: frozenset[str]
    quantities: frozenset[tuple[str, str]]
    quantity_raw: frozenset[tuple[str, str]]
    dates: frozenset[str]
    times: frozenset[str]
    identifiers: frozenset[str]
    boolean: bool | None
    negated: frozenset[str]
    affirmed: frozenset[str]


@dataclass(frozen=True, slots=True)
class CheckResult:
    conflicts: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return not self.conflicts


@dataclass(frozen=True, slots=True)
class ComparisonRules:
    """Per task type rules frozen in the session snapshot."""

    required_fields: tuple[str, ...] = ()


def _is_identifier(token: str) -> bool:
    """Letters mixed with digits, joined by hyphens (ORD-2041) or a letter prefix with three digits or more."""
    has_digit = any(char.isdigit() for char in token)
    has_letter = any(char.isalpha() for char in token)
    if not (has_digit and has_letter):
        return False
    return "-" in token or _LETTERS_THEN_DIGITS.fullmatch(token) is not None


def _date_of(token: str) -> str | None:
    for pattern, order in ((_DATE_ISO, (0, 1, 2)), (_DATE_SLASH_YEAR_FIRST, (0, 1, 2)), (_DATE_SLASH, (2, 1, 0))):
        match = pattern.fullmatch(token)
        if match:
            year, month, day = (int(match.group(index + 1)) for index in order)
            return f"{year:04d}-{month:02d}-{day:02d}"
    return None


def _time_of(token: str, following: str) -> str | None:
    suffix = following.casefold()
    match = _TIME.fullmatch(token)
    if not match:
        # "5 pm": a bare hour is a time only when am/pm says so.
        if suffix in {"am", "pm"} and _HOUR_ONLY.fullmatch(token) and 1 <= int(token) <= 12:
            match = _TIME.fullmatch(f"{int(token)}:00")
        if not match:
            return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if suffix == "pm" and hour < 12:
        hour += 12
    elif suffix == "am" and hour == 12:
        hour = 0
    second = f":{match.group(3)}" if match.group(3) else ""
    return f"{hour:02d}:{minute:02d}{second}"


def _quantity(number: str, unit: str, lexicon: _Lexicon) -> tuple[str, str, str] | None:
    factor = lexicon.unit_factors.get(unit)
    if factor is None:
        return None
    dimension, scale = factor
    return dimension, _plain(Decimal(number) * scale), unit


def _split_clauses(folded: str) -> list[list[str]]:
    lexicon = _lexicon()
    clauses: list[list[str]] = []
    for piece in _CLAUSE_SPLIT.split(folded):
        current: list[str] = []
        for token in tokenize(piece):
            if token.casefold() in lexicon.clause_breakers:
                if current:
                    clauses.append(current)
                current = []
            else:
                current.append(token)
        if current:
            clauses.append(current)
    return clauses


def _is_negation(token: str, lexicon: _Lexicon) -> str | None:
    if token in lexicon.negation_forward:
        return "forward"
    if token in lexicon.negation_backward:
        return "backward"
    if any(token.endswith(suffix) and len(token) > len(suffix) for suffix in lexicon.contraction_suffixes):
        return "forward"
    return None


def _is_content(token: str, lexicon: _Lexicon) -> bool:
    return (
        token not in lexicon.stopwords
        and _is_negation(token, lexicon) is None
        and any(char.isalnum() for char in token)
    )


def _negation_terms(folded: str) -> tuple[frozenset[str], frozenset[str]]:
    """Stems inside a negation scope and stems affirmed outside one.

    A negation marker scopes up to three following content words (English and
    most Persian markers) or preceding ones (Persian ``nist`` style markers) in
    the same clause. Once a word is scoped, a preposition or conjunction ends the
    scope ("not open on Sunday" negates "open", not "Sunday"). Negation words are
    never dropped as stop words.
    """
    lexicon = _lexicon()
    negated: set[str] = set()
    affirmed: set[str] = set()
    for clause in _split_clauses(folded):
        tokens = [token.casefold() for token in clause]
        in_scope = [False] * len(tokens)
        for index, token in enumerate(tokens):
            direction = _is_negation(token, lexicon)
            if direction is None:
                continue
            step = 1 if direction == "forward" else -1
            position = index + step
            taken = 0
            while 0 <= position < len(tokens) and taken < MAXIMUM_NEGATION_SCOPE:
                if tokens[position] in lexicon.scope_breakers:
                    if taken:
                        break
                elif _is_content(tokens[position], lexicon):
                    in_scope[position] = True
                    negated.add(stem(tokens[position]))
                    taken += 1
                position += step
        for index, token in enumerate(tokens):
            if not in_scope[index] and _is_content(token, lexicon):
                affirmed.add(stem(token))
    return frozenset(negated), frozenset(affirmed)


def extract_facts(text: str) -> Facts:
    lexicon = _lexicon()
    folded = fold_characters(text)
    tokens = tokenize(folded)
    lowered = [token.casefold() for token in tokens]
    numbers: set[str] = set()
    quantities: set[tuple[str, str]] = set()
    quantity_raw: set[tuple[str, str]] = set()
    dates: set[str] = set()
    times: set[str] = set()
    identifiers: set[str] = set()

    def bind(index: int, number: str) -> None:
        unit = None
        if index > 0 and tokens[index - 1] in _CURRENCY_SYMBOLS:
            unit = _CURRENCY_BY_SYMBOL.get(tokens[index - 1])
        elif index + 1 < len(tokens):
            following = lowered[index + 1]
            if following == "\u00b0" and index + 2 < len(tokens) and lowered[index + 2] in {"c", "f"}:
                unit = lexicon.units.get("celsius" if lowered[index + 2] == "c" else "fahrenheit")
            elif following in lexicon.units:
                unit = lexicon.units[following]
            elif following in _CURRENCY_SYMBOLS:
                unit = _CURRENCY_BY_SYMBOL.get(following)
        bound = _quantity(number, unit, lexicon) if unit else None
        if bound is None:
            numbers.add(number)
            return
        dimension, base, canonical_unit = bound
        quantities.add((dimension, base))
        quantity_raw.add((number, canonical_unit))

    for index, token in enumerate(tokens):
        word = lowered[index]
        if (date := _date_of(token)) is not None:
            dates.add(date)
        elif (moment := _time_of(token, tokens[index + 1] if index + 1 < len(tokens) else "")) is not None:
            times.add(moment)
        elif _is_identifier(token):
            identifiers.add(token.upper())
        elif _NUMERIC_TOKEN.fullmatch(token):
            number = canonical_number(token)
            if number is None:
                identifiers.add(f"NUM:{token}")
            else:
                bind(index, number)
        elif word in lexicon.number_words:
            bind(index, lexicon.number_words[word])

    boolean: bool | None = None
    if lowered:
        if lowered[0] in lexicon.true_words:
            boolean = True
        elif lowered[0] in lexicon.false_words:
            boolean = False
    negated, affirmed = _negation_terms(folded)
    return Facts(
        frozenset(numbers),
        frozenset(quantities),
        frozenset(quantity_raw),
        frozenset(dates),
        frozenset(times),
        frozenset(identifiers),
        boolean,
        negated,
        affirmed,
    )


def _disjoint_conflict(left: frozenset[Any], right: frozenset[Any]) -> bool:
    """Both state a value of this kind and neither set contains the other."""
    return bool(left) and bool(right) and not (left <= right or right <= left)


def _antonym_conflict(left: frozenset[str], right: frozenset[str]) -> bool:
    for first, second in _lexicon().antonyms:
        if (left & first and right & second and not left & second and not right & first) or (
            left & second and right & first and not left & first and not right & second
        ):
            return True
    return False


def compare_free_text(left: str, right: str) -> CheckResult:
    a = extract_facts(left)
    b = extract_facts(right)
    conflicts: list[str] = []
    if _disjoint_conflict(a.numbers, b.numbers):
        conflicts.append("NUMERIC_VALUE_MISMATCH")
    by_dimension_a: dict[str, set[str]] = {}
    by_dimension_b: dict[str, set[str]] = {}
    for dimension, value in a.quantities:
        by_dimension_a.setdefault(dimension, set()).add(value)
    for dimension, value in b.quantities:
        by_dimension_b.setdefault(dimension, set()).add(value)
    raw_a: dict[str, set[str]] = {}
    raw_b: dict[str, set[str]] = {}
    for number, unit in a.quantity_raw:
        raw_a.setdefault(number, set()).add(unit)
    for number, unit in b.quantity_raw:
        raw_b.setdefault(number, set()).add(unit)
    if any(_disjoint_conflict(frozenset(raw_a[n]), frozenset(raw_b[n])) for n in raw_a.keys() & raw_b.keys()):
        conflicts.append("UNIT_MISMATCH")
    elif any(
        _disjoint_conflict(frozenset(by_dimension_a[d]), frozenset(by_dimension_b[d]))
        for d in by_dimension_a.keys() & by_dimension_b.keys()
    ):
        conflicts.append("QUANTITY_MISMATCH")
    if _disjoint_conflict(a.dates, b.dates):
        conflicts.append("DATE_MISMATCH")
    if _disjoint_conflict(a.times, b.times):
        conflicts.append("TIME_MISMATCH")
    if _disjoint_conflict(a.identifiers, b.identifiers):
        conflicts.append("IDENTIFIER_MISMATCH")
    if a.boolean is not None and b.boolean is not None and a.boolean != b.boolean:
        conflicts.append("BOOLEAN_MISMATCH")
    if a.negated & b.affirmed or b.negated & a.affirmed:
        conflicts.append("NEGATION_MISMATCH")
    if _antonym_conflict(a.affirmed, b.affirmed):
        conflicts.append("ANTONYM_CONFLICT")
    return CheckResult(tuple(conflicts))


# Classification


def normalize_label(label: str) -> str:
    return normalize(label).text or " ".join(fold_characters(label).casefold().split())


def compare_labels(left: str, right: str) -> CheckResult:
    if normalize_label(left) != normalize_label(right):
        return CheckResult(("CLASSIFICATION_LABEL_MISMATCH",))
    return CheckResult(())


# Structured JSON

_MISSING = object()
_QUANTITY_STRING = re.compile(r"[^\s]+(?:\s+[^\s]+)?")


def _canonical_leaf(value: Any) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _plain(Decimal(repr(value)))
    if isinstance(value, str):
        return _canonical_string(value)
    return json.dumps(value, sort_keys=True)


def _canonical_string(value: str) -> Any:
    folded = fold_characters(value).strip()
    lowered = folded.casefold()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if (date := _date_of(folded)) is not None:
        return date
    number = canonical_number(folded) if _NUMERIC_TOKEN.fullmatch(folded) else None
    if number is not None:
        return number
    if _QUANTITY_STRING.fullmatch(folded):
        facts = extract_facts(folded)
        if len(facts.quantities) == 1 and not facts.numbers:
            dimension, base = next(iter(facts.quantities))
            return f"quantity:{dimension}:{base}"
    return normalize(folded).text or " ".join(lowered.split())


def _resolve(value: Any, path: str) -> Any:
    current = value
    for segment in path.split("."):
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        elif isinstance(current, list) and segment.isdigit() and int(segment) < len(current):
            current = current[int(segment)]
        else:
            return _MISSING
    return current


def _compare_nodes(left: Any, right: Any, path: str, conflicts: list[str], shared: list[int]) -> None:
    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(left.keys() & right.keys()):
            _compare_nodes(left[key], right[key], f"{path}.{key}", conflicts, shared)
    elif isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            conflicts.append(f"STRUCTURED_ARRAY_LENGTH_MISMATCH:{path}")
            return
        for index, (a, b) in enumerate(zip(left, right, strict=True)):
            _compare_nodes(a, b, f"{path}[{index}]", conflicts, shared)
    elif isinstance(left, (dict, list)) or isinstance(right, (dict, list)):
        conflicts.append(f"STRUCTURED_TYPE_MISMATCH:{path}")
    else:
        shared[0] += 1
        if _canonical_leaf(left) != _canonical_leaf(right):
            conflicts.append(f"STRUCTURED_VALUE_MISMATCH:{path}")


def compare_structured(left: Any, right: Any, *, required_fields: Sequence[str] = ()) -> CheckResult:
    """Shared scalar values must match; extra keys on either side are allowed.

    A required field must be present in both responses and equal. Two objects
    with no field in common are not comparable and therefore never agree.
    """
    conflicts: list[str] = []
    shared = [0]
    _compare_nodes(left, right, "$", conflicts, shared)
    if shared[0] == 0 and not conflicts:
        conflicts.append("STRUCTURED_NO_SHARED_FIELDS")
    for path in required_fields:
        a, b = _resolve(left, path), _resolve(right, path)
        if a is _MISSING or b is _MISSING:
            conflicts.append(f"REQUIRED_FIELD_MISSING:{path}")
        else:
            _compare_nodes(a, b, f"$.{path}", conflicts, shared)
    return CheckResult(tuple(dict.fromkeys(conflicts)))


def structured_similarity_milli(left: Any, right: Any) -> int:
    """Informational agreement of scalar leaves: matching leaves over all leaves of either side."""
    a = _leaf_items(left)
    b = _leaf_items(right)
    union = len(a | b)
    return len(a & b) * 1000 // union if union else 0


def _leaf_items(value: Any, path: str = "$") -> frozenset[tuple[str, Any]]:
    if isinstance(value, dict):
        items: set[tuple[str, Any]] = set()
        for key, child in value.items():
            items |= _leaf_items(child, f"{path}.{key}")
        return frozenset(items)
    if isinstance(value, list):
        items = {(f"{path}.length", len(value))}
        for index, child in enumerate(value):
            items |= _leaf_items(child, f"{path}[{index}]")
        return frozenset(items)
    return frozenset({(path, _canonical_leaf(value))})
