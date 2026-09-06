from __future__ import annotations

from datetime import datetime, timezone
from multiprocessing import Event, get_context
from pathlib import Path
from threading import Event as ThreadEvent

import pytest

from repobrief.adapters.desktop.worker import (
    DesktopWorker,
    WorkerAlreadyRunningError,
)
from repobrief.application.desktop.models import TaskRecord, TaskRequest
from repobrief.application.desktop.ports import ProgressEvent, WorkerOutcome
from repobrief.application.models import DatasetSummary, ReportRequest, ReportResult
from repobrief.application.report import ReportCancelled, ReportService


class BlockingBackend:
    """Stops during analysis so the parent can cancel before completion."""

    def __init__(self, release: Event) -> None:
        self.release = release

    def collect(self, request: ReportRequest) -> Path:
        return request.data_dir / "selection.json"

    def analyze(self, request: ReportRequest, selection: Path) -> ReportResult:
        self.release.wait(timeout=5)
        return ReportResult(
            report_path=request.output_dir / "report.md",
            processed_dir=request.processed_dir,
            selection_path=selection,
            status="complete",
            data_source="api",
            collected_at="2026-01-01T00:00:00Z",
            datasets=(DatasetSummary("commits", "complete"),),
        )


class BlockingBackendFactory:
    def __init__(self, release: Event) -> None:
        self.release = release

    def __call__(self) -> BlockingBackend:
        return BlockingBackend(self.release)


class CompleteBackend:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def collect(self, request: ReportRequest) -> Path:
        self.calls.append("collect")
        return request.data_dir / "selection.json"

    def analyze(self, request: ReportRequest, selection: Path) -> ReportResult:
        self.calls.append("analyze")
        return ReportResult(
            report_path=request.output_dir / "report.md",
            processed_dir=request.processed_dir,
            selection_path=selection,
            status="complete",
            data_source="api",
            collected_at="2026-01-01T00:00:00Z",
            datasets=(DatasetSummary("commits", "complete"),),
        )


class CompleteBackendFactory:
    def __call__(self) -> CompleteBackend:
        return CompleteBackend()


class ControlledWorkspace:
    def __init__(self, root: Path) -> None:
        self.root = root

    def report_request_for(self, task: TaskRecord) -> ReportRequest:
        return ReportRequest(
            repository=task.request.repository,
            requested_from=task.request.requested_from,
            requested_to_exclusive=task.request.requested_to_exclusive,
            data_dir=self.root / "data",
            output_dir=self.root / "output",
            branch=task.request.branch,
            max_pages=task.request.max_pages,
        )


def task() -> TaskRecord:
    request = TaskRequest.from_input(
        "example/project", from_date="2025-01-01", to_date="2025-12-31"
    )
    now = datetime(2026, 9, 7, tzinfo=timezone.utc)
    return TaskRecord(request=request, state="running", created_at=now, updated_at=now)


def test_cancellation_at_worker_boundary_never_reports_completed(
    tmp_path: Path,
) -> None:
    context = get_context("spawn")
    release = context.Event()
    worker = DesktopWorker(
        backend_factory=BlockingBackendFactory(release),
        workspace=ControlledWorkspace(tmp_path),
        context=context,
    )
    received: list[ProgressEvent | WorkerOutcome] = []
    terminal = ThreadEvent()
    record = task()

    def on_message(message: ProgressEvent | WorkerOutcome) -> None:
        received.append(message)
        if isinstance(message, ProgressEvent) and message.phase == "analyzing":
            worker.cancel(record.id)
            release.set()
        if isinstance(message, WorkerOutcome):
            terminal.set()

    worker.start(record, on_message)

    assert terminal.wait(timeout=10)
    assert [
        message.phase for message in received if isinstance(message, ProgressEvent)
    ] == ["collecting", "collected", "analyzing"]
    assert [
        message.status for message in received if isinstance(message, WorkerOutcome)
    ] == ["cancelled"]


def test_worker_rejects_a_second_active_process(tmp_path: Path) -> None:
    context = get_context("spawn")
    release = context.Event()
    worker = DesktopWorker(
        backend_factory=BlockingBackendFactory(release),
        workspace=ControlledWorkspace(tmp_path),
        context=context,
    )
    terminal = ThreadEvent()
    first = task()
    second = task()

    worker.start(
        first,
        lambda message: terminal.set() if isinstance(message, WorkerOutcome) else None,
    )

    with pytest.raises(WorkerAlreadyRunningError):
        worker.start(second, lambda message: None)

    worker.cancel(first.id)
    release.set()
    assert terminal.wait(timeout=10)


def test_worker_forwards_only_actual_report_phases_without_paths(
    tmp_path: Path,
) -> None:
    worker = DesktopWorker(
        backend_factory=CompleteBackendFactory(),
        workspace=ControlledWorkspace(tmp_path),
        context=get_context("spawn"),
    )
    received: list[ProgressEvent | WorkerOutcome] = []
    terminal = ThreadEvent()

    def on_message(message: ProgressEvent | WorkerOutcome) -> None:
        received.append(message)
        if isinstance(message, WorkerOutcome):
            terminal.set()

    worker.start(task(), on_message)

    assert terminal.wait(timeout=10)
    progress = [message for message in received if isinstance(message, ProgressEvent)]
    assert [message.phase for message in progress] == [
        "collecting",
        "collected",
        "analyzing",
        "completed",
    ]
    assert all(message.selection_path is None for message in progress)
    assert [
        message.status for message in received if isinstance(message, WorkerOutcome)
    ] == ["completed"]


def test_report_service_cancels_between_collection_and_analysis(tmp_path: Path) -> None:
    backend = CompleteBackend()
    events: list[ProgressEvent] = []
    cancelled = False

    def on_progress(event: ProgressEvent) -> None:
        nonlocal cancelled
        events.append(event)
        if event.phase == "collected":
            cancelled = True

    request = ReportRequest.from_input(
        "example/project",
        from_date="2025-01-01",
        to_date="2025-12-31",
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "output",
    )

    with pytest.raises(ReportCancelled):
        ReportService(backend).run(
            request,
            on_progress=on_progress,
            is_cancelled=lambda: cancelled,
        )

    assert [event.phase for event in events] == ["collecting", "collected"]
    assert backend.calls == ["collect"]
