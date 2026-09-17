"""SQLite persistence for durable desktop task summaries and snapshot indexes."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Literal
from uuid import UUID, uuid4

from repobrief.application.desktop.models import (
    SnapshotRecord,
    TaskEvent,
    TaskRecord,
    TaskRequest,
    TaskTransitionError,
    transition_task,
)
from repobrief.domain.errors import InputError

_SCHEMA_VERSION = 1
_EVENT_LIMIT = 200
_TASK_STATES = (
    "validating",
    "running",
    "completed",
    "partial",
    "failed",
    "cancelled",
    "interrupted",
)
_TASK_PHASES = (
    "validating",
    "running",
    "collecting",
    "collected",
    "analyzing",
    "publishing",
    "completed",
    "partial",
    "failed",
    "cancelled",
    "interrupted",
)
_TOKEN_PATTERN = re.compile(
    r"""(?ix)
    \b(?:authorization\s*:\s*(?:bearer|token|basic)\s+|
       (?:bearer|token|password|api[_-]?key|access[_-]?token|github[_-]?token)\s*[=:]\s*)
    [^\s,;]+|
    \b(?:gh[pousr]_[A-Za-z0-9_\-]+|github_pat_[A-Za-z0-9_\-]+)\b
    """
)
_ABSOLUTE_PATH_PATTERN = re.compile(r"(?<![:\w])/(?!/)[^\s,;:)\]}'\"]+")
_MACHINE_PATTERN = re.compile(
    r"(?ix)\b(?:hostname|host|machine(?:[-_ ]?id)?|device(?:[-_ ]?id)?)"
    r"\s*[=:]\s*[^\s,;]+"
)


class SqliteTaskStoreError(RuntimeError):
    """Raised when persisted desktop task data is malformed or inconsistent."""


def safe_diagnostic(value: str | None) -> str | None:
    """Return a bounded diagnostic summary without credentials or local identifiers."""

    if value is None:
        return None
    if not isinstance(value, str):
        raise InputError("诊断信息必须是文本")
    redacted = _TOKEN_PATTERN.sub("[redacted]", value)
    redacted = _ABSOLUTE_PATH_PATTERN.sub("[redacted]", redacted)
    redacted = _MACHINE_PATTERN.sub("[redacted]", redacted)
    redacted = redacted.strip()[:500]
    return redacted or "[redacted]"


class SqliteTaskStore:
    """Persist immutable desktop DTOs without retaining workspace paths or secrets."""

    def __init__(self, path: str | Path) -> None:
        database_path = Path(path)
        database_path.parent.mkdir(parents=True, exist_ok=True)
        self._connection_lock = RLock()
        with self._connection_lock:
            self._connection = sqlite3.connect(
                database_path,
                isolation_level=None,
                check_same_thread=False,
            )
            self._connection.row_factory = sqlite3.Row
            self._connection.execute("PRAGMA foreign_keys = ON")
            self._connection.execute("PRAGMA busy_timeout = 5000")
            self._migrate()

    def create_task(self, task: TaskRecord) -> TaskRecord:
        """Insert a new task record and return its safe persisted representation."""

        self._validate_task(task)
        with self._write_transaction() as connection:
            connection.execute(
                """
                INSERT INTO tasks (
                    id, state, repository, request_json, created_at, updated_at,
                    terminal_reason, snapshot_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                self._task_values(task),
            )
        return self.get_task(task.id) or self._missing_task(task.id)

    def get_task(self, task_id: str) -> TaskRecord | None:
        """Return one task by its opaque UUID or ``None`` when it is absent."""

        self._validate_uuid4(task_id, "任务 ID")
        with self._connection_lock:
            row = self._connection.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
        return None if row is None else self._task_from_row(row)

    def list_tasks(self) -> list[TaskRecord]:
        """List stored tasks from most recently updated to oldest."""

        with self._connection_lock:
            rows = self._connection.execute(
                "SELECT * FROM tasks ORDER BY updated_at DESC, id DESC"
            ).fetchall()
        return [self._task_from_row(row) for row in rows]

    def update_task(self, task: TaskRecord) -> TaskRecord:
        """Persist an allowed task state transition in an immediate transaction."""

        self._validate_task(task)
        with self._write_transaction() as connection:
            row = connection.execute(
                "SELECT * FROM tasks WHERE id = ?", (task.id,)
            ).fetchone()
            if row is None:
                raise self._missing_task(task.id)
            existing = self._task_from_row(row)
            if (
                task.request != existing.request
                or task.created_at != existing.created_at
            ):
                raise SqliteTaskStoreError("任务请求和创建时间不能修改")
            if task.updated_at < existing.updated_at:
                raise SqliteTaskStoreError("任务更新时间不能回退")
            if task.state != existing.state:
                transition_task(existing, task.state, task.updated_at)
            connection.execute(
                """
                UPDATE tasks
                SET state = ?, repository = ?, request_json = ?, updated_at = ?,
                    terminal_reason = ?, snapshot_id = ?
                WHERE id = ?
                """,
                (
                    task.state,
                    task.request.repository,
                    self._request_to_json(task.request),
                    self._datetime_to_text(task.updated_at),
                    safe_diagnostic(task.error),
                    task.snapshot_id,
                    task.id,
                ),
            )
        return self.get_task(task.id) or self._missing_task(task.id)

    def append_event(self, event: TaskEvent) -> None:
        """Append one real phase event, retaining only the newest 200 per task."""

        self._validate_event(event)
        with self._write_transaction() as connection:
            self._insert_event(connection, event)

    def list_events(
        self,
        task_id: str,
        after_sequence: int | None = None,
    ) -> list[TaskEvent]:
        """List retained events strictly after an opaque durable cursor."""

        self._validate_uuid4(task_id, "任务 ID")
        cursor = self._event_cursor_after(after_sequence)
        with self._connection_lock:
            rows = self._connection.execute(
                """
                SELECT * FROM task_events
                WHERE task_id = ? AND sequence > ?
                ORDER BY sequence ASC
                """,
                (task_id, cursor),
            ).fetchall()
        return [self._event_from_row(row) for row in rows]

    def complete_with_snapshot(
        self,
        task_id: str,
        state: Literal["completed", "partial"],
        snapshot: SnapshotRecord,
    ) -> TaskRecord:
        """Atomically index a published snapshot and terminally complete a task."""

        self._validate_uuid4(task_id, "任务 ID")
        self._validate_snapshot(snapshot)
        if state not in {"completed", "partial"}:
            raise TaskTransitionError(f"不允许以 {state} 完成任务")
        if snapshot.task_id != task_id:
            raise SqliteTaskStoreError("任务和快照 ID 必须匹配")

        with self._write_transaction() as connection:
            row = connection.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if row is None:
                raise self._missing_task(task_id)
            existing = self._task_from_row(row)
            if existing.state != "running":
                raise TaskTransitionError(f"不允许从 {existing.state} 完成任务")
            if snapshot.created_at < existing.updated_at:
                raise SqliteTaskStoreError("快照创建时间不能早于任务更新时间")

            terminal = transition_task(existing, state, snapshot.created_at)
            self._upsert_snapshot_index(connection, snapshot)
            connection.execute(
                """
                UPDATE tasks
                SET state = ?, updated_at = ?, terminal_reason = NULL, snapshot_id = ?
                WHERE id = ?
                """,
                (
                    terminal.state,
                    self._datetime_to_text(terminal.updated_at),
                    snapshot.id,
                    task_id,
                ),
            )
        return self.get_task(task_id) or self._missing_task(task_id)

    def upsert_snapshot(self, snapshot: SnapshotRecord) -> SnapshotRecord:
        """Persist one snapshot index entry and atomically attach it to its task."""

        self._validate_snapshot(snapshot)
        with self._write_transaction() as connection:
            task_exists = connection.execute(
                "SELECT 1 FROM tasks WHERE id = ?", (snapshot.task_id,)
            ).fetchone()
            if task_exists is None:
                raise self._missing_task(snapshot.task_id)
            self._upsert_snapshot_index(connection, snapshot)
            connection.execute(
                "UPDATE tasks SET snapshot_id = ? WHERE id = ?",
                (snapshot.id, snapshot.task_id),
            )
        with self._connection_lock:
            row = self._connection.execute(
                "SELECT * FROM snapshots WHERE id = ?", (snapshot.id,)
            ).fetchone()
        return self._snapshot_from_row(row)

    def list_snapshots(self, task_id: str | None = None) -> list[SnapshotRecord]:
        """List snapshot indexes, optionally scoped to one task."""

        with self._connection_lock:
            if task_id is None:
                rows = self._connection.execute(
                    "SELECT * FROM snapshots ORDER BY created_at DESC, id DESC"
                ).fetchall()
            else:
                self._validate_uuid4(task_id, "任务 ID")
                rows = self._connection.execute(
                    """
                    SELECT * FROM snapshots WHERE task_id = ?
                    ORDER BY created_at DESC, id DESC
                    """,
                    (task_id,),
                ).fetchall()
        return [self._snapshot_from_row(row) for row in rows]

    def get_snapshot(self, snapshot_id: str) -> SnapshotRecord | None:
        """Return one snapshot index by its opaque UUID."""

        self._validate_uuid4(snapshot_id, "快照 ID")
        with self._connection_lock:
            row = self._connection.execute(
                "SELECT * FROM snapshots WHERE id = ?", (snapshot_id,)
            ).fetchone()
        return None if row is None else self._snapshot_from_row(row)

    def delete_snapshot(self, snapshot_id: str) -> None:
        """Remove an index after its evidence has moved to recoverable trash."""

        self._validate_uuid4(snapshot_id, "快照 ID")
        with self._write_transaction() as connection:
            connection.execute("DELETE FROM snapshots WHERE id = ?", (snapshot_id,))
            connection.execute(
                "UPDATE tasks SET snapshot_id = NULL WHERE snapshot_id = ?",
                (snapshot_id,),
            )

    def mark_active_tasks_interrupted(self, now: datetime) -> list[str]:
        """Recover after restart by terminally interrupting active tasks once."""

        timestamp = self._datetime_to_text(now)
        with self._write_transaction() as connection:
            rows = connection.execute(
                """
                SELECT id FROM tasks
                WHERE state IN ('validating', 'running')
                ORDER BY created_at ASC, id ASC
                """
            ).fetchall()
            affected = [row["id"] for row in rows]
            for task_id in affected:
                connection.execute(
                    """
                    UPDATE tasks
                    SET state = 'interrupted', updated_at = ?,
                        terminal_reason = 'Task interrupted after restart.'
                    WHERE id = ?
                    """,
                    (timestamp, task_id),
                )
                self._insert_event(
                    connection,
                    TaskEvent(
                        id=str(uuid4()),
                        task_id=task_id,
                        phase="interrupted",
                        occurred_at=now,
                        message="Task interrupted after restart.",
                    ),
                )
        return affected

    @contextmanager
    def _write_transaction(self) -> Iterator[sqlite3.Connection]:
        with self._connection_lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                yield self._connection
            except BaseException:
                self._connection.rollback()
                raise
            else:
                self._connection.commit()

    def _migrate(self) -> None:
        with self._write_transaction() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL
                )
                """
            )
            row = connection.execute(
                "SELECT MAX(version) AS version FROM schema_migrations"
            ).fetchone()
            version = row["version"] if row["version"] is not None else 0
            if version > _SCHEMA_VERSION:
                raise SqliteTaskStoreError(
                    "SQLite schema version is newer than supported"
                )
            if version == 0:
                self._apply_v1_schema(connection)
                connection.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (1, ?)",
                    (self._datetime_to_text(datetime.now().astimezone()),),
                )

    @staticmethod
    def _apply_v1_schema(connection: sqlite3.Connection) -> None:
        task_states = ", ".join(f"'{state}'" for state in _TASK_STATES)
        task_phases = ", ".join(f"'{phase}'" for phase in _TASK_PHASES)
        connection.execute(
            f"""
            CREATE TABLE tasks (
                id TEXT PRIMARY KEY,
                state TEXT NOT NULL CHECK (state IN ({task_states})),
                repository TEXT NOT NULL,
                request_json TEXT NOT NULL CHECK (json_valid(request_json)),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                terminal_reason TEXT,
                snapshot_id TEXT
            )
            """
        )
        connection.execute(
            f"""
            CREATE TABLE task_events (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT NOT NULL UNIQUE,
                task_id TEXT NOT NULL,
                phase TEXT NOT NULL CHECK (phase IN ({task_phases})),
                occurred_at TEXT NOT NULL,
                message TEXT,
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE RESTRICT
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE snapshots (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                verified INTEGER NOT NULL CHECK (verified IN (0, 1)),
                created_at TEXT NOT NULL,
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE RESTRICT
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE settings (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL CHECK (json_valid(value_json))
            )
            """
        )
        connection.execute(
            "CREATE INDEX task_events_task_order ON task_events(task_id, occurred_at, sequence)"
        )
        connection.execute(
            """
            CREATE UNIQUE INDEX one_active_task
            ON tasks (1)
            WHERE state IN ('validating', 'running')
            """
        )
        connection.execute(
            "CREATE INDEX snapshots_task_order ON snapshots(task_id, created_at DESC, id DESC)"
        )

    def _insert_event(self, connection: sqlite3.Connection, event: TaskEvent) -> None:
        self._validate_event(event)
        connection.execute(
            """
            INSERT INTO task_events (id, task_id, phase, occurred_at, message)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                event.id,
                event.task_id,
                event.phase,
                self._datetime_to_text(event.occurred_at),
                safe_diagnostic(event.message),
            ),
        )
        count = connection.execute(
            "SELECT COUNT(*) FROM task_events WHERE task_id = ?", (event.task_id,)
        ).fetchone()[0]
        excess = count - _EVENT_LIMIT
        if excess > 0:
            connection.execute(
                """
                DELETE FROM task_events
                WHERE sequence IN (
                    SELECT sequence FROM task_events
                    WHERE task_id = ?
                    ORDER BY sequence ASC
                    LIMIT ?
                )
                """,
                (event.task_id, excess),
            )

    def _upsert_snapshot_index(
        self, connection: sqlite3.Connection, snapshot: SnapshotRecord
    ) -> None:
        existing = connection.execute(
            "SELECT * FROM snapshots WHERE id = ?", (snapshot.id,)
        ).fetchone()
        if existing is not None and (
            existing["task_id"] != snapshot.task_id
            or existing["created_at"] != self._datetime_to_text(snapshot.created_at)
        ):
            raise SqliteTaskStoreError("不可变快照索引不能重新分配")
        connection.execute(
            """
            INSERT INTO snapshots (id, task_id, verified, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET verified = excluded.verified
            """,
            (
                snapshot.id,
                snapshot.task_id,
                int(snapshot.verified),
                self._datetime_to_text(snapshot.created_at),
            ),
        )

    @staticmethod
    def _request_to_json(request: TaskRequest) -> str:
        return json.dumps(
            {
                "repository": request.repository,
                "requested_from": SqliteTaskStore._datetime_to_text(
                    request.requested_from
                ),
                "requested_to_exclusive": SqliteTaskStore._datetime_to_text(
                    request.requested_to_exclusive
                ),
                "budget_choice": request.budget_choice,
                "max_pages": request.max_pages,
                "branch": request.branch,
            },
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )

    @staticmethod
    def _request_from_json(value: str) -> TaskRequest:
        try:
            payload = json.loads(value)
            if not isinstance(payload, dict) or set(payload) != {
                "branch",
                "budget_choice",
                "max_pages",
                "repository",
                "requested_from",
                "requested_to_exclusive",
            }:
                raise ValueError
            return TaskRequest(
                repository=payload["repository"],
                requested_from=SqliteTaskStore._datetime_from_text(
                    payload["requested_from"]
                ),
                requested_to_exclusive=SqliteTaskStore._datetime_from_text(
                    payload["requested_to_exclusive"]
                ),
                budget_choice=payload["budget_choice"],
                max_pages=payload["max_pages"],
                branch=payload["branch"],
            )
        except (InputError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise SqliteTaskStoreError("任务请求索引已损坏") from error

    @staticmethod
    def _datetime_to_text(value: datetime) -> str:
        if value.tzinfo is None or value.utcoffset() is None:
            raise InputError("持久化时间必须包含时区")
        return value.astimezone(timezone.utc).isoformat()

    @staticmethod
    def _datetime_from_text(value: object) -> datetime:
        if not isinstance(value, str):
            raise TypeError("persisted datetime must be text")
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("persisted datetime must include a timezone")
        return parsed

    @staticmethod
    def _validate_uuid4(value: str, label: str) -> None:
        if not isinstance(value, str):
            raise InputError(f"{label}必须是 canonical UUID4 字符串")
        try:
            parsed = UUID(value)
        except (ValueError, AttributeError):
            raise InputError(f"{label}必须是 canonical UUID4 字符串") from None
        if parsed.version != 4 or str(parsed) != value:
            raise InputError(f"{label}必须是 canonical UUID4 字符串")

    @staticmethod
    def _event_cursor_after(value: int | None) -> int:
        if value is None:
            return 0
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise InputError("事件游标必须是非负整数")
        return value

    def _validate_task(self, task: TaskRecord) -> None:
        self._validate_uuid4(task.id, "任务 ID")
        if task.snapshot_id is not None:
            self._validate_uuid4(task.snapshot_id, "快照 ID")

    def _validate_event(self, event: TaskEvent) -> None:
        self._validate_uuid4(event.id, "事件 ID")
        self._validate_uuid4(event.task_id, "任务 ID")

    def _validate_snapshot(self, snapshot: SnapshotRecord) -> None:
        self._validate_uuid4(snapshot.id, "快照 ID")
        self._validate_uuid4(snapshot.task_id, "任务 ID")

    def _task_values(self, task: TaskRecord) -> tuple[object, ...]:
        return (
            task.id,
            task.state,
            task.request.repository,
            self._request_to_json(task.request),
            self._datetime_to_text(task.created_at),
            self._datetime_to_text(task.updated_at),
            safe_diagnostic(task.error),
            task.snapshot_id,
        )

    @staticmethod
    def _missing_task(task_id: str) -> SqliteTaskStoreError:
        return SqliteTaskStoreError(f"任务不存在: {task_id}")

    def _task_from_row(self, row: sqlite3.Row) -> TaskRecord:
        try:
            return TaskRecord(
                id=row["id"],
                state=row["state"],
                request=self._request_from_json(row["request_json"]),
                created_at=self._datetime_from_text(row["created_at"]),
                updated_at=self._datetime_from_text(row["updated_at"]),
                snapshot_id=row["snapshot_id"],
                error=row["terminal_reason"],
            )
        except (InputError, KeyError, TypeError, ValueError) as error:
            raise SqliteTaskStoreError("任务索引已损坏") from error

    def _event_from_row(self, row: sqlite3.Row) -> TaskEvent:
        try:
            event = TaskEvent(
                id=row["id"],
                task_id=row["task_id"],
                phase=row["phase"],
                occurred_at=self._datetime_from_text(row["occurred_at"]),
                message=row["message"],
                cursor=row["sequence"],
            )
            self._validate_event(event)
            return event
        except (InputError, KeyError, TypeError, ValueError) as error:
            raise SqliteTaskStoreError("任务事件索引已损坏") from error

    def _snapshot_from_row(self, row: sqlite3.Row) -> SnapshotRecord:
        try:
            return SnapshotRecord(
                id=row["id"],
                task_id=row["task_id"],
                verified=bool(row["verified"]),
                created_at=self._datetime_from_text(row["created_at"]),
            )
        except (InputError, KeyError, TypeError, ValueError) as error:
            raise SqliteTaskStoreError("快照索引已损坏") from error
