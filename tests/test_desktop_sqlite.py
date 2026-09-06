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

from repobrief.adapters.desktop.sqlite_store import SqliteTaskStore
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
        assert read.result() == [pending_event]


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


def test_events_are_capped_at_two_hundred_and_listed_chronologically(tmp_path):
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
    assert [item.occurred_at for item in events] == sorted(
        item.occurred_at for item in events
    )

    store.append_event(
        event(
            record.id,
            occurred_at=NOW - timedelta(seconds=1),
            message="old event",
        )
    )

    assert [item.message for item in store.list_events(record.id)] == [
        f"event {sequence}" for sequence in range(5, 205)
    ]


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
