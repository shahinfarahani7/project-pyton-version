"""Response validation and per-task-type comparison strategies.

Worker responses are untrusted data. They are parsed and compared, never
interpreted as instructions, and never truncated to fit a limit: a response
that is too long is invalid.
"""

from __future__ import annotations

import json
import unicodedata
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, ClassVar, Protocol

from edgemint.consensus import deterministic_checks as checks
from edgemint.consensus.errors import ConsensusError
from edgemint.consensus.similarity import normalize


class ResponseStatus(StrEnum):
    VALID = "valid"
    INVALID = "invalid"
    TIMEOUT = "timeout"
    EXECUTION_FAILURE = "execution_failure"
    INFRASTRUCTURE_FAILURE = "infrastructure_failure"
    DUPLICATE = "duplicate"
    LATE = "late"


INFRASTRUCTURE_ERROR_PREFIXES = ("NETWORK_", "TRANSPORT_", "UPLOAD_", "INPUT_FETCH_", "SERVER_")


@dataclass(frozen=True, slots=True)
class ComparableResponse:
    comparison_text: str
    label: str | None = None
    structured: Any = None


@dataclass(frozen=True, slots=True)
class ValidationOutcome:
    status: ResponseStatus
    reasons: tuple[str, ...] = ()
    comparable: ComparableResponse | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def record(self) -> dict[str, Any]:
        return {"status": self.status.value, "reasons": list(self.reasons), **self.details}


class ValidationStrategy(Protocol):
    kind: str

    def comparable(
        self, task_type: str, result_text: str, structured_json: str | None
    ) -> ComparableResponse | str: ...

    def deterministic(
        self, left: ComparableResponse, right: ComparableResponse, rules: checks.ComparisonRules
    ) -> checks.CheckResult: ...

    def informational_similarity_milli(self, left: ComparableResponse, right: ComparableResponse) -> int | None:
        """Strategy specific score used only to choose among agreeing responses; ``None`` means lexical."""
        ...

    requires_lexical_threshold: bool


def _envelope(structured_json: str | None) -> dict[str, Any] | None | str:
    if structured_json is None or not structured_json.strip():
        return None
    try:
        parsed = json.loads(structured_json)
    except json.JSONDecodeError:
        return "STRUCTURED_RESULT_INVALID_JSON"
    if not isinstance(parsed, dict):
        return "STRUCTURED_RESULT_INVALID_JSON"
    from edgemint.results.validator import extract_task_result_payload

    return extract_task_result_payload(parsed)


class FreeTextStrategy:
    kind = "free_text"
    requires_lexical_threshold = True

    def comparable(
        self, task_type: str, result_text: str, structured_json: str | None
    ) -> ComparableResponse | str:
        del task_type, structured_json
        if not normalize(result_text).tokens:
            return "RESPONSE_NO_COMPARABLE_CONTENT"
        return ComparableResponse(" ".join(result_text.split()))

    def deterministic(
        self, left: ComparableResponse, right: ComparableResponse, rules: checks.ComparisonRules
    ) -> checks.CheckResult:
        del rules
        return checks.compare_free_text(left.comparison_text, right.comparison_text)

    def informational_similarity_milli(self, left: ComparableResponse, right: ComparableResponse) -> int | None:
        return None


class ClassificationStrategy:
    kind = "classification"
    requires_lexical_threshold = False
    label_fields: ClassVar[dict[str, str]] = {"review.sentiment": "sentiment"}
    maximum_label_chars = 64

    def comparable(
        self, task_type: str, result_text: str, structured_json: str | None
    ) -> ComparableResponse | str:
        envelope = _envelope(structured_json)
        if isinstance(envelope, str):
            return envelope
        label: object = None
        if envelope is not None:
            if str(envelope.get("status", "")).lower() == "failed":
                return "WORKER_REPORTED_FAILED_STATUS"
            data = envelope.get("data")
            if isinstance(data, dict):
                label = data.get(self.label_fields.get(task_type, "label"))
        else:
            stripped = result_text.strip()
            if "\n" not in stripped and len(stripped) <= self.maximum_label_chars:
                label = stripped
        if not isinstance(label, str) or not label.strip():
            return "CLASSIFICATION_LABEL_MISSING"
        if len(label) > self.maximum_label_chars:
            return "CLASSIFICATION_LABEL_TOO_LONG"
        normalized = checks.normalize_label(label)
        return ComparableResponse(normalized, label=normalized)

    def deterministic(
        self, left: ComparableResponse, right: ComparableResponse, rules: checks.ComparisonRules
    ) -> checks.CheckResult:
        del rules
        return checks.compare_labels(left.label or "", right.label or "")

    def informational_similarity_milli(self, left: ComparableResponse, right: ComparableResponse) -> int | None:
        same = checks.normalize_label(left.label or "") == checks.normalize_label(right.label or "")
        return 1000 if same else 0


