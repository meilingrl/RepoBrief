from dataclasses import FrozenInstanceError
from datetime import datetime, timezone

import pytest

from repobrief.application.desktop.models import (
    SnapshotRecord,
    TaskRecord,
    TaskRequest,
    TaskTransitionError,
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


@pytest.mark.parametrize("max_pages", [0, -1, 101, True, False, 1.0])
def test_task_request_rejects_invalid_page_limits(max_pages):
    with pytest.raises(InputError):
        TaskRequest.from_input("owner/repo", max_pages=max_pages)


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
