from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import datetime, timezone
from inspect import signature
from multiprocessing import Event, get_context
from pathlib import Path
from threading import Event as ThreadEvent
from threading import Lock, Thread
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
from repobrief.application.desktop.tasks import (
    ActiveTaskError,
    PreflightError,
    TaskService,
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


class FailingBackend:
    def collect(self, request: ReportRequest) -> Path:
        del request
        raise RuntimeError(
            "GitHub request failed token=ghp_super_secret at /Users/jpam/private.json"
        )

    def analyze(self, request: ReportRequest, selection: Path) -> ReportResult:
        raise AssertionError("collection failure must not continue to analysis")


class FailingBackendFactory:
    def __call__(self) -> FailingBackend:
        return FailingBackend()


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


def test_worker_reports_a_sanitized_failure_reason(tmp_path: Path) -> None:
    worker = DesktopWorker(
        backend_factory=FailingBackendFactory(),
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
    outcome = next(
        message for message in received if isinstance(message, WorkerOutcome)
    )
    assert outcome.status == "failed"
    assert outcome.diagnostic is not None
    assert outcome.diagnostic.startswith("GitHub request failed")
    assert "ghp_super_secret" not in outcome.diagnostic
    assert "/Users/jpam" not in outcome.diagnostic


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


class ServiceWorkspace:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.discarded: list[str] = []
        self.published: list[str] = []

    def task_staging(self, task_id: str) -> Path:
        staging = self.root / "staging" / task_id
        staging.mkdir(parents=True, exist_ok=True)
        return staging

    def report_request_for(self, task: TaskRecord) -> ReportRequest:
        staging = self.task_staging(task.id)
        return ReportRequest(
            repository=task.request.repository,
            requested_from=task.request.requested_from,
            requested_to_exclusive=task.request.requested_to_exclusive,
            data_dir=staging / "raw",
            processed_dir=staging / "processed",
            output_dir=staging / "output",
            branch=task.request.branch,
            max_pages=task.request.max_pages,
        )

    def manifest_for(
        self, task: TaskRecord, result: ReportResult, staging_dir: Path
    ) -> dict[str, object]:
        return {"task_id": task.id, "files": []}

    def publish_snapshot(
        self, task_id: str, staging_dir: Path, manifest: dict[str, object]
    ) -> SnapshotRecord:
        self.published.append(task_id)
        return SnapshotRecord(
            task_id=task_id,
            verified=True,
            created_at=datetime.now(timezone.utc),
        )

    def discard_staging(self, task_id: str) -> None:
        self.discarded.append(task_id)


class ServiceWorker:
    def __init__(self) -> None:
        self.callbacks: dict[str, object] = {}
        self.cancelled: list[str] = []
        self.close_calls = 0

    def start(self, task: TaskRecord, callback: object) -> None:
        self.callbacks[task.id] = callback

    def cancel(self, task_id: str) -> None:
        self.cancelled.append(task_id)

    def close(self) -> None:
        self.close_calls += 1

    def emit(self, task_id: str, message: ProgressEvent | WorkerOutcome) -> None:
        self.callbacks[task_id](message)  # type: ignore[operator]


class ServiceCredentials:
    def __init__(self, token: str | None = None) -> None:
        self.token = token
        self.token_configured_calls = 0
        self.github_token_calls = 0

    def github_token(self) -> str | None:
        self.github_token_calls += 1
        raise AssertionError("TaskService must not read the GitHub token")

    def token_configured(self) -> bool:
        self.token_configured_calls += 1
        return self.token is not None


class RecordingPreflightObserver:
    def __init__(self) -> None:
        self.records: list[object] = []

    def __call__(self, preflight: object) -> None:
        self.records.append(preflight)


class FailingPublishWorkspace(ServiceWorkspace):
    def publish_snapshot(
        self, task_id: str, staging_dir: Path, manifest: dict[str, object]
    ) -> SnapshotRecord:
        self.published.append(task_id)
        raise RuntimeError("publish failed")


class RetryableDiscardWorkspace(ServiceWorkspace):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.discard_attempts = 0

    def discard_staging(self, task_id: str) -> None:
        self.discard_attempts += 1
        self.discarded.append(task_id)
        if self.discard_attempts == 1:
            raise OSError("temporary cleanup failure")


class RacingStore(SqliteTaskStore):
    def create_task(self, record: TaskRecord) -> TaskRecord:
        raise sqlite3.IntegrityError(
            "UNIQUE constraint failed: index 'one_active_task'"
        )


class IOErrorStore(SqliteTaskStore):
    def create_task(self, record: TaskRecord) -> TaskRecord:
        raise OSError("database write failed")


class EventFailingStore(SqliteTaskStore):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.fail_event_writes = False

    def append_event(self, event: TaskEvent) -> None:
        if self.fail_event_writes:
            raise OSError("event journal unavailable")
        super().append_event(event)


def service_request(repository: str = "example/project") -> TaskRequest:
    return TaskRequest.from_input(
        repository,
        from_date="2025-01-01",
        to_date="2025-12-31",
    )


def service_result(workspace: ServiceWorkspace, task_id: str) -> WorkerOutcome:
    staging = workspace.task_staging(task_id)
    report = staging / "output" / "report.md"
    processed = staging / "processed"
    selection = staging / "raw" / "selection.json"
    result = ReportResult(
        report_path=report,
        processed_dir=processed,
        selection_path=selection,
        status="complete",
        data_source="api",
        collected_at="2026-01-01T00:00:00Z",
        datasets=(DatasetSummary("commits", "complete"),),
    )
    return WorkerOutcome(
        "completed",
        result=result,
        staging_dir=staging,
        manifest={"task_id": task_id, "files": []},
    )


def make_service(
    tmp_path: Path,
    *,
    workspace: ServiceWorkspace | None = None,
    store: SqliteTaskStore | None = None,
    credentials: ServiceCredentials | None = None,
    preflight_observer: object | None = None,
    network_probe: object | None = None,
    rate_limit_probe: object | None = None,
) -> tuple[TaskService, SqliteTaskStore, ServiceWorker, ServiceWorkspace]:
    store = store or SqliteTaskStore(tmp_path / "index.sqlite3")
    worker = ServiceWorker()
    workspace = workspace or ServiceWorkspace(tmp_path / "workspace")
    credentials = credentials or ServiceCredentials()
    service = TaskService(
        store=store,
        workspace=workspace,
        worker=worker,
        credentials=credentials,
        free_space=lambda: 123456,
        preflight_observer=preflight_observer,
        network_probe=network_probe,
        rate_limit_probe=rate_limit_probe,
        now=lambda: datetime(2026, 9, 8, tzinfo=timezone.utc),
    )
    return service, store, worker, workspace


def test_list_recent_returns_persisted_tasks_without_starting_worker(
    tmp_path: Path,
) -> None:
    service, store, worker, _ = make_service(tmp_path)
    records = [replace(task(), state="completed") for _ in range(2)]
    for record in records:
        store.create_task(record)

    recent = service.list_recent(50)

    assert {record.id for record in recent} == {record.id for record in records}
    assert len(recent) == 2
    assert worker.callbacks == {}


def test_task_service_rejects_second_active_task_and_records_preflight(
    tmp_path: Path,
) -> None:
    service, _, _, _ = make_service(tmp_path)

    first = service.submit(service_request())

    with pytest.raises(ActiveTaskError):
        service.submit(service_request("other/project"))

    assert first.preflight.free_bytes == 123456
    assert first.preflight.recommended_max_pages == 100
    assert first.state == "running"


def test_task_service_cancel_does_not_hold_service_lock_during_worker_callback(
    tmp_path: Path,
) -> None:
    service, _, worker, workspace = make_service(tmp_path)
    service._lock = Lock()  # type: ignore[assignment]
    record = service.submit(service_request())
    callback = worker.callbacks[record.id]

    def cancel_with_sync_callback(task_id: str) -> None:
        callback(ProgressEvent("collecting", task_id))  # type: ignore[operator]
        worker.cancelled.append(task_id)

    worker.cancel = cancel_with_sync_callback  # type: ignore[method-assign]
    result: list[TaskRecord | None] = []
    thread = Thread(
        target=lambda: result.append(service.cancel(record.id)), daemon=True
    )

    thread.start()
    thread.join(timeout=2)

    assert not thread.is_alive()
    assert result[0] is not None
    assert result[0].state == "cancelled"
    assert service.get(record.id).state == "cancelled"
    assert worker.cancelled == [record.id]
    assert workspace.discarded == [record.id]


def test_task_service_records_injected_preflight_observations_without_token(
    tmp_path: Path,
) -> None:
    credentials = ServiceCredentials("ghp_secret-token")
    observer = RecordingPreflightObserver()
    service, _, _, _ = make_service(
        tmp_path,
        credentials=credentials,
        preflight_observer=observer,
        network_probe=lambda: "online",
        rate_limit_probe=lambda: "remaining:4999",
    )

    record = service.submit(service_request())

    assert record.preflight.free_bytes == 123456
    assert record.preflight.network_status == "online"
    assert record.preflight.rate_limit_status == "remaining:4999"
    assert observer.records == [record.preflight]
    assert credentials.token_configured_calls == 1
    assert credentials.github_token_calls == 0
    assert "ghp_secret-token" not in repr(record)


@pytest.mark.parametrize(
    "probe_value",
    [
        "Authorization: Bearer ghp_secret-token",
        "token=secret-token",
        "Basic dXNlcjpwYXNz",
        "Cookie: session=secret-cookie",
        "api_key=secret-api-key",
        "/Users/meilingluo/private/repo",
        "host=meilingluo laptop serial=ABC123",
        object(),
    ],
)
def test_task_service_sanitizes_all_probe_output_before_exposing_preflight(
    tmp_path: Path,
    probe_value: object,
) -> None:
    observer = RecordingPreflightObserver()
    service, store, _, _ = make_service(
        tmp_path,
        preflight_observer=observer,
        network_probe=lambda: probe_value,
        rate_limit_probe=lambda: probe_value,
    )

    record = service.submit(service_request())
    validating = next(
        event for event in store.list_events(record.id) if event.phase == "validating"
    )

    assert record.preflight.network_status == "unknown"
    assert record.preflight.rate_limit_status == "unknown"
    assert observer.records == [record.preflight]
    assert json.loads(validating.message or "null")["network"] == "unknown"
    assert json.loads(validating.message or "null")["rate_limit"] == "unknown"
    if isinstance(probe_value, str):
        assert probe_value not in (validating.message or "")
    assert "secret" not in repr(record)


def test_task_service_restores_persisted_preflight_without_reading_token(
    tmp_path: Path,
) -> None:
    credentials = ServiceCredentials("ghp_secret-token")
    service, store, _, _ = make_service(
        tmp_path,
        credentials=credentials,
        network_probe=lambda: "online",
        rate_limit_probe=lambda: "remaining:4999",
    )

    created = service.submit(service_request())
    validating = next(
        event for event in store.list_events(created.id) if event.phase == "validating"
    )
    persisted = json.loads(validating.message or "null")
    restarted, _, _, _ = make_service(tmp_path, store=store, credentials=credentials)

    restored = restarted.get(created.id)

    assert persisted == {
        "free_bytes": 123456,
        "network": "online",
        "rate_limit": "remaining:4999",
        "recommended_max_pages": 100,
    }
    assert "ghp_secret-token" not in (validating.message or "")
    assert credentials.github_token_calls == 0
    assert restored is not None
    assert restored.preflight.free_bytes == 123456
    assert restored.preflight.network_status == "online"
    assert restored.preflight.rate_limit_status == "remaining:4999"
    assert restored.preflight.recommended_max_pages == 100


@pytest.mark.parametrize("network_status", ["offline", "unavailable"])
def test_task_service_rejects_explicitly_unavailable_network_before_starting(
    tmp_path: Path,
    network_status: str,
) -> None:
    service, store, worker, _ = make_service(
        tmp_path,
        network_probe=lambda: network_status,
    )

    with pytest.raises(PreflightError, match="network"):
        service.submit(service_request())

    assert store.list_tasks() == []
    assert worker.callbacks == {}


def test_task_service_keeps_unrecognized_network_status_honestly_unknown(
    tmp_path: Path,
) -> None:
    service, _, _, _ = make_service(
        tmp_path,
        network_probe=lambda: "not-a-probe-status",
    )

    record = service.submit(service_request())

    assert record.state == "running"
    assert record.preflight.network_status == "unknown"


def test_task_service_preserves_staging_when_snapshot_publish_fails(
    tmp_path: Path,
) -> None:
    workspace = FailingPublishWorkspace(tmp_path / "workspace")
    service, _, worker, _ = make_service(tmp_path, workspace=workspace)
    record = service.submit(service_request())

    worker.emit(record.id, service_result(workspace, record.id))

    assert service.get(record.id).state == "failed"
    assert workspace.published == [record.id]
    assert workspace.discarded == []


def test_task_service_does_not_cleanup_a_late_success_after_publish(
    tmp_path: Path,
) -> None:
    workspace = ServiceWorkspace(tmp_path / "workspace")
    service, _, worker, _ = make_service(tmp_path, workspace=workspace)
    record = service.submit(service_request())
    outcome = service_result(workspace, record.id)

    worker.emit(record.id, outcome)
    worker.emit(record.id, outcome)

    assert service.get(record.id).state == "completed"
    assert workspace.discarded == []


def test_task_service_retries_cleanup_for_a_duplicate_terminal_outcome(
    tmp_path: Path,
) -> None:
    workspace = RetryableDiscardWorkspace(tmp_path / "workspace")
    service, _, worker, _ = make_service(tmp_path, workspace=workspace)
    record = service.submit(service_request())

    worker.emit(record.id, WorkerOutcome("failed"))
    worker.emit(record.id, WorkerOutcome("failed"))

    assert workspace.discard_attempts == 2
    assert workspace.discarded == [record.id, record.id]


def test_task_service_honors_cancellation_requested_before_publish_commit(
    tmp_path: Path,
) -> None:
    service, _, worker, workspace = make_service(tmp_path)
    record = service.submit(service_request())
    outcome = service_result(workspace, record.id)
    commit_check_entered = ThreadEvent()
    allow_commit_check = ThreadEvent()
    original_check = service._is_cancel_requested

    def paused_check(task_id: str) -> bool:
        commit_check_entered.set()
        allow_commit_check.wait(timeout=5)
        return original_check(task_id)

    service._is_cancel_requested = paused_check  # type: ignore[method-assign]
    publish_thread = ThreadEvent()

    def publish() -> None:
        worker.emit(record.id, outcome)
        publish_thread.set()

    publisher = Thread(target=publish)
    publisher.start()
    assert commit_check_entered.wait(timeout=5)

    cancel_thread = Thread(target=lambda: service.cancel(record.id))
    cancel_thread.start()
    deadline = monotonic() + 5
    while monotonic() < deadline:
        with service._cancellation_lock:
            if record.id in service._cancel_requested:
                break
        sleep(0.01)
    else:
        pytest.fail("cancellation request was not registered before commit check")
    allow_commit_check.set()

    publisher.join(timeout=5)
    cancel_thread.join(timeout=5)

    assert publish_thread.is_set()
    assert service.get(record.id).state == "cancelled"
    assert workspace.published == []


def test_task_service_cancellation_before_publish_does_not_hold_lock_during_cancel(
    tmp_path: Path,
) -> None:
    service, _, worker, workspace = make_service(tmp_path)
    service._lock = Lock()  # type: ignore[assignment]
    record = service.submit(service_request())
    callback = worker.callbacks[record.id]
    outcome = service_result(workspace, record.id)

    def cancel_with_sync_callback(task_id: str) -> None:
        callback(ProgressEvent("collecting", task_id))  # type: ignore[operator]
        worker.cancelled.append(task_id)

    worker.cancel = cancel_with_sync_callback  # type: ignore[method-assign]
    with service._cancellation_lock:
        service._cancel_requested.add(record.id)

    publish_thread = Thread(
        target=lambda: worker.emit(record.id, outcome),
        daemon=True,
    )
    publish_thread.start()
    publish_thread.join(timeout=2)

    assert not publish_thread.is_alive()
    assert service.get(record.id).state == "cancelled"
    assert workspace.published == []
    assert workspace.discarded == [record.id]
    assert worker.cancelled == [record.id]


def test_task_service_maps_cross_store_active_slot_race_to_active_task_error(
    tmp_path: Path,
) -> None:
    store = RacingStore(tmp_path / "index.sqlite3")
    service, _, _, _ = make_service(tmp_path, store=store)

    with pytest.raises(ActiveTaskError):
        service.submit(service_request())


def test_task_service_reraises_unrelated_task_store_errors(tmp_path: Path) -> None:
    store = IOErrorStore(tmp_path / "index.sqlite3")
    service, _, _, _ = make_service(tmp_path, store=store)

    with pytest.raises(OSError, match="database write failed"):
        service.submit(service_request())


def test_task_service_completes_publish_when_event_writes_fail(tmp_path: Path) -> None:
    store = EventFailingStore(tmp_path / "index.sqlite3")
    service, _, worker, workspace = make_service(tmp_path, store=store)
    record = service.submit(service_request())
    store.fail_event_writes = True

    worker.emit(record.id, service_result(workspace, record.id))

    assert service.get(record.id).state == "completed"
    assert workspace.published == [record.id]
    assert workspace.discarded == []


def test_task_service_cancels_and_cleans_up_when_event_writes_fail(
    tmp_path: Path,
) -> None:
    store = EventFailingStore(tmp_path / "index.sqlite3")
    service, _, worker, workspace = make_service(tmp_path, store=store)
    record = service.submit(service_request())
    store.fail_event_writes = True

    cancelled = service.cancel(record.id)

    assert cancelled is not None
    assert cancelled.state == "cancelled"
    assert service.get(record.id).state == "cancelled"
    assert worker.cancelled == [record.id]
    assert workspace.discarded == [record.id]


def test_task_service_publishes_completed_outcome_and_replays_events(
    tmp_path: Path,
) -> None:
    service, store, worker, workspace = make_service(tmp_path)
    task = service.submit(service_request())

    worker.emit(task.id, ProgressEvent("collecting", task.request.repository))
    worker.emit(task.id, ProgressEvent("analyzing", task.request.repository))
    worker.emit(task.id, service_result(workspace, task.id))

    finished = service.get(task.id)
    events = service.list_events(task.id, after_sequence=None)

    assert finished.state == "completed"
    assert finished.snapshot_id is not None
    assert workspace.published == [task.id]
    assert workspace.discarded == []
    assert [event.phase for event in events] == [
        "validating",
        "running",
        "collecting",
        "analyzing",
        "publishing",
        "completed",
    ]
    assert (
        service.list_events(task.id, after_sequence=events[2].cursor)[0].id
        == events[3].id
    )
    assert store.list_snapshots(task.id)[0].id == finished.snapshot_id


def test_task_service_cancellation_cannot_publish_late_success(
    tmp_path: Path,
) -> None:
    service, _, worker, workspace = make_service(tmp_path)
    task = service.submit(service_request())

    cancelled = service.cancel(task.id)
    worker.emit(task.id, service_result(workspace, task.id))

    assert cancelled.state == "cancelled"
    assert service.get(task.id).state == "cancelled"
    assert service.get(task.id).snapshot_id is None
    assert workspace.published == []
    assert workspace.discarded == [task.id, task.id]
    assert worker.cancelled == [task.id]


def test_task_service_failure_discards_staging_and_keeps_terminal_fact(
    tmp_path: Path,
) -> None:
    service, _, worker, workspace = make_service(tmp_path)
    task = service.submit(service_request())

    worker.emit(task.id, WorkerOutcome("failed"))

    assert service.get(task.id).state == "failed"
    assert service.get(task.id).snapshot_id is None
    assert workspace.published == []
    assert workspace.discarded == [task.id]


def test_task_service_recover_startup_interrupts_and_discards_active_staging(
    tmp_path: Path,
) -> None:
    service, store, _, workspace = make_service(tmp_path)
    task = service.submit(service_request())

    recovered = service.recover_startup()

    assert recovered == [task.id]
    assert store.get_task(task.id).state == "interrupted"
    assert workspace.discarded == [task.id]
    assert service.list_events(task.id)[-1].phase == "interrupted"


def test_task_service_shutdown_cancels_active_task_and_closes_worker(
    tmp_path: Path,
) -> None:
    service, store, worker, workspace = make_service(tmp_path)
    task = service.submit(service_request())

    service.shutdown()

    assert store.get_task(task.id).state == "cancelled"
    assert worker.cancelled == [task.id]
    assert worker.close_calls == 1
    assert workspace.discarded == [task.id]
