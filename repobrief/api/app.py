"""Loopback HTTP adapter for the minimal desktop task and report flow."""

from __future__ import annotations

import hmac
import mimetypes
from collections.abc import Callable, Iterable
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from repobrief.application.desktop.models import TaskRecord, TaskRequest
from repobrief.application.desktop.snapshots import (
    ReportArtifactName,
    SnapshotArtifactNotFoundError,
    SnapshotIntegrityError,
    SnapshotNotFoundError,
    SnapshotService,
)
from repobrief.application.desktop.tasks import (
    ActiveTaskError,
    PreflightError,
    TaskService,
)
from repobrief.domain.errors import InputError

_SESSION_HEADER = "X-RepoBrief-Session"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_DESKTOP_ORIGIN_HOSTS = _LOOPBACK_HOSTS | frozenset({"tauri.localhost"})
_TAURI_APPLICATION_ORIGIN = "tauri://localhost"


class SubmitTaskPayload(BaseModel):
    """The only user-controlled input required for this desktop increment."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    repository: str = Field(min_length=1, max_length=256)


def _format_time(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _task_payload(task: TaskRecord, service: TaskService) -> dict[str, object]:
    events = service.list_events(task.id)
    return {
        "id": task.id,
        "repository": task.request.repository,
        "state": task.state,
        "created_at": _format_time(task.created_at),
        "updated_at": _format_time(task.updated_at),
        "snapshot_id": task.snapshot_id,
        "error": task.error,
        "events": [
            {
                "phase": event.phase,
                "occurred_at": _format_time(event.occurred_at),
                "message": event.message,
            }
            for event in events
        ],
    }


def _normalized_origins(origins: Iterable[str]) -> tuple[str, ...]:
    normalized: list[str] = []
    for origin in origins:
        if not isinstance(origin, str):
            raise TypeError("allowed origin must be a local desktop origin")
        parsed = urlsplit(origin)
        has_no_path = (
            parsed.path in {"", "/"}
            and not parsed.query
            and not parsed.fragment
            and origin.rstrip("/") == origin
        )
        http_loopback_origin = (
            parsed.scheme in {"http", "https"}
            and parsed.hostname in _DESKTOP_ORIGIN_HOSTS
            and has_no_path
        )
        tauri_application_origin = origin == _TAURI_APPLICATION_ORIGIN
        if not http_loopback_origin and not tauri_application_origin:
            raise ValueError("allowed origin must be a local desktop origin")
        normalized.append(origin)
    if not normalized:
        raise ValueError("at least one allowed origin is required")
    return tuple(dict.fromkeys(normalized))


def _loopback_host(host: str | None) -> bool:
    if not host:
        return False
    parsed = urlsplit(f"//{host}")
    return parsed.hostname in _LOOPBACK_HOSTS


def _artifact_media_type(path: str) -> str:
    if path.endswith(".json"):
        return "application/json"
    if path.endswith(".csv"):
        return "text/csv"
    guessed, _ = mimetypes.guess_type(path)
    return guessed or "application/octet-stream"


def create_api_app(
    *,
    task_service: TaskService,
    snapshot_service: SnapshotService,
    session_token: str,
    allowed_origins: Iterable[str],
    lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None = None,
    request_shutdown: Callable[[], None] | None = None,
) -> FastAPI:
    """Create an in-process FastAPI adapter with local session restrictions."""

    if not isinstance(session_token, str) or len(session_token) < 24:
        raise ValueError("session token must be a non-empty high-entropy value")
    origins = _normalized_origins(allowed_origins)
    app = FastAPI(
        title="RepoBrief local API",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(origins),
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=[_SESSION_HEADER, "Content-Type"],
        max_age=600,
    )

    @app.middleware("http")
    async def require_local_session(request: Request, call_next: object) -> object:
        if not _loopback_host(request.headers.get("host")):
            return JSONResponse({"detail": "loopback host required"}, status_code=400)
        origin = request.headers.get("origin")
        if origin is not None and origin not in origins:
            return JSONResponse({"detail": "origin is not allowed"}, status_code=403)
        if request.url.path != "/health" and request.method != "OPTIONS":
            provided = request.headers.get(_SESSION_HEADER)
            if provided is None or not hmac.compare_digest(provided, session_token):
                return JSONResponse(
                    {"detail": "desktop session required"}, status_code=401
                )
        return await call_next(request)  # type: ignore[operator]

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ready"}

    @app.post("/api/v1/tasks", status_code=status.HTTP_201_CREATED)
    def submit_task(payload: SubmitTaskPayload) -> dict[str, object]:
        try:
            task = task_service.submit(TaskRequest.from_input(payload.repository))
        except InputError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except ActiveTaskError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except PreflightError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        return _task_payload(task, task_service)

    @app.get("/api/v1/tasks")
    def list_tasks() -> dict[str, list[dict[str, object]]]:
        summaries: list[dict[str, object]] = []
        for task in task_service.list_recent(50):
            report_status = "not_published"
            if task.snapshot_id is not None:
                try:
                    inspection = snapshot_service.verify(task.snapshot_id)
                    if inspection.status == "missing":
                        report_status = "missing"
                    elif inspection.status != "verified":
                        report_status = "invalid"
                    else:
                        snapshot_service.report(task.snapshot_id)
                        report_status = "available"
                except SnapshotNotFoundError:
                    report_status = "missing"
                except SnapshotIntegrityError:
                    report_status = "invalid"
            summaries.append(
                {
                    "id": task.id,
                    "repository": task.request.repository,
                    "state": task.state,
                    "created_at": _format_time(task.created_at),
                    "updated_at": _format_time(task.updated_at),
                    "error": task.error,
                    "report_status": report_status,
                }
            )
        return {"tasks": summaries}

    @app.get("/api/v1/tasks/{task_id}")
    def read_task(task_id: str) -> dict[str, object]:
        try:
            task = task_service.get(task_id)
        except InputError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        return _task_payload(task, task_service)

    @app.get("/api/v1/tasks/{task_id}/report")
    def read_report(task_id: str) -> dict[str, str]:
        try:
            task = task_service.get(task_id)
        except InputError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        if task.snapshot_id is None:
            raise HTTPException(status_code=409, detail="report is not published")
        try:
            report = snapshot_service.report(task.snapshot_id)
        except SnapshotNotFoundError as error:
            raise HTTPException(status_code=404, detail="snapshot not found") from error
        except SnapshotIntegrityError as error:
            raise HTTPException(
                status_code=409,
                detail="snapshot integrity verification failed",
            ) from error
        return {
            "task_id": task.id,
            "snapshot_id": report.snapshot_id,
            "integrity": report.integrity,
            "markdown": report.markdown,
        }

    @app.get("/api/v1/tasks/{task_id}/report-artifact")
    def read_report_artifact(task_id: str, artifact: ReportArtifactName) -> Response:
        try:
            task = task_service.get(task_id)
        except InputError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        if task.snapshot_id is None:
            raise HTTPException(status_code=409, detail="report is not published")
        try:
            report_artifact = snapshot_service.report_artifact(
                task.snapshot_id, artifact
            )
        except SnapshotArtifactNotFoundError as error:
            raise HTTPException(
                status_code=404, detail="report artifact not found"
            ) from error
        except SnapshotIntegrityError as error:
            raise HTTPException(
                status_code=409,
                detail="snapshot integrity verification failed",
            ) from error
        return Response(
            content=report_artifact.content,
            media_type=_artifact_media_type(report_artifact.path),
            headers={"Cache-Control": "no-store"},
        )

    if request_shutdown is not None:

        @app.post("/api/v1/shutdown")
        def shutdown() -> dict[str, str]:
            request_shutdown()
            return {"status": "stopping"}

    return app
