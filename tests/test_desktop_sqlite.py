"""Integration tests for the desktop SQLite task index."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from threading import Event
from uuid import uuid4

import pytest

from repobrief.adapters.desktop.sqlite_store import (
    SqliteTaskStore,
    SqliteTaskStoreError,
)
from repobrief.application.desktop.models import (
    SnapshotRecord,
    TaskEvent,
    TaskRecord,
    TaskRequest,
    TaskTransitionError,
    transition_task,
)

NOW = datetime(2026, 9, 6, 12, 0, tzinfo=timezone.utc)


def task(*, state: str = "running") -> TaskRecord:
    return TaskRecord(
        id=str(uuid4()),
        request=TaskRequest.from_input(
            "owner/repo", from_date="2025-01-01", to_date="2025-12-31"
        ),
        state=state,
        created_at=NOW,
        updated_at=NOW,
    )


def event(
    task_id: str,
    *,
    phase: str = "collecting",
    occurred_at: datetime = NOW,
    message: str | None = "collection started",
) -> TaskEvent:
    return TaskEvent(
        id=str(uuid4()),
        task_id=task_id,
        phase=phase,
        occurred_at=occurred_at,
        message=message,
    )


class _BlockingEventStore(SqliteTaskStore):
    """Hold one real event write open while another operation reaches the store."""

    def __init__(self, *args, **kwargs):
        self.write_entered = Event()
        self.release_write = Event()
        self.competing_write_entered = Event()
        super().__init__(*args, **kwargs)

    @contextmanager
    def _write_transaction(self):
        if self.write_entered.is_set():
            self.competing_write_entered.set()
        with super()._write_transaction() as connection:
            yield connection

    def _insert_event(self, connection, item):
        super()._insert_event(connection, item)
        self.write_entered.set()
        assert self.release_write.wait(timeout=5)


def test_concurrent_writes_serialize_use_of_the_shared_connection(tmp_path):
    store = _BlockingEventStore(tmp_path / "index.sqlite3")
    record = task()
    store.create_task(record)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first_write = executor.submit(store.append_event, event(record.id))
        assert store.write_entered.wait(timeout=5)
        second_write = executor.submit(store.append_event, event(record.id))
        try:
            assert store.competing_write_entered.wait(timeout=5)
            with pytest.raises(FutureTimeoutError):
                second_write.result(timeout=0.2)
        finally:
            store.release_write.set()

        first_write.result()
        second_write.result()

    assert len(store.list_events(record.id)) == 2


def test_reads_wait_for_an_active_write_transaction_on_the_shared_connection(tmp_path):
    store = _BlockingEventStore(tmp_path / "index.sqlite3")
    record = task()
    pending_event = event(record.id)
    store.create_task(record)

    with ThreadPoolExecutor(max_workers=2) as executor:
        write = executor.submit(store.append_event, pending_event)
        assert store.write_entered.wait(timeout=5)
        read = executor.submit(store.list_events, record.id)
        try:
            with pytest.raises(FutureTimeoutError):
                read.result(timeout=0.2)
        finally:
            store.release_write.set()

        write.result()
        assert [item.id for item in read.result()] == [pending_event.id]


def test_reopen_marks_non_terminal_task_interrupted_and_keeps_events(tmp_path):
    store = SqliteTaskStore(tmp_path / "index.sqlite3")
    record = task()
    store.create_task(record)
    store.append_event(event(record.id))

    reopened = SqliteTaskStore(tmp_path / "index.sqlite3")

    assert reopened.mark_active_tasks_interrupted(NOW) == [record.id]
    assert reopened.get_task(record.id).state == "interrupted"
    events = reopened.list_events(record.id)
    assert [item.phase for item in events] == ["collecting", "interrupted"]
    assert reopened.mark_active_tasks_interrupted(NOW) == []


def test_schema_migration_records_version_one_and_survives_reopen(tmp_path):
    database = tmp_path / "index.sqlite3"
    SqliteTaskStore(database)

    with sqlite3.connect(database) as connection:
        migrations = connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }

    assert migrations == [(1,)]
    assert {"tasks", "task_events", "snapshots", "settings"} <= tables
    assert SqliteTaskStore(database).list_tasks() == []


def test_recent_tasks_are_bounded_and_ordered_by_update_then_id(tmp_path):
    store = SqliteTaskStore(tmp_path / "index.sqlite3")
    for index in range(52):
        updated_at = NOW + timedelta(minutes=min(49, index))
        store.create_task(replace(task(state="completed"), updated_at=updated_at))

    all_rows = sorted(
        store.list_tasks(), key=lambda row: (row.updated_at, row.id), reverse=True
    )
    recent = store.list_recent_tasks(50)

    assert len(recent) == 50
    assert [(row.updated_at, row.id) for row in recent] == sorted(
        [(row.updated_at, row.id) for row in recent], reverse=True
    )
    assert [row.id for row in recent] == [row.id for row in all_rows[:50]]


@pytest.mark.parametrize("limit", [0, -1, 51, True])
def test_recent_tasks_reject_invalid_limits(tmp_path, limit):
    store = SqliteTaskStore(tmp_path / "index.sqlite3")

    with pytest.raises(ValueError):
        store.list_recent_tasks(limit)


def test_events_are_capped_at_two_hundred_in_durable_cursor_order(tmp_path):
    store = SqliteTaskStore(tmp_path / "index.sqlite3")
    record = task()
    store.create_task(record)

    for sequence in range(205):
        store.append_event(
            event(
                record.id,
                occurred_at=NOW + timedelta(seconds=sequence),
                message=f"event {sequence}",
            )
        )

    events = store.list_events(record.id)

    assert len(events) == 200
    assert [item.message for item in events] == [
        f"event {sequence}" for sequence in range(5, 205)
    ]
    assert [item.cursor for item in events] == sorted(item.cursor for item in events)

    store.append_event(
        event(
            record.id,
            occurred_at=NOW - timedelta(seconds=1),
            message="old event",
        )
    )

    assert [item.message for item in store.list_events(record.id)] == [
        *(f"event {sequence}" for sequence in range(6, 205)),
        "old event",
    ]


def test_events_rehydrate_durable_cursors_and_replay_strictly_after_cursor(tmp_path):
    database = tmp_path / "index.sqlite3"
    store = SqliteTaskStore(database)
    record = task()
    store.create_task(record)
    events = [
        event(
            record.id,
            occurred_at=NOW + timedelta(seconds=2),
            message="first persisted",
        ),
        event(
            record.id,
            occurred_at=NOW,
            message="second persisted",
        ),
        event(
            record.id,
            occurred_at=NOW + timedelta(seconds=1),
            message="third persisted",
        ),
    ]
    for item in events:
        store.append_event(item)

    persisted = store.list_events(record.id, after_sequence=None)

    assert [item.message for item in persisted] == [
        "first persisted",
        "second persisted",
        "third persisted",
    ]
    assert [item.cursor for item in persisted] == sorted(
        item.cursor for item in persisted
    )
    assert all(item.cursor is not None for item in persisted)

    replay = store.list_events(record.id, after_sequence=persisted[1].cursor)
    reopened = SqliteTaskStore(database)

    assert [item.id for item in replay] == [events[2].id]
    assert (
        reopened.list_events(record.id, after_sequence=persisted[0].cursor)
        == persisted[1:]
    )


def test_complete_with_snapshot_atomically_creates_index_and_terminal_task(tmp_path):
    store = SqliteTaskStore(tmp_path / "index.sqlite3")
    record = task()
    snapshot = SnapshotRecord(
        id=str(uuid4()),
        task_id=record.id,
        verified=True,
        created_at=NOW + timedelta(minutes=1),
    )
    store.create_task(record)

    completed = store.complete_with_snapshot(record.id, "completed", snapshot)

    assert completed == replace(
        record,
        state="completed",
        updated_at=snapshot.created_at,
        snapshot_id=snapshot.id,
    )
    assert store.get_task(record.id) == completed
    assert store.list_snapshots(record.id) == [snapshot]


def test_complete_with_snapshot_updates_existing_same_task_index(tmp_path):
    store = SqliteTaskStore(tmp_path / "index.sqlite3")
    record = task()
    snapshot = SnapshotRecord(
        id=str(uuid4()), task_id=record.id, verified=True, created_at=NOW
    )
    updated_snapshot = replace(snapshot, verified=False)
    store.create_task(record)
    store.upsert_snapshot(snapshot)

    completed = store.complete_with_snapshot(record.id, "partial", updated_snapshot)

    assert completed.state == "partial"
    assert completed.snapshot_id == snapshot.id
    assert store.list_snapshots(record.id) == [updated_snapshot]


def test_complete_with_snapshot_rejects_non_completion_terminal_target(tmp_path):
    store = SqliteTaskStore(tmp_path / "index.sqlite3")
    record = task()
    snapshot = SnapshotRecord(
        id=str(uuid4()), task_id=record.id, verified=True, created_at=NOW
    )
    store.create_task(record)

    with pytest.raises(TaskTransitionError):
        store.complete_with_snapshot(record.id, "failed", snapshot)

    assert store.get_task(record.id) == record
    assert store.list_snapshots(record.id) == []


@pytest.mark.parametrize(
    "state",
    ["validating", "completed", "partial", "failed", "cancelled", "interrupted"],
)
def test_complete_with_snapshot_rejects_non_running_states_without_partial_writes(
    tmp_path, state
):
    store = SqliteTaskStore(tmp_path / "index.sqlite3")
    record = task(state=state)
    snapshot = SnapshotRecord(
        id=str(uuid4()), task_id=record.id, verified=True, created_at=NOW
    )
    store.create_task(record)

    with pytest.raises(TaskTransitionError):
        store.complete_with_snapshot(record.id, "completed", snapshot)

    assert store.get_task(record.id) == record
    assert store.list_snapshots(record.id) == []


def test_complete_with_snapshot_rejects_mismatched_or_reassigned_snapshots(tmp_path):
    store = SqliteTaskStore(tmp_path / "index.sqlite3")
    first = task(state="completed")
    second = task(state="running")
    first_snapshot = SnapshotRecord(
        id=str(uuid4()), task_id=first.id, verified=True, created_at=NOW
    )
    mismatched_snapshot = SnapshotRecord(
        id=str(uuid4()), task_id=first.id, verified=True, created_at=NOW
    )
    reassigned_snapshot = SnapshotRecord(
        id=first_snapshot.id,
        task_id=second.id,
        verified=False,
        created_at=first_snapshot.created_at,
    )
    store.create_task(first)
    store.upsert_snapshot(first_snapshot)
    store.create_task(second)

    with pytest.raises(SqliteTaskStoreError, match="快照"):
        store.complete_with_snapshot(second.id, "completed", mismatched_snapshot)
    with pytest.raises(SqliteTaskStoreError, match="不可变"):
        store.complete_with_snapshot(second.id, "completed", reassigned_snapshot)

    assert store.get_task(second.id) == second
    assert store.list_snapshots(second.id) == []
    assert store.list_snapshots(first.id) == [first_snapshot]


def test_recovered_task_cannot_complete_or_attach_a_snapshot(tmp_path):
    store = SqliteTaskStore(tmp_path / "index.sqlite3")
    record = task()
    snapshot = SnapshotRecord(
        id=str(uuid4()), task_id=record.id, verified=True, created_at=NOW
    )
    store.create_task(record)
    assert store.mark_active_tasks_interrupted(NOW) == [record.id]

    with pytest.raises(TaskTransitionError):
        store.complete_with_snapshot(record.id, "partial", snapshot)

    assert store.get_task(record.id).state == "interrupted"
    assert store.list_snapshots(record.id) == []


def test_schema_constraint_allows_only_one_active_task(tmp_path):
    store = SqliteTaskStore(tmp_path / "index.sqlite3")
    store.create_task(task(state="validating"))

    with pytest.raises(sqlite3.IntegrityError):
        store.create_task(task(state="running"))


def test_update_validates_transitions_and_keeps_committed_state_on_rejection(tmp_path):
    store = SqliteTaskStore(tmp_path / "index.sqlite3")
    original = task()
    store.create_task(original)
    completed = transition_task(original, "completed", NOW + timedelta(minutes=1))

    store.update_task(completed)

    invalid = replace(completed, state="running", updated_at=NOW + timedelta(minutes=2))
    with pytest.raises(TaskTransitionError):
        store.update_task(invalid)

    assert store.get_task(original.id) == completed


def test_snapshot_upsert_rehydrates_index_and_updates_task_reference(tmp_path):
    store = SqliteTaskStore(tmp_path / "index.sqlite3")
    record = task(state="completed")
    snapshot = SnapshotRecord(
        id=str(uuid4()), task_id=record.id, verified=True, created_at=NOW
    )
    store.create_task(record)

    store.upsert_snapshot(snapshot)
    store.upsert_snapshot(replace(snapshot, verified=False))

    assert store.get_task(record.id).snapshot_id == snapshot.id
    assert store.list_snapshots(record.id) == [replace(snapshot, verified=False)]
    assert store.list_snapshots() == [replace(snapshot, verified=False)]


def test_persisted_diagnostics_redact_secrets_and_absolute_paths(tmp_path):
    database = tmp_path / "index.sqlite3"
    store = SqliteTaskStore(database)
    secret = "ghp_really_secret_value"
    absolute_path = "/Users/alice/RepoBrief/private.json"
    record = replace(
        task(state="failed"),
        error=(
            f"Authorization: Bearer {secret}; source={absolute_path}; "
            "machine-id=ABCD-1234"
        ),
    )
    store.create_task(record)
    store.append_event(
        event(
            record.id,
            phase="failed",
            message=f"token={secret}; file={absolute_path}; hostname=alice-mac",
        )
    )

    with sqlite3.connect(database) as connection:
        persisted = "\n".join(
            value
            for row in connection.execute(
                "SELECT terminal_reason FROM tasks "
                "UNION ALL SELECT message FROM task_events"
            )
            for value in row
            if value is not None
        )

    assert secret not in persisted
    assert absolute_path not in persisted
    assert "alice-mac" not in persisted
    assert "[redacted]" in persisted
