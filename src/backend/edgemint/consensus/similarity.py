"""Deterministic lexical comparison: normalization, Jaccard and Levenshtein.

``FinalSimilarity = (jaccardWeight * Jaccard) + (levenshteinWeight * Levenshtein)``
with integer milli values (1000 = identical). Default weights are 600/400 and the
default threshold is 850. All three are configurable and frozen per session.

This is a *lexical* measure. It does not know meaning: a paraphrase with different
words scores low, and two sentences that differ only by a negation or a number
score high. Callers must combine it with the deterministic checks in
``deterministic_checks`` and must never read a high score as proof of equivalence
or correctness.

Nothing here uses a network, a model or a third-party package.
"""

from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

ALGORITHM_ID = "lexical-jaccard-levenshtein-v1"
NORMALIZATION_VERSION = "lexical-norm-1"
MILLI = 1000
_TIME_CHECK_INTERVAL = 256


class ComparisonError(Exception):
    """A comparison could not be completed. It is never evidence of agreement."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ComparisonTooLong(ComparisonError):
    """The text exceeds the configured comparison size. It is never truncated."""

    def __init__(self) -> None:
        super().__init__("COMPARISON_INPUT_TOO_LONG")


class ComparisonEmpty(ComparisonError):
    """Nothing comparable remains after normalization."""

    def __init__(self) -> None:
        super().__init__("COMPARISON_INPUT_EMPTY")


class ComparisonUnavailable(ComparisonError):
    """The comparison ran out of its time budget or failed internally. A retry may succeed."""


# Character folding

_LETTER_MAP = str.maketrans(
    {
        "\u064a": "\u06cc",  # Arabic yeh -> Persian yeh
        "\u0649": "\u06cc",  # alef maksura -> Persian yeh
        "\u0643": "\u06a9",  # Arabic kaf -> Persian keheh
        "\u0629": "\u0647",  # teh marbuta -> heh
        "\u0623": "\u0627",  # alef with hamza above -> alef
        "\u0625": "\u0627",  # alef with hamza below -> alef
        "\u0671": "\u0627",  # alef wasla -> alef
        "\u066b": ".",  # Arabic decimal separator
        "\u066c": ",",  # Arabic thousands separator
        "\u060c": ",",  # Arabic comma
        "\u061b": ";",  # Arabic semicolon
        "\u061f": "?",  # Arabic question mark
        "\u066a": "%",  # Arabic percent sign
        "\u200c": " ",  # zero-width non-joiner separates Persian word parts
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",  # en dash: ranges such as 10-20
        "\u2212": "-",  # minus sign
        "\ufe58": "-",
        "\ufe63": "-",
        "\uff0d": "-",
        "\u2014": " - ",  # em dash separates words
        "\u2015": " - ",
        "\u2018": "'",
        "\u2019": "'",
        "\u201a": "'",
        "\u201b": "'",
        "\u2032": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u201e": '"',
        "\u201f": '"',
        "\u00ab": '"',
        "\u00bb": '"',
    }
)
_STRIPPED = frozenset(
    {"\u0640", "\u0670", "\u200d", "\u200e", "\u200f", "\ufeff", "\u00ad"}
    | {chr(code) for code in range(0x064B, 0x0660)}
    | {chr(code) for code in range(0x202A, 0x202F)}
    | {chr(code) for code in range(0x2066, 0x206A)}
)


def fold_characters(text: str) -> str:
    """NFKC, Persian/Arabic letter and digit unification, and safe punctuation mapping.

    Case, word order, negation words, signs, decimal separators and units are untouched.
    """
    out: list[str] = []
    for char in unicodedata.normalize("NFKC", text):
        if char in _STRIPPED:
            continue
        if not char.isascii() and char.isdecimal():
            out.append(str(unicodedata.decimal(char)))
        else:
            out.append(char)
    return "".join(out).translate(_LETTER_MAP)


# Tokenization

_CHUNK = re.compile(r"[+\-]?[^\W_]+(?:[.,:/'\-][^\W_]+)*|[%$\u20ac\u00a3\u00a5\u00b0]")
_NUMERIC = re.compile(r"\d+(?:[.,:/\-]\d+)*")
_NUMBER_THEN_LETTERS = re.compile(r"(\d+(?:[.,:/\-]\d+)*)([^\W\d_]+)")
_HYPHENATED_WORDS = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)+")
_POSSESSIVE = re.compile(r"'s$")
_THOUSANDS = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?")
_PLAIN = re.compile(r"\d+(?:\.\d+)?")
_DECIMAL_COMMA = re.compile(r"\d+,\d+")
_EUROPEAN = re.compile(r"\d{1,3}(?:\.\d{3})+,\d+")


def canonical_number(raw: str) -> str | None:
    """Canonical decimal text for ``raw`` or ``None`` when it is not an unambiguous number.

    ``1,250.00``, ``1.250,00`` and ``1250`` are equal. ``3,5`` is a decimal comma;
    ``1,250`` is a thousands separator. Anything else (``1,2345``, ``10-20``, ``12:30``) is not a number here.
    """
    sign = ""
    body = raw
    if body[:1] in {"+", "-"}:
        sign = "-" if body[0] == "-" else ""
        body = body[1:]
    if _THOUSANDS.fullmatch(body) and not body.startswith("0,"):
        body = body.replace(",", "")
    elif _PLAIN.fullmatch(body):
        pass
    elif _EUROPEAN.fullmatch(body):
        body = body.replace(".", "").replace(",", ".")
    elif _DECIMAL_COMMA.fullmatch(body):
        body = body.replace(",", ".")
    else:
        return None
    try:
        value = Decimal(body)
    except InvalidOperation:
        return None
    text = format(value.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in {"", "0"}:
        return "0"
    return f"{sign}{text}"


def tokenize(folded: str) -> list[str]:
    """Case-preserving tokens of already folded text.

    Words, canonical numbers (with an attached minus sign), numeric forms such as
    ``12:30`` and ``2026-03-05``, identifiers such as ``ORD-2041``, and unit or
    currency symbols are kept. A number glued to letters (``5kg``) is split so
    ``5kg`` and ``5 kg`` compare equal. Other punctuation separates tokens.
    """
    tokens: list[str] = []
    for chunk in _CHUNK.findall(folded):
        sign = ""
        if chunk[0] in {"+", "-"} and len(chunk) > 1:
            sign, chunk = chunk[0], chunk[1:]
        if _NUMERIC.fullmatch(chunk):
            tokens.append(_numeric_token(sign, chunk))
            continue
        split = _NUMBER_THEN_LETTERS.fullmatch(chunk)
        if split:
            tokens.append(_numeric_token(sign, split.group(1)))
            tokens.append(split.group(2))
            continue
        if _HYPHENATED_WORDS.fullmatch(chunk):
            tokens.extend(chunk.split("-"))
            continue
        tokens.append(_POSSESSIVE.sub("", chunk) or chunk)
    return tokens


def _numeric_token(sign: str, body: str) -> str:
    canonical = canonical_number(f"{sign}{body}")
    if canonical is not None:
        return canonical
    return f"-{body}" if sign == "-" else body


@dataclass(frozen=True, slots=True)
class NormalizedText:
    text: str
    tokens: tuple[str, ...]

    @property
    def token_set(self) -> frozenset[str]:
        return frozenset(self.tokens)


def normalize_folded(folded: str) -> NormalizedText:
    tokens = tuple(token.casefold() for token in tokenize(folded))
    return NormalizedText(" ".join(tokens), tokens)


def normalize(text: str) -> NormalizedText:
    """Lower-cased token string used for lexical similarity."""
    return normalize_folded(fold_characters(text))


# Similarity primitives


def jaccard_milli(left: frozenset[str], right: frozenset[str]) -> int:
    union = len(left | right)
    if union == 0:
        raise ComparisonEmpty
    return len(left & right) * MILLI // union


def levenshtein_distance_reference(left: str, right: str) -> int:
    """Two-row dynamic programming. Used as the reference the production routine is tested against."""
    if len(left) < len(right):
        left, right = right, left
    previous = list(range(len(right) + 1))
    for i, a in enumerate(left, start=1):
        current = [i]
        for j, b in enumerate(right, start=1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (a != b)))
        previous = current
    return previous[-1]


def levenshtein_distance(
    left: str,
    right: str,
    *,
    deadline: float | None = None,
    clock: Callable[[], float] = time.perf_counter,
) -> int:
    """Exact edit distance with Myers' bit-parallel algorithm (Hyyro's global variant).

    Memory is linear in the shorter string and time is one big-integer step per
    character of the longer one, so the 8000-character responses stay in milliseconds.
    Raises ``ComparisonUnavailable`` if ``deadline`` (a ``clock`` value) passes.
    """
    if len(left) > len(right):
        left, right = right, left
    pattern_length = len(left)
    if pattern_length == 0:
        return len(right)
    masks: dict[str, int] = {}
    for index, char in enumerate(left):
        masks[char] = masks.get(char, 0) | (1 << index)
    full = (1 << pattern_length) - 1
    high_bit = 1 << (pattern_length - 1)
    vertical_plus = full
    vertical_minus = 0
    score = pattern_length
    for step, char in enumerate(right):
        if deadline is not None and step % _TIME_CHECK_INTERVAL == 0 and clock() > deadline:
            raise ComparisonUnavailable("COMPARISON_TIME_BUDGET_EXCEEDED")
        equal = masks.get(char, 0)
        x_vertical = equal | vertical_minus
        x_horizontal = (((equal & vertical_plus) + vertical_plus) ^ vertical_plus) | equal
        horizontal_plus = vertical_minus | ~(x_horizontal | vertical_plus)
        horizontal_minus = vertical_plus & x_horizontal
        if horizontal_plus & high_bit:
            score += 1
        elif horizontal_minus & high_bit:
            score -= 1
        horizontal_plus = (horizontal_plus << 1) | 1
        horizontal_minus <<= 1
        vertical_plus = (horizontal_minus | ~(x_vertical | horizontal_plus)) & full
        vertical_minus = horizontal_plus & x_vertical
    return score


def levenshtein_milli(
    left: str,
    right: str,
    *,
    deadline: float | None = None,
    clock: Callable[[], float] = time.perf_counter,
) -> int:
    longest = max(len(left), len(right))
    if longest == 0:
        raise ComparisonEmpty
    distance = levenshtein_distance(left, right, deadline=deadline, clock=clock)
    return (longest - distance) * MILLI // longest


# Comparator


@dataclass(frozen=True, slots=True)
class SimilarityParams:
    jaccard_weight_milli: int
    levenshtein_weight_milli: int
    threshold_milli: int
    maximum_chars: int
    time_budget_ms: int
    normalization_version: str = NORMALIZATION_VERSION

    def descriptor(self) -> dict[str, object]:
        """What a decision record stores about how two responses were compared."""
        return {
            "algorithm": ALGORITHM_ID,
            "normalizationVersion": self.normalization_version,
            "jaccardWeightMilli": self.jaccard_weight_milli,
            "levenshteinWeightMilli": self.levenshtein_weight_milli,
            "thresholdMilli": self.threshold_milli,
            "maximumChars": self.maximum_chars,
            "timeBudgetMs": self.time_budget_ms,
            "mlModels": [],
        }


@dataclass(frozen=True, slots=True)
class SimilarityScore:
    jaccard_milli: int
    levenshtein_milli: int
    final_milli: int
    exact_match: bool

    def record(self) -> dict[str, object]:
        return {
            "jaccardMilli": self.jaccard_milli,
            "levenshteinMilli": self.levenshtein_milli,
            "finalMilli": self.final_milli,
            "exactMatch": self.exact_match,
        }


class LexicalComparator:
    """Compares two texts with the session's frozen parameters. Stateless and thread-safe."""

    def __init__(
        self,
        params: SimilarityParams,
        *,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self.params = params
        self._clock = clock

    def normalize(self, text: str) -> NormalizedText:
        if len(text) > self.params.maximum_chars:
            raise ComparisonTooLong
        folded = fold_characters(text)
        if len(folded) > self.params.maximum_chars:
            raise ComparisonTooLong
        normalized = normalize_folded(folded)
        if not normalized.tokens:
            raise ComparisonEmpty
        return normalized

    def score(self, left: NormalizedText, right: NormalizedText) -> SimilarityScore:
        """Score two normalized texts. Raises a ``ComparisonError``; never returns agreement on failure."""
        if len(left.text) > self.params.maximum_chars or len(right.text) > self.params.maximum_chars:
            raise ComparisonTooLong
        if not left.tokens or not right.tokens:
            raise ComparisonEmpty
        if left.text == right.text:
            return SimilarityScore(MILLI, MILLI, MILLI, True)
        deadline = self._clock() + self.params.time_budget_ms / 1000
        jaccard = jaccard_milli(left.token_set, right.token_set)
        edit = levenshtein_milli(left.text, right.text, deadline=deadline, clock=self._clock)
        final = (
            self.params.jaccard_weight_milli * jaccard + self.params.levenshtein_weight_milli * edit
        ) // MILLI
        return SimilarityScore(jaccard, edit, final, False)

    def similarity(self, left: str, right: str) -> SimilarityScore:
        return self.score(self.normalize(left), self.normalize(right))

    def agrees(self, score: SimilarityScore) -> bool:
        return score.final_milli >= self.params.threshold_milli
