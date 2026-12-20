"""Structured consensus test log: what is recorded, what is never recorded, and that it never breaks the flow."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import timedelta

import pytest

from edgemint.consensus import event_log
from edgemint.consensus.metrics import metrics
from tests.consensus.harness import (
    BERLIN,
    NOW,
    PARIS,
    FlakyComparator,
    dispatched,
    make_config,
    make_harness,
    respond,
)


@pytest.fixture(autouse=True)
def memory_only() -> Iterator[None]:
    event_log.set_database_enabled(False)
    event_log.clear_recent_events()
    yield
    event_log.set_database_enabled(None)
    event_log.clear_recent_events()


def _codes() -> list[str]:
    return [event.event_code for event in event_log.recent_events()]


def _find(code: str) -> event_log.LogEvent:
    matches = [event for event in event_log.recent_events() if event.event_code == code]
    assert matches, f"{code} not logged; got {_codes()}"
    return matches[-1]


# Content rules


def test_sanitize_removes_forbidden_keys_and_bounds_size() -> None:
    cleaned = event_log.sanitize_attributes(
        {
            "score": 912,
            "response": "the customer's private answer",
            "prompt": "private question",
            "token": "abc",
            "nested": {"password": "x", "keep": [1, 2, 3]},
            "long": "x" * 5000,
            "many": list(range(500)),
        }
    )
    assert "response" not in cleaned and "prompt" not in cleaned and "token" not in cleaned
    assert "password" not in cleaned["nested"] and cleaned["nested"]["keep"] == [1, 2, 3]
    assert cleaned["score"] == 912
    assert len(cleaned["long"]) < 600
    assert len(cleaned["many"]) == 41 and cleaned["many"][-1] == "<460 more>"


def test_log_event_writes_python_log_and_memory_row(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="edgemint.consensus.events"):
        event_log.log_event(
            "warn",
            "similarity",
            "test.row_and_line",
            "something odd",
            outcome="failure",
            session_id="ses_1",
            task_id="tsk_1",
            slot="B",
            error_code="TEST_CODE",
            similarityMilli=700,
            response="must not be stored",
        )
    row = _find("test.row_and_line")
    assert (row.level, row.component, row.session_id, row.slot, row.error_code) == (
        "warn",
        "similarity",
        "ses_1",
        "B",
        "TEST_CODE",
    )
    assert row.attributes == {"similarityMilli": 700}
    line = next(record for record in caplog.records if "test.row_and_line" in record.getMessage())
    assert line.levelno == logging.WARNING
    assert "ses_1" in line.getMessage() and "must not be stored" not in line.getMessage()


def test_unknown_level_component_and_slot_are_normalised_not_rejected() -> None:
    event_log.log_event("loud", "nowhere", "test.normalise", "x", slot="Z")
    row = _find("test.normalise")
    assert (row.level, row.component, row.slot) == ("warn", "engine", None)
    assert row.attributes["rawSlot"] == "Z"


def test_exception_is_recorded_as_type_and_message() -> None:
    event_log.log_event("error", "bridge", "test.exc", "boom", exc=ValueError("bad value"))
    assert _find("test.exc").attributes["exceptionType"] == "ValueError"
    assert _find("test.exc").attributes["exception"] == "bad value"


def test_throttle_suppresses_repeats_and_reports_the_count() -> None:
    for _ in range(4):
        event_log.log_event("warn", "registry", "test.throttled", "again", throttle_seconds=3600, device_public_id="d1")
    event_log.log_event("warn", "registry", "test.throttled", "other phone", throttle_seconds=3600, device_public_id="d2")
    rows = [event for event in event_log.recent_events() if event.event_code == "test.throttled"]
    assert [row.device_public_id for row in rows] == ["d1", "d2"]


# The log never breaks the consensus path


def test_sink_failure_never_raises_and_is_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    event_log.set_database_enabled(True)
    before = metrics.snapshot()["counters"]["log_events_failed_writes"]

    def broken(_events: list[event_log.LogEvent]) -> None:
        raise RuntimeError("database down")

    monkeypatch.setattr(event_log, "insert_events", broken)
    event_log.log_event("error", "engine", "test.sink_down", "db is down")
    assert event_log.flush(timeout=5)
    assert metrics.snapshot()["counters"]["log_events_failed_writes"] == before + 1
    assert _find("test.sink_down").message == "db is down"  # still in the Python log and the memory ring


def test_events_are_written_in_batches_when_the_database_is_available(monkeypatch: pytest.MonkeyPatch) -> None:
    event_log.set_database_enabled(True)
    stored: list[event_log.LogEvent] = []
    monkeypatch.setattr(event_log, "insert_events", stored.extend)
    for index in range(7):
        event_log.log_event("info", "engine", f"test.batch_{index}", "row")
    assert event_log.flush(timeout=5)
    assert sorted(event.event_code for event in stored) == [f"test.batch_{index}" for index in range(7)]


def test_a_broken_event_sink_does_not_change_the_consensus_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(_event: event_log.LogEvent) -> None:
        raise RuntimeError("sink exploded")

    monkeypatch.setattr(event_log._sink, "emit", explode)
    harness = make_harness()
    session, assignments = dispatched(harness)
    respond(harness, assignments, dict(zip("ABC", PARIS, strict=True)))
    harness.engine.advance(session.session_id, NOW + timedelta(seconds=20))
    decision = harness.repository.decision(session.session_id)
    assert decision is not None and decision.outcome == "full_consensus"


# What the engine records at each point where something can go wrong


def test_a_full_consensus_leaves_a_complete_trail() -> None:
    harness = make_harness()
    session, assignments = dispatched(harness)
    respond(harness, assignments, dict(zip("ABC", PARIS, strict=True)))
    harness.engine.advance(session.session_id, NOW + timedelta(seconds=20))
    codes = _codes()
    for expected in (
        "session.opened",
        "dispatch.completed",
        "response.recorded",
        "evaluation.pair",
        "decision.made",
        "settlement.intent_recorded",
    ):
        assert expected in codes
    assert codes.count("response.recorded") == 3
    assert codes.count("evaluation.pair") == 3
    decided = _find("decision.made")
    assert decided.session_id == session.session_id
    assert decided.attributes["consensusOutcome"] == "full_consensus"
    assert set(decided.attributes["pairs"]) == {"AB", "AC", "BC"}
    assert all(pair["agree"] and pair["similarityMilli"] >= 850 for pair in decided.attributes["pairs"].values())
    assert decided.attributes["thresholdMilli"] == 850
    pair_events = [event for event in event_log.recent_events() if event.event_code == "evaluation.pair"]
    assert all(event.attributes["lexical"] for event in pair_events)


def test_no_consensus_is_a_warning_with_the_reason_and_every_pair() -> None:
    harness = make_harness()
    session, assignments = dispatched(harness)
    respond(harness, assignments, {"A": PARIS[0], "B": BERLIN, "C": "Rome is the capital of Italy."})
    harness.engine.advance(session.session_id, NOW + timedelta(seconds=20))
    event = _find("decision.no_consensus")
    assert event.level == "warn"
    assert event.attributes["reason"] == "NO_COMPATIBLE_PAIR"
    assert set(event.attributes["pairs"]) == {"AB", "AC", "BC"}


def test_a_late_response_is_logged_and_rejected() -> None:
    harness = make_harness()
    _session, assignments = dispatched(harness)
    respond(harness, assignments, {"A": PARIS[0]}, at=NOW + timedelta(seconds=901))
    late = _find("response.late")
    assert (late.level, late.outcome, late.slot) == ("warn", "failure", "A")


def test_an_invalid_response_logs_the_validation_reasons_but_not_the_text() -> None:
    harness = make_harness()
    _session, assignments = dispatched(harness)
    respond(harness, assignments, {"A": ""})
    rejected = [event for event in event_log.recent_events() if event.event_code == "response.rejected"]
    assert rejected and rejected[-1].component == "validation"
    assert rejected[-1].level in {"warn", "error"}
    assert "text" not in rejected[-1].attributes and "response" not in rejected[-1].attributes


def test_a_worker_failure_is_logged_with_the_worker_code() -> None:
    harness = make_harness()
    _session, assignments = dispatched(harness)
    respond(harness, assignments, {"A": None}, errors={"A": "WORKER_OUT_OF_MEMORY"})
    failure = _find("response.rejected")
    assert failure.level == "warn" and failure.error_code == "WORKER_OUT_OF_MEMORY"
    assert failure.attributes["status"] == "execution_failure"


def test_all_workers_failing_ends_in_an_execution_failed_error() -> None:
    harness = make_harness()
    _session, assignments = dispatched(harness)
    respond(harness, assignments, dict.fromkeys("ABC"), errors=dict.fromkeys("ABC", "WORKER_OUT_OF_MEMORY"))
    harness.engine.advance(_session.session_id, NOW + timedelta(seconds=20))
    assert "decision.made" not in _codes()
    assert any(event.level == "error" for event in event_log.recent_events())


def test_a_comparison_outage_is_logged_at_each_retry_and_ends_in_a_terminal_error() -> None:
    broken = FlakyComparator(make_config().similarity_params(), fail_times=99, fail_on="score")
    harness = make_harness(comparator_provider=lambda config: broken)
    session, assignments = dispatched(harness)
    respond(harness, assignments, dict(zip("ABC", PARIS, strict=True)))
    moment = NOW + timedelta(seconds=20)
    harness.engine.advance(session.session_id, moment)
    for step in range(1, 5):
        harness.engine.recover(moment + timedelta(seconds=121 * step))
    codes = _codes()
    assert "similarity.unavailable" in codes
    assert codes.count("evaluation.unavailable") >= 2
    terminal = _find("evaluation.failed_terminal")
    assert terminal.level == "error" and terminal.session_id == session.session_id
    assert "decision.made" not in codes and "decision.no_consensus" not in codes


def test_recovery_isolates_a_session_that_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = make_harness()
    first, assignments = dispatched(harness, task_id="tsk_a")
    respond(harness, assignments, {"A": PARIS[0], "B": PARIS[1]})
    second, other = dispatched(harness, task_id="tsk_b")
    respond(harness, other, {"A": PARIS[0], "B": PARIS[1], "C": PARIS[2]})
    real_advance = harness.engine.advance

    def advance(session_id: str, now):  # type: ignore[no-untyped-def]
        if session_id == first.session_id:
            raise RuntimeError("poisoned session")
        return real_advance(session_id, now)

    monkeypatch.setattr(harness.engine, "advance", advance)
    touched = harness.engine.recover(NOW + timedelta(seconds=1000))
    assert second.session_id in touched
    failed = _find("session.recover_failed")
    assert failed.session_id == first.session_id and failed.level == "error"
    decision = harness.repository.decision(second.session_id)
    assert decision is not None
