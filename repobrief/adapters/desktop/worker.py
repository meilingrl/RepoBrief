"""Dedicated child-process adapter for one cancellable report execution."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from multiprocessing import get_context
from multiprocessing.context import BaseContext
from multiprocessing.process import BaseProcess
from multiprocessing.queues import Queue
from queue import Empty
from threading import RLock, Thread
from typing import Any

from repobrief.application.desktop.models import TaskRecord
from repobrief.application.desktop.ports import (
    WorkerCallback,
    WorkerMessage,
    WorkerOutcome,
    Workspace,
)
from repobrief.application.models import ProgressEvent
from repobrief.application.report import ReportBackend, ReportCancelled, ReportService


class WorkerAlreadyRunningError(RuntimeError):
    """Raised when a second desktop worker is requested while one is active."""


@dataclass
class _ActiveWorker:
    task_id: str
    process: BaseProcess
    cancelled: Any
    messages: Queue[WorkerMessage]
    cancellation_requested: bool = False


def _run_report_process(
    task: TaskRecord,
    backend_factory: Callable[[], ReportBackend],
    workspace: Workspace,
    cancelled: Any,
    messages: Queue[WorkerMessage],
) -> None:
    """Run the synchronous use case and exchange only safe typed messages."""

    def forward(event: ProgressEvent) -> None:
        messages.put(ProgressEvent(event.phase, event.repository))

    try:
        staging_dir = workspace.task_staging(task.id)
        result = ReportService(backend_factory()).run(
            workspace.report_request_for(task),
            on_progress=forward,
            is_cancelled=cancelled.is_set,
        )
    except ReportCancelled:
        messages.put(WorkerOutcome("cancelled"))
    except Exception:  # noqa: BLE001 - process failures become a safe terminal fact.
        messages.put(WorkerOutcome("failed"))
    else:
        if cancelled.is_set():
            messages.put(WorkerOutcome("cancelled"))
        elif result.status == "complete":
            messages.put(
                WorkerOutcome(
                    "completed",
                    result=result,
                    staging_dir=staging_dir,
                    manifest=workspace.manifest_for(task, result, staging_dir),
                )
            )
        elif result.status == "partial":
            messages.put(
                WorkerOutcome(
                    "partial",
                    result=result,
                    staging_dir=staging_dir,
                    manifest=workspace.manifest_for(task, result, staging_dir),
                )
            )
        else:
            messages.put(WorkerOutcome("failed"))


class DesktopWorker:
    """Own one child process and cooperate with ReportService phase boundaries."""

    def __init__(
        self,
        *,
        backend_factory: Callable[[], ReportBackend],
        workspace: Workspace,
        context: BaseContext | None = None,
    ) -> None:
        self._backend_factory = backend_factory
        self._workspace = workspace
        self._context = context or get_context()
        self._lock = RLock()
        self._active: _ActiveWorker | None = None

    def start(self, task: TaskRecord, callback: WorkerCallback) -> None:
        """Start a report process or reject the request while another is active."""

        with self._lock:
            if self._active is not None:
                raise WorkerAlreadyRunningError("a desktop worker is already active")
            cancelled = self._context.Event()
            messages: Queue[WorkerMessage] = self._context.Queue()
            process = self._context.Process(
                target=_run_report_process,
                args=(
                    task,
                    self._backend_factory,
                    self._workspace,
                    cancelled,
                    messages,
                ),
            )
            active = _ActiveWorker(task.id, process, cancelled, messages)
            self._active = active
            try:
                process.start()
            except BaseException:
                self._active = None
                raise
            Thread(
                target=self._forward_messages,
                args=(active, callback),
                daemon=True,
            ).start()

    def cancel(self, task_id: str) -> None:
        """Request cooperative cancellation for the matching active task."""

        with self._lock:
            active = self._active
            if active is None or active.task_id != task_id:
                return
            active.cancellation_requested = True
            active.cancelled.set()

    def _forward_messages(
        self, active: _ActiveWorker, callback: WorkerCallback
    ) -> None:
        while True:
            try:
                message = active.messages.get(timeout=0.05)
            except Empty:
                if active.process.is_alive():
                    continue
                self._finish(active, callback, WorkerOutcome("failed"))
                return

            if isinstance(message, ProgressEvent):
                with self._lock:
                    if self._active is not active or active.cancellation_requested:
                        continue
                    self._notify(callback, message)
                continue

            self._finish(active, callback, message)
            return

    def _finish(
        self,
        active: _ActiveWorker,
        callback: WorkerCallback,
        outcome: WorkerOutcome,
    ) -> None:
        with self._lock:
            if self._active is not active:
                return
        active.process.join()
        with self._lock:
            if self._active is not active:
                return
            if active.cancellation_requested:
                outcome = WorkerOutcome("cancelled")
            self._active = None
        self._notify(callback, outcome)

    @staticmethod
    def _notify(callback: WorkerCallback, message: WorkerMessage) -> None:
        try:
            callback(message)
        except Exception:  # noqa: BLE001 - callbacks cannot break worker cleanup.
            return