class StructuredJsonStrategy:
    kind = "structured_json"
    requires_lexical_threshold = False

    def comparable(
        self, task_type: str, result_text: str, structured_json: str | None
    ) -> ComparableResponse | str:
        del task_type
        envelope = _envelope(structured_json)
        if isinstance(envelope, str):
            return envelope
        value: Any
        if envelope is not None:
            if str(envelope.get("status", "")).lower() == "failed":
                return "WORKER_REPORTED_FAILED_STATUS"
            value = envelope.get("data")
        else:
            try:
                value = json.loads(result_text)
            except json.JSONDecodeError:
                return "STRUCTURED_RESPONSE_INCOMPLETE_OR_INVALID"
        if not isinstance(value, (dict, list)) or not value:
            return "STRUCTURED_RESPONSE_EMPTY"
        canonical = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return ComparableResponse(canonical, structured=value)

    def deterministic(
        self, left: ComparableResponse, right: ComparableResponse, rules: checks.ComparisonRules
    ) -> checks.CheckResult:
        return checks.compare_structured(left.structured, right.structured, required_fields=rules.required_fields)

    def informational_similarity_milli(self, left: ComparableResponse, right: ComparableResponse) -> int | None:
        return checks.structured_similarity_milli(left.structured, right.structured)


_STRATEGIES: dict[str, ValidationStrategy] = {
    "free_text": FreeTextStrategy(),
    "classification": ClassificationStrategy(),
    "structured_json": StructuredJsonStrategy(),
}


def strategy_for(task_type: str, task_type_strategies: dict[str, str]) -> ValidationStrategy:
    kind = task_type_strategies.get(task_type)
    if kind is None:
        raise ConsensusError("CONSENSUS_UNSUPPORTED_TASK_TYPE", task_type)
    return _STRATEGIES[kind]


def _script_counts(text: str) -> tuple[int, int, int]:
    latin = arabic = other = 0
    for char in text:
        if not char.isalpha():
            continue
        name = unicodedata.name(char, "")
        if name.startswith("LATIN"):
            latin += 1
        elif name.startswith("ARABIC"):
            arabic += 1
        else:
            other += 1
    return latin, arabic, other


def validate_response(
    *,
    task_type: str,
    task_type_strategies: dict[str, str],
    result_text: str | None,
    structured_json: str | None,
    error_code: str | None,
    minimum_chars: int,
    maximum_chars: int,
    payload_sha256_expected: str,
    payload_sha256_current: str | None,
) -> ValidationOutcome:
    if error_code:
        status = (
            ResponseStatus.INFRASTRUCTURE_FAILURE
            if error_code.upper().startswith(INFRASTRUCTURE_ERROR_PREFIXES)
            else ResponseStatus.EXECUTION_FAILURE
        )
        return ValidationOutcome(status, (error_code[:64],))
    if payload_sha256_current is not None and payload_sha256_current != payload_sha256_expected:
        return ValidationOutcome(ResponseStatus.INVALID, ("PAYLOAD_HASH_MISMATCH",))
    text = result_text or ""
    stripped = text.strip()
    if not stripped:
        return ValidationOutcome(ResponseStatus.INVALID, ("RESPONSE_EMPTY",))
    if len(stripped) < minimum_chars:
        return ValidationOutcome(ResponseStatus.INVALID, ("RESPONSE_TOO_SHORT",))
    if len(text) > maximum_chars:
        return ValidationOutcome(ResponseStatus.INVALID, ("RESPONSE_TOO_LONG",))
    latin, arabic, other = _script_counts(stripped)
    if other and not latin and not arabic:
        return ValidationOutcome(ResponseStatus.INVALID, ("RESPONSE_LANGUAGE_UNSUPPORTED",))
    strategy = strategy_for(task_type, task_type_strategies)
    comparable = strategy.comparable(task_type, text, structured_json)
    if isinstance(comparable, str):
        return ValidationOutcome(ResponseStatus.INVALID, (comparable,))
    if not comparable.comparison_text:
        return ValidationOutcome(ResponseStatus.INVALID, ("RESPONSE_EMPTY",))
    script = "fa" if arabic > latin else "en" if latin else "none"
    return ValidationOutcome(
        ResponseStatus.VALID,
        (),
        comparable,
        {"strategy": strategy.kind, "dominantScript": script},
    )
