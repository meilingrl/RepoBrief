from __future__ import annotations

from datetime import datetime, timezone
from inspect import signature
from multiprocessing import Event, get_context
from pathlib import Path
from threading import Event as ThreadEvent
from time import monotonic, sleep

import pytest

from repobrief.adapters.desktop.sqlite_store import SqliteTaskStore
from repobrief.adapters.desktop.worker import (
    DesktopWorker,
    WorkerAlreadyRunningError,
)
from repobrief.application.desktop.models import (
    SnapshotRecord,
    TaskEvent,
    TaskRecord,
    TaskRequest,
)
from repobrief.application.desktop.ports import (
    ProgressEvent,
    TaskStore,
    WorkerOutcome,
)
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


def _wait_for_release(release: Event) -> None:
    release.wait(timeout=10)


class LingerAfterResultBackend(CompleteBackend):
    """Leave a real descendant alive after the terminal message is queued."""

    def __init__(self, started: Event, release: Event) -> None:
        super().__init__()
        self.started = started
        self.release = release

    def analyze(self, request: ReportRequest, selection: Path) -> ReportResult:
        descendant = get_context("spawn").Process(
            target=_wait_for_release,
            args=(self.release,),
        )
        descendant.start()
        self.started.set()
        return super().analyze(request, selection)


class LingerAfterResultBackendFactory:
    def __init__(self, started: Event, release: Event) -> None:
        self.started = started
        self.release = release

    def __call__(self) -> LingerAfterResultBackend:
        return LingerAfterResultBackend(self.started, self.release)


class ControlledWorkspace:
    def __init__(self, root: Path) -> None:
        self.root = root

    def task_staging(self, task_id: str) -> Path:
        return self.root / "staging" / task_id

    def report_request_for(self, task: TaskRecord) -> ReportRequest:
        staging = self.task_staging(task.id)
        return ReportRequest(
            repository=task.request.repository,
            requested_from=task.request.requested_from,
            requested_to_exclusive=task.request.requested_to_exclusive,
            data_dir=staging / "data",
            output_dir=staging / "output",
            branch=task.request.branch,
            max_pages=task.request.max_pages,
        )

    def manifest_for(
        self,
        task: TaskRecord,
        result: ReportResult,
        staging: Path,
    ) -> dict[str, object]:
        assert staging == self.task_staging(task.id)
        assert result.report_path == staging / "output" / "report.md"
        return {
            "task_id": task.id,
            "files": [{"path": "output/report.md"}],
        }


class ParentOnlyWorkspace(ControlledWorkspace):
    """Fails if a spawned child attempts to serialize parent workspace state."""

    def __getstate__(self) -> object:
        raise AssertionError("workspace must remain in the parent process")


class FailingManifestWorkspace(ParentOnlyWorkspace):
    def manifest_for(
        self,
        task: TaskRecord,
        result: ReportResult,
        staging: Path,
    ) -> dict[str, object]:
        raise RuntimeError("manifest verification failed")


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


def test_successful_worker_outcome_keeps_controlled_result_and_handoff(
    tmp_path: Path,
) -> None:
    workspace = ControlledWorkspace(tmp_path)
    worker = DesktopWorker(
        backend_factory=CompleteBackendFactory(),
        workspace=workspace,
        context=get_context("spawn"),
    )
    received: list[ProgressEvent | WorkerOutcome] = []
    terminal = ThreadEvent()
    record = task()

    def on_message(message: ProgressEvent | WorkerOutcome) -> None:
        received.append(message)
        if isinstance(message, WorkerOutcome):
            terminal.set()

    worker.start(record, on_message)

    assert terminal.wait(timeout=10)
    outcome = next(
        message for message in received if isinstance(message, WorkerOutcome)
    )
    staging = workspace.task_staging(record.id)

    assert outcome.status == "completed"
    assert outcome.result == ReportResult(
        report_path=staging / "output" / "report.md",
        processed_dir=staging / "data" / "processed",
        selection_path=staging / "data" / "selection.json",
        status="complete",
        data_source="api",
        collected_at="2026-01-01T00:00:00Z",
        datasets=(DatasetSummary("commits", "complete"),),
    )
    assert outcome.staging_dir == staging
    assert outcome.manifest == {
        "task_id": record.id,
        "files": [{"path": "output/report.md"}],
    }
    assert all(
        message.selection_path is None
        for message in received
        if isinstance(message, ProgressEvent)
    )


