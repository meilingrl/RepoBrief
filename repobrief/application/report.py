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


class ReportBackend(Protocol):
    """Port implemented by a local runtime or a future job worker."""

    def collect(self, request: ReportRequest) -> Path: ...

    def analyze(self, request: ReportRequest, selection: Path) -> ReportResult: ...


class ReportService:
    """Synchronous use case; a UI must execute it outside its event loop.

    Domain errors propagate to the caller's transport adapter. Progress
    callbacks must not raise. No durable job or cancellation is implied.
    """

    def __init__(self, backend: ReportBackend) -> None:
        self.backend = backend

    def run(
        self,
        request: ReportRequest,
        *,
        on_progress: Callable[[ProgressEvent], None] | None = None,
    ) -> ReportResult:
        def emit(phase: Phase, selection: Path | None = None) -> None:
            if on_progress is not None:
                on_progress(ProgressEvent(phase, request.repository, selection))

        emit("collecting")
        selection = self.backend.collect(request)
        emit("collected", selection)
        emit("analyzing", selection)
        result = self.backend.analyze(request, selection)
        emit("completed", selection)
        return result
