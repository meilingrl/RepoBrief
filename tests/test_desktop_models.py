from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from repobrief.application.desktop.models import (
    SnapshotRecord,
    TaskEvent,
    TaskRecord,
    TaskRequest,
    TaskTransitionError,
    add_calendar_months,
    transition_task,
)
from repobrief.domain.errors import InputError

NOW = datetime(2026, 9, 6, 12, 0, tzinfo=timezone.utc)


def task(*, state="running"):
    return TaskRecord(
        request=TaskRequest.from_input(
            "owner/repo", from_date="2025-01-01", to_date="2025-12-31"
        ),
        state=state,
        created_at=NOW,
        updated_at=NOW,
    )


def test_transition_allows_running_to_partial_but_never_cancelled_to_completed():
    running = task(state="running")
    assert transition_task(running, "partial", NOW).state == "partial"

    cancelled = task(state="cancelled")
    with pytest.raises(TaskTransitionError):
        transition_task(cancelled, "completed", NOW)


def test_task_request_rejects_range_longer_than_24_calendar_months():
    with pytest.raises(InputError, match="24"):
        TaskRequest.from_input(
            "owner/repo", from_date="2024-01-01", to_date="2026-01-02"
        )


def test_task_request_allows_exactly_24_calendar_months():
    request = TaskRequest.from_input(
        "owner/repo", from_date="2024-01-31", to_date="2026-01-30"
    )

    assert request.requested_to_exclusive == datetime(2026, 1, 31, tzinfo=timezone.utc)
    assert request.requested_to_exclusive == add_calendar_months(
        request.requested_from, 24
    )


def test_task_request_clamps_leap_day_at_target_month_end():
    request = TaskRequest.from_input(
        "owner/repo", from_date="2024-02-29", to_date="2026-02-27"
    )

    assert request.requested_to_exclusive == datetime(2026, 2, 28, tzinfo=timezone.utc)
    assert add_calendar_months(request.requested_from, 24) == datetime(
        2026, 2, 28, tzinfo=timezone.utc
    )


def test_task_request_defaults_to_twelve_months_and_normalizes_to_utc():
    request = TaskRequest.from_input(
        "https://github.com/owner/repo.git",
        to_date="2026-09-06",
    )

    assert request.repository == "owner/repo"
    assert request.budget_choice == "recommended"
    assert request.max_pages == 100
    assert request.requested_from == datetime(2025, 9, 6, tzinfo=timezone.utc)
    assert request.requested_to_exclusive == datetime(2026, 9, 7, tzinfo=timezone.utc)


def test_task_request_clamps_only_when_target_month_is_shorter():
    request = TaskRequest.from_input(
        "owner/repo", from_date="2024-01-31", to_date="2026-01-30"
    )
    assert request.requested_from == datetime(2024, 1, 31, tzinfo=timezone.utc)
    assert request.requested_to_exclusive == datetime(2026, 1, 31, tzinfo=timezone.utc)


def test_task_request_rejects_invalid_budget_choice():
    with pytest.raises(InputError, match="预算"):
        TaskRequest.from_input("owner/repo", budget_choice="invalid")


@pytest.mark.parametrize("max_pages", [0, -1, 101, True, False, 1.0])
def test_task_request_rejects_invalid_page_limits(max_pages):
    with pytest.raises(InputError):
        TaskRequest.from_input("owner/repo", max_pages=max_pages)


def test_task_event_uses_fact_phase_and_rejects_unknown_phase():
    event = TaskEvent(
        task_id="task-1", phase="collecting", occurred_at=NOW, message="started"
    )

    assert event.phase == "collecting"
    assert event.task_id == "task-1"
    assert event.cursor is None
    with pytest.raises(InputError, match="阶段"):
        TaskEvent(task_id="task-1", phase="unknown", occurred_at=NOW)


@pytest.mark.parametrize("record_type", [TaskRecord, SnapshotRecord])
@pytest.mark.parametrize(
    "record_id", ["path/to/task", "not-a-uuid", str(uuid4()).upper()]
)
def test_records_reject_non_canonical_uuid4_ids(record_type, record_id):
    if record_type is TaskRecord:
        kwargs = {"request": TaskRequest.from_input("owner/repo"), "created_at": NOW}
    else:
        kwargs = {"task_id": "task-1", "verified": True, "created_at": NOW}

    with pytest.raises(InputError, match="UUID4"):
        record_type(id=record_id, **kwargs)


def test_records_accept_canonical_uuid4_ids_for_rehydration():
    task_id = str(uuid4())
    snapshot_id = str(uuid4())

    record = TaskRecord(
        request=TaskRequest.from_input("owner/repo"), id=task_id, created_at=NOW
    )
    snapshot = SnapshotRecord(
        task_id=record.id, verified=True, created_at=NOW, id=snapshot_id
    )

    assert record.id == task_id
    assert snapshot.id == snapshot_id


def test_desktop_records_are_immutable_and_ids_are_generated():
    first = task()
    second = task()
    snapshot = SnapshotRecord(task_id=first.id, verified=True, created_at=NOW)

    assert first.id != second.id
    assert snapshot.id
    with pytest.raises(FrozenInstanceError):
        first.state = "failed"
    with pytest.raises(FrozenInstanceError):
        snapshot.task_id = "client-selected"


def test_transition_updates_state_and_timestamp_without_mutating_task():
    original = task()
    updated = transition_task(original, "completed", NOW)

    assert updated is not original
    assert updated.id == original.id
    assert updated.state == "completed"
    assert updated.updated_at == NOW
    assert original.state == "running"
