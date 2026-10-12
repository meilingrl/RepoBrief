"""Dependency-inverted contracts for desktop task execution."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol, TypeAlias

from repobrief.application.desktop.models import (
    SnapshotRecord,
    TaskEvent,
    TaskRecord,
)
from repobrief.application.models import ProgressEvent, ReportRequest, ReportResult

WorkerOutcomeStatus = Literal["completed", "partial", "failed", "cancelled"]


@dataclass(frozen=True)
class WorkerOutcome:
    """Terminal worker fact with private, controlled completion evidence."""

    status: WorkerOutcomeStatus
    result: ReportResult | None = field(default=None, repr=False)
    staging_dir: Path | None = field(default=None, repr=False)
    manifest: Mapping[str, object] | None = field(default=None, repr=False)
    diagnostic: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        success = self.status in {"completed", "partial"}
        handoff_is_partial = (self.staging_dir is None) != (self.manifest is None)
        if success and self.result is None:
            raise ValueError("successful worker outcomes require a report result")
        if handoff_is_partial:
            raise ValueError("worker staging and manifest handoff must be paired")
        if not success and any(
            value is not None
            for value in (self.result, self.staging_dir, self.manifest)
        ):
            raise ValueError(
                "failed and cancelled outcomes cannot retain report evidence"
            )
        if self.diagnostic is not None and not isinstance(self.diagnostic, str):
            raise ValueError("worker diagnostic must be text")
        if success and self.diagnostic is not None:
            raise ValueError("successful worker outcomes cannot retain diagnostics")


WorkerMessage: TypeAlias = ProgressEvent | WorkerOutcome
WorkerCallback: TypeAlias = Callable[[WorkerMessage], None]


class TaskStore(Protocol):
    """Durable task and event persistence required by a future TaskService."""

    def create_task(self, task: TaskRecord) -> TaskRecord: ...

    def get_task(self, task_id: str) -> TaskRecord | None: ...

    def list_tasks(self) -> list[TaskRecord]: ...

    def list_recent_tasks(self, limit: int) -> list[TaskRecord]: ...

    def update_task(self, task: TaskRecord) -> TaskRecord: ...

    def append_event(self, event: TaskEvent) -> None: ...

    def list_events(
        self,
        task_id: str,
        after_sequence: int | None = None,
    ) -> list[TaskEvent]: ...

    def complete_with_snapshot(
        self,
        task_id: str,
        state: Literal["completed", "partial"],
        snapshot: SnapshotRecord,
    ) -> TaskRecord: ...

    def upsert_snapshot(self, snapshot: SnapshotRecord) -> SnapshotRecord: ...

    def mark_active_tasks_interrupted(self, now: datetime) -> list[str]: ...


class Workspace(Protocol):
    """Own controlled staging, report, and publication boundaries for a task."""

    def task_staging(self, task_id: str) -> Path: ...

    def report_request_for(self, task: TaskRecord) -> ReportRequest: ...

    def manifest_for(
        self,
        task: TaskRecord,
        result: ReportResult,
        staging_dir: Path,
    ) -> Mapping[str, object]: ...

    def publish_snapshot(
        self,
        task_id: str,
        staging_dir: Path,
        manifest: Mapping[str, object],
    ) -> SnapshotRecord: ...

    def discard_staging(self, task_id: str) -> None: ...


class Worker(Protocol):
    """Run at most one desktop report worker at a time."""

    def start(self, task: TaskRecord, callback: WorkerCallback) -> None: ...

    def cancel(self, task_id: str) -> None: ...

    def close(self) -> None: ...


class CredentialStore(Protocol):
    """Provide an optional credential only inside a controlled runtime."""

    def github_token(self) -> str | None: ...

    def token_configured(self) -> bool: ...
