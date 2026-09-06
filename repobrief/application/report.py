"""Report use case. No terminal, network, storage, or rendering dependencies."""

from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from repobrief.application.models import (
    Phase,
    ProgressEvent,
    ReportRequest,
    ReportResult,
)


class ReportCancelled(Exception):
    """Raised when a report caller cancels between report phases."""


class ReportBackend(Protocol):
    """Port implemented by a local runtime or a future job worker."""

    def collect(self, request: ReportRequest) -> Path: ...

    def analyze(self, request: ReportRequest, selection: Path) -> ReportResult: ...


class ReportService:
    """Synchronous use case; a UI must execute it outside its event loop.

    Domain errors propagate to the caller's transport adapter. Progress
    callbacks must not raise. No durable job is implied; cancellation is an
    optional caller-provided phase boundary check.
    """

    def __init__(self, backend: ReportBackend) -> None:
        self.backend = backend

    def run(
        self,
        request: ReportRequest,
        *,
        on_progress: Callable[[ProgressEvent], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> ReportResult:
        def check_cancelled() -> None:
            if is_cancelled is not None and is_cancelled():
                raise ReportCancelled

        def emit(phase: Phase, selection: Path | None = None) -> None:
            if on_progress is not None:
                on_progress(ProgressEvent(phase, request.repository, selection))

        check_cancelled()
        emit("collecting")
        selection = self.backend.collect(request)
        check_cancelled()
        emit("collected", selection)
        check_cancelled()
        emit("analyzing", selection)
        result = self.backend.analyze(request, selection)
        check_cancelled()
        emit("completed", selection)
        return result
