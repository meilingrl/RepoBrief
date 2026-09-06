"""Dependency-inverted contracts for desktop task execution."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol, TypeAlias

from repobrief.application.desktop.models import SnapshotRecord, TaskEvent, TaskRecord
from repobrief.application.models import ProgressEvent, ReportRequest

WorkerOutcomeStatus = Literal["completed", "partial", "failed", "cancelled"]


@dataclass(frozen=True)
class WorkerOutcome:
    """Terminal worker fact without local paths or diagnostics."""

    status: WorkerOutcomeStatus


WorkerMessage: TypeAlias = ProgressEvent | WorkerOutcome
WorkerCallback: TypeAlias = Callable[[WorkerMessage], None]


class TaskStore(Protocol):
    """Durable task and event persistence required by a future TaskService."""

    def create_task(self, task: TaskRecord) -> TaskRecord: ...

    def update_task(self, task: TaskRecord) -> TaskRecord: ...

    def append_event(self, event: TaskEvent) -> None: ...

    def upsert_snapshot(self, snapshot: SnapshotRecord) -> SnapshotRecord: ...


class Workspace(Protocol):
    """Build a report request from a task using controlled workspace roots."""

    def report_request_for(self, task: TaskRecord) -> ReportRequest: ...


class Worker(Protocol):
    """Run at most one desktop report worker at a time."""

    def start(self, task: TaskRecord, callback: WorkerCallback) -> None: ...

    def cancel(self, task_id: str) -> None: ...


class CredentialStore(Protocol):
    """Provide an optional credential only inside a controlled runtime."""

    def github_token(self) -> str | None: ...
