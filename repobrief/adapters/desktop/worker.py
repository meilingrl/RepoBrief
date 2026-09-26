"""Dedicated child-process adapter for one cancellable report execution."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from multiprocessing import get_context
from multiprocessing.context import BaseContext
from multiprocessing.process import BaseProcess
from multiprocessing.queues import Queue
from pathlib import Path
from queue import Empty
from threading import RLock, Thread
from typing import Any, TypeAlias

from repobrief.application.desktop.diagnostics import safe_diagnostic
from repobrief.application.desktop.models import TaskRecord
from repobrief.application.desktop.ports import (
    WorkerCallback,
    WorkerMessage,
    WorkerOutcome,
    WorkerOutcomeStatus,
    Workspace,
)
from repobrief.application.models import ProgressEvent, ReportRequest, ReportResult
from repobrief.application.report import ReportBackend, ReportCancelled, ReportService


class WorkerAlreadyRunningError(RuntimeError):
    """Raised when a second desktop worker is requested while one is active."""


@dataclass(frozen=True)
class _ProcessOutcome:
    """Terminal result sent from the child without workspace capabilities."""

    status: WorkerOutcomeStatus
    result: ReportResult | None = None
    diagnostic: str | None = None

    def __post_init__(self) -> None:
        success = self.status in {"completed", "partial"}
        if success != (self.result is not None):
            raise ValueError("process outcome result must match terminal status")
        if self.diagnostic is not None and not isinstance(self.diagnostic, str):
            raise ValueError("process outcome diagnostic must be text")
        if success and self.diagnostic is not None:
            raise ValueError("successful process outcomes cannot retain diagnostics")


_ProcessMessage: TypeAlias = ProgressEvent | _ProcessOutcome


@dataclass
class _ActiveWorker:
    task: TaskRecord
    staging_dir: Path
    process: BaseProcess
    cancelled: Any
    messages: Queue[_ProcessMessage]
    cancellation_requested: bool = False


def _run_report_process(
    request: ReportRequest,
    backend_factory: Callable[[], ReportBackend],
    cancelled: Any,
    messages: Queue[_ProcessMessage],
) -> None:
    """Run the report with only picklable request and process-boundary values."""

    def forward(event: ProgressEvent) -> None:
        messages.put(ProgressEvent(event.phase, event.repository))

    try:
        result = ReportService(backend_factory()).run(
            request,
            on_progress=forward,
            is_cancelled=cancelled.is_set,
        )
    except ReportCancelled:
        messages.put(_ProcessOutcome("cancelled"))
    except Exception as error:  # noqa: BLE001 - process failures become safe facts.
        messages.put(_ProcessOutcome("failed", diagnostic=safe_diagnostic(str(error))))
    else:
        if cancelled.is_set():
            messages.put(_ProcessOutcome("cancelled"))
        elif result.status == "complete":
            messages.put(_ProcessOutcome("completed", result))
        elif result.status == "partial":
            messages.put(_ProcessOutcome("partial", result))
        else:
            messages.put(_ProcessOutcome("failed"))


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
            staging_dir = self._workspace.task_staging(task.id)
            request = self._workspace.report_request_for(task)
            cancelled = self._context.Event()
            messages: Queue[_ProcessMessage] = self._context.Queue()
            process = self._context.Process(
                target=_run_report_process,
                args=(
                    request,
                    self._backend_factory,
                    cancelled,
                    messages,
                ),
            )
            active = _ActiveWorker(task, staging_dir, process, cancelled, messages)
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
            if active is None or active.task.id != task_id:
                return
            active.cancellation_requested = True
            active.cancelled.set()

    def close(self) -> None:
        """Stop the active child before the desktop sidecar releases its workspace."""

        with self._lock:
            active = self._active
            if active is None:
                return
            active.cancellation_requested = True
            active.cancelled.set()

        active.process.join(timeout=2)
        if active.process.is_alive():
            active.process.terminate()
            active.process.join(timeout=5)
        if active.process.is_alive():
            active.process.kill()
            active.process.join(timeout=5)
        try:
            active.messages.close()
            active.messages.join_thread()
        except (OSError, ValueError):
            pass
        with self._lock:
            if self._active is active:
                self._active = None

    def _forward_messages(
        self, active: _ActiveWorker, callback: WorkerCallback
    ) -> None:
        while True:
            try:
                message = active.messages.get(timeout=0.05)
            except Empty:
                if active.process.is_alive():
                    continue
                self._finish(active, callback, _ProcessOutcome("failed"))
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
        process_outcome: _ProcessOutcome,
    ) -> None:
        active.process.join()
        terminal_outcome: WorkerOutcome | None = None
        with self._lock:
            if self._active is not active:
                return
            if active.cancellation_requested:
                self._active = None
                terminal_outcome = WorkerOutcome("cancelled")
            elif process_outcome.status not in {"completed", "partial"}:
                self._active = None
                terminal_outcome = WorkerOutcome(
                    process_outcome.status,
                    diagnostic=process_outcome.diagnostic,
                )

        if terminal_outcome is not None:
            self._notify(callback, terminal_outcome)
            return

        try:
            result = process_outcome.result
            if result is None:
                raise ValueError("successful process outcome must retain a result")
            outcome = WorkerOutcome(
                process_outcome.status,
                result=result,
                staging_dir=active.staging_dir,
                manifest=self._workspace.manifest_for(
                    active.task,
                    result,
                    active.staging_dir,
                ),
            )
        except Exception:  # noqa: BLE001 - parent handoff failures are terminal facts.
            outcome = WorkerOutcome("failed")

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