def test_worker_keeps_workspace_in_parent_and_forwards_private_handoff(
    tmp_path: Path,
) -> None:
    workspace = ParentOnlyWorkspace(tmp_path)
    worker = DesktopWorker(
        backend_factory=CompleteBackendFactory(),
        workspace=workspace,
        context=get_context("spawn"),
    )
    received: list[ProgressEvent | WorkerOutcome] = []
    terminal = ThreadEvent()
    record = task()

    def on_message(message: ProgressEvent | WorkerOutcome) -> None:
        received.append(message)
        if isinstance(message, WorkerOutcome):
            terminal.set()

    worker.start(record, on_message)

    assert terminal.wait(timeout=10)
    outcome = next(
        message for message in received if isinstance(message, WorkerOutcome)
    )
    assert outcome.status == "completed"
    assert outcome.staging_dir == workspace.task_staging(record.id)
    assert outcome.manifest == {
        "task_id": record.id,
        "files": [{"path": "output/report.md"}],
    }
    assert all(
        message.selection_path is None
        for message in received
        if isinstance(message, ProgressEvent)
    )


def test_task_store_protocol_matches_task4_sqlite_store(tmp_path: Path) -> None:
    store = SqliteTaskStore(tmp_path / "index.sqlite3")
    record = task()
    event = TaskEvent(
        task_id=record.id,
        phase="collecting",
        occurred_at=record.updated_at,
    )
    snapshot = SnapshotRecord(
        task_id=record.id,
        verified=True,
        created_at=record.updated_at,
    )
    list_events_parameters = tuple(signature(TaskStore.list_events).parameters.values())
    complete_parameters = tuple(
        signature(TaskStore.complete_with_snapshot).parameters.values()
    )

    assert store.create_task(record) == record
    assert store.get_task(record.id) == record
    assert store.list_tasks() == [record]
    assert store.update_task(record) == record
    assert store.append_event(event) is None
    assert [parameter.name for parameter in list_events_parameters] == [
        "self",
        "task_id",
        "after_sequence",
    ]
    assert list_events_parameters[-1].default is None
    assert [item.id for item in store.list_events(record.id, after_sequence=None)] == [
        event.id
    ]
    assert store.upsert_snapshot(snapshot) == snapshot
    assert [parameter.name for parameter in complete_parameters] == [
        "self",
        "task_id",
        "state",
        "snapshot",
    ]
    assert (
        store.complete_with_snapshot(record.id, "completed", snapshot).state
        == "completed"
    )
    assert store.mark_active_tasks_interrupted(record.updated_at) == []


def test_worker_safely_reports_a_parent_manifest_failure(tmp_path: Path) -> None:
    worker = DesktopWorker(
        backend_factory=CompleteBackendFactory(),
        workspace=FailingManifestWorkspace(tmp_path),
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
    assert [
        message.phase for message in received if isinstance(message, ProgressEvent)
    ] == ["collecting", "collected", "analyzing", "completed"]
    assert [
        message.status for message in received if isinstance(message, WorkerOutcome)
    ] == ["failed"]


def test_worker_keeps_active_slot_until_terminal_child_is_joined(
    tmp_path: Path,
) -> None:
    context = get_context("spawn")
    descendant_started = context.Event()
    descendant_release = context.Event()
    worker = DesktopWorker(
        backend_factory=LingerAfterResultBackendFactory(
            descendant_started,
            descendant_release,
        ),
        workspace=ControlledWorkspace(tmp_path),
        context=context,
    )
    first_terminal = ThreadEvent()
    second_terminal = ThreadEvent()
    first = task()
    second = task()
    second_started_early = False

    worker.start(
        first,
        lambda message: (
            first_terminal.set() if isinstance(message, WorkerOutcome) else None
        ),
    )

    assert descendant_started.wait(timeout=10)
    try:
        deadline = monotonic() + 2
        while monotonic() < deadline:
            try:
                worker.start(
                    second,
                    lambda message: (
                        second_terminal.set()
                        if isinstance(message, WorkerOutcome)
                        else None
                    ),
                )
            except WorkerAlreadyRunningError:
                sleep(0.01)
            else:
                second_started_early = True
                break
    finally:
        descendant_release.set()

    assert first_terminal.wait(timeout=10)
    if second_started_early:
        assert second_terminal.wait(timeout=10)
    assert not second_started_early

    worker.start(
        second,
        lambda message: (
            second_terminal.set() if isinstance(message, WorkerOutcome) else None
        ),
    )
    assert second_terminal.wait(timeout=10)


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
