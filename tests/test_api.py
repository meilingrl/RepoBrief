"""Component tests for the loopback desktop API boundary."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from repobrief.adapters.desktop.sqlite_store import SqliteTaskStore
from repobrief.adapters.desktop.workspace import DesktopWorkspace
from repobrief.api.app import create_api_app
from repobrief.application.desktop.models import SnapshotRecord, TaskRecord
from repobrief.application.desktop.ports import WorkerCallback, WorkerMessage
from repobrief.application.desktop.snapshots import SnapshotService
from repobrief.application.desktop.tasks import TaskService
from tests.test_desktop_workspace import (
    allow_owner_write,
    controlled_report_result,
    desktop_task,
)


class PassiveWorker:
    """Keeps submitted tasks running until a component test supplies an outcome."""

    def __init__(self) -> None:
        self.callbacks: dict[str, WorkerCallback] = {}

    def start(self, task: TaskRecord, callback: WorkerCallback) -> None:
        self.callbacks[task.id] = callback

    def cancel(self, task_id: str) -> None:
        del task_id

    def emit(self, task_id: str, message: WorkerMessage) -> None:
        self.callbacks[task_id](message)


class NoCredentialStore:
    def github_token(self) -> str | None:
        return None

    def token_configured(self) -> bool:
        return False


def api_client(
    tmp_path: Path,
    *,
    allowed_origins: tuple[str, ...] = ("http://tauri.localhost",),
    raise_server_exceptions: bool = True,
) -> tuple[TestClient, SqliteTaskStore, DesktopWorkspace]:
    store = SqliteTaskStore(tmp_path / "index.sqlite3")
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task_service = TaskService(
        store=store,
        workspace=workspace,
        worker=PassiveWorker(),
        credentials=NoCredentialStore(),
        free_space=lambda: 123456,
        network_probe=lambda: "online",
        now=lambda: datetime(2026, 9, 20, tzinfo=timezone.utc),
    )
    app = create_api_app(
        task_service=task_service,
        snapshot_service=SnapshotService(store=store, workspace=workspace),
        session_token="desktop-session-token-for-component-tests",
        allowed_origins=allowed_origins,
    )
    return (
        TestClient(
            app,
            base_url="http://127.0.0.1",
            raise_server_exceptions=raise_server_exceptions,
        ),
        store,
        workspace,
    )


def desktop_headers() -> dict[str, str]:
    return {
        "Origin": "http://tauri.localhost",
        "X-RepoBrief-Session": "desktop-session-token-for-component-tests",
    }


def test_api_rejects_untrusted_origins_and_missing_sessions(tmp_path: Path) -> None:
    client, _, _ = api_client(tmp_path)

    missing_session = client.post(
        "/api/v1/tasks",
        json={"repository": "owner/repo"},
        headers={"Origin": "http://tauri.localhost"},
    )
    wrong_origin = client.post(
        "/api/v1/tasks",
        json={"repository": "owner/repo"},
        headers={
            "Origin": "https://untrusted.example",
            "X-RepoBrief-Session": "desktop-session-token-for-component-tests",
        },
    )

    assert missing_session.status_code == 401
    assert wrong_origin.status_code == 403
    assert (
        client.get(
            "/api/v1/tasks", headers={"Origin": "http://tauri.localhost"}
        ).status_code
        == 401
    )
    assert (
        client.get(
            "/api/v1/tasks",
            headers={**desktop_headers(), "Origin": "https://untrusted.example"},
        ).status_code
        == 403
    )
    assert (
        client.get(
            "/api/v1/tasks", headers={**desktop_headers(), "Host": "external.example"}
        ).status_code
        == 400
    )


def test_api_lists_empty_history(tmp_path: Path) -> None:
    client, _, _ = api_client(tmp_path)

    response = client.get("/api/v1/tasks", headers=desktop_headers())

    assert response.status_code == 200
    assert response.json() == {"tasks": []}


def test_api_lists_only_the_latest_50_tasks_with_exact_summary_fields(
    tmp_path: Path,
) -> None:
    client, store, _ = api_client(tmp_path)
    base_time = datetime(2026, 9, 20, tzinfo=timezone.utc)
    tasks = [
        replace(
            desktop_task(task_id=str(uuid4())),
            state="completed",
            updated_at=base_time + timedelta(seconds=offset),
        )
        for offset in range(51)
    ]
    for task in tasks:
        store.create_task(task)

    response = client.get("/api/v1/tasks", headers=desktop_headers())

    assert response.status_code == 200
    summaries = response.json()["tasks"]
    assert len(summaries) == 50
    assert [item["id"] for item in summaries] == [
        task.id for task in reversed(tasks[1:])
    ]
    assert all(
        set(item)
        == {
            "id",
            "repository",
            "state",
            "created_at",
            "updated_at",
            "error",
            "report_status",
        }
        for item in summaries
    )
    assert summaries[0] == {
        "id": tasks[-1].id,
        "repository": "owner/repo",
        "state": "completed",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-09-20T00:00:50Z",
        "error": None,
        "report_status": "not_published",
    }


def test_api_reports_available_missing_invalid_and_unpublished_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, store, workspace = api_client(tmp_path)
    published: list[tuple[TaskRecord, str]] = []
    for _ in range(4):
        task = desktop_task(task_id=str(uuid4()))
        staging, result = controlled_report_result(workspace, task)
        snapshot = workspace.publish_snapshot(
            task.id,
            staging,
            workspace.manifest_for(task, result, staging),
        )
        store.create_task(replace(task, state="completed"))
        store.upsert_snapshot(snapshot)
        published.append((task, snapshot.id))
    unpublished = desktop_task(task_id=str(uuid4()))
    store.create_task(replace(unpublished, state="failed", error="redacted failure"))

    index_missing_task, index_missing_id = published[1]
    real_get_snapshot = store.get_snapshot

    def missing_one_index(snapshot_id: str) -> SnapshotRecord | None:
        if snapshot_id == index_missing_id:
            return None
        return real_get_snapshot(snapshot_id)

    monkeypatch.setattr(store, "get_snapshot", missing_one_index)
    directory_missing_task, directory_missing_id = published[2]
    source = workspace.snapshot_paths(directory_missing_id).root
    allow_owner_write(source)
    source.rename(tmp_path / "moved-snapshot")
    invalid_task, invalid_id = published[3]
    report = (
        workspace.snapshot_paths(invalid_id).root / "output/snapshot/run-1/report.md"
    )
    report.chmod(0o600)
    report.write_text("tampered", encoding="utf-8")

    response = client.get("/api/v1/tasks", headers=desktop_headers())

    assert response.status_code == 200
    statuses = {item["id"]: item["report_status"] for item in response.json()["tasks"]}
    assert statuses == {
        published[0][0].id: "available",
        index_missing_task.id: "missing",
        directory_missing_task.id: "missing",
        invalid_task.id: "invalid",
        unpublished.id: "not_published",
    }
    unpublished_summary = next(
        item for item in response.json()["tasks"] if item["id"] == unpublished.id
    )
    assert unpublished_summary["state"] == "failed"
    assert unpublished_summary["error"] == "redacted failure"
    assert (
        client.get(
            f"/api/v1/tasks/{index_missing_task.id}/report", headers=desktop_headers()
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v1/tasks/{directory_missing_task.id}/report",
            headers=desktop_headers(),
        ).status_code
        == 409
    )
    assert (
        client.get(
            f"/api/v1/tasks/{invalid_task.id}/report", headers=desktop_headers()
        ).status_code
        == 409
    )


def test_api_marks_unreadable_verified_report_invalid(tmp_path: Path) -> None:
    client, store, workspace = api_client(tmp_path)
    task = desktop_task(task_id=str(uuid4()))
    staging, result = controlled_report_result(workspace, task)
    snapshot = workspace.publish_snapshot(
        task.id, staging, workspace.manifest_for(task, result, staging)
    )
    store.create_task(replace(task, state="completed"))
    store.upsert_snapshot(snapshot)

    def fail_read(_: str) -> str:
        raise ValueError("report changed while reading")

    workspace.read_snapshot_report = fail_read  # type: ignore[method-assign]
    response = client.get("/api/v1/tasks", headers=desktop_headers())

    assert response.status_code == 200
    assert response.json()["tasks"][0]["report_status"] == "invalid"


def test_api_exposes_task_list_service_failures(tmp_path: Path) -> None:
    client, store, _ = api_client(tmp_path, raise_server_exceptions=False)

    def fail_list(_: int) -> list[TaskRecord]:
        raise RuntimeError("task index unavailable")

    store.list_recent_tasks = fail_list  # type: ignore[method-assign]
    response = client.get("/api/v1/tasks", headers=desktop_headers())

    assert response.status_code == 500


def test_api_exposes_unexpected_snapshot_service_failures(tmp_path: Path) -> None:
    client, store, workspace = api_client(tmp_path, raise_server_exceptions=False)
    task = desktop_task(task_id=str(uuid4()))
    staging, result = controlled_report_result(workspace, task)
    snapshot = workspace.publish_snapshot(
        task.id, staging, workspace.manifest_for(task, result, staging)
    )
    store.create_task(replace(task, state="completed"))
    store.upsert_snapshot(snapshot)

    def fail_verification(_: str):  # type: ignore[no-untyped-def]
        raise RuntimeError("snapshot service unavailable")

    workspace.verify_snapshot = fail_verification  # type: ignore[method-assign]
    response = client.get("/api/v1/tasks", headers=desktop_headers())

    assert response.status_code == 500


def test_api_accepts_the_tauri_application_origin(tmp_path: Path) -> None:
    client, _, _ = api_client(
        tmp_path,
        allowed_origins=("tauri://localhost",),
    )

    response = client.post(
        "/api/v1/tasks",
        json={"repository": "owner/repo"},
        headers={
            "Origin": "tauri://localhost",
            "X-RepoBrief-Session": "desktop-session-token-for-component-tests",
        },
    )

    assert response.status_code == 201
    assert response.json()["repository"] == "owner/repo"


def test_api_refuses_external_allowed_origins(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="local desktop origin"):
        api_client(
            tmp_path,
            allowed_origins=("https://untrusted.example",),
        )


def test_api_submits_and_reloads_a_durable_task_without_accepting_extra_input(
    tmp_path: Path,
) -> None:
    client, store, _ = api_client(tmp_path)

    created = client.post(
        "/api/v1/tasks",
        json={"repository": "https://github.com/owner/repo/"},
        headers=desktop_headers(),
    )
    rejected = client.post(
        "/api/v1/tasks",
        json={"repository": "owner/repo", "branch": "untrusted-input"},
        headers=desktop_headers(),
    )

    assert created.status_code == 201
    body = created.json()
    assert body["repository"] == "owner/repo"
    assert body["state"] == "running"
    assert body["error"] is None
    assert store.get_task(body["id"]) is not None
    assert rejected.status_code == 422

    reloaded = client.get(f"/api/v1/tasks/{body['id']}", headers=desktop_headers())

    assert reloaded.status_code == 200
    assert reloaded.json()["id"] == body["id"]
    assert reloaded.json()["state"] == "running"


def test_api_returns_report_text_only_from_a_verified_snapshot(tmp_path: Path) -> None:
    client, store, workspace = api_client(tmp_path)
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    snapshot = workspace.publish_snapshot(
        task.id,
        staging,
        workspace.manifest_for(task, result, staging),
    )
    store.create_task(replace(task, state="completed"))
    store.upsert_snapshot(snapshot)

    response = client.get(
        f"/api/v1/tasks/{task.id}/report",
        headers=desktop_headers(),
    )

    assert response.status_code == 200
    assert response.json() == {
        "task_id": task.id,
        "snapshot_id": snapshot.id,
        "integrity": "verified",
        "markdown": "facts",
    }


def test_api_serves_only_enumerated_verified_report_artifacts(tmp_path: Path) -> None:
    client, store, workspace = api_client(tmp_path)
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    chart = result.report_path.with_name("commits_by_month.png")
    chart.write_bytes(b"chart-bytes")
    result.report_path.write_text(
        "![每月 Commit](commits_by_month.png)\n"
        "[metrics](../../processed/snapshot/run-1/metrics.json)\n",
        encoding="utf-8",
    )
    metadata_path = result.processed_dir / "analysis-metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["artifacts"]["commits_by_month"] = {
        "path": "commits_by_month.png",
        "generated": True,
        "status": "complete",
        "sha256": sha256(chart.read_bytes()).hexdigest(),
    }
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
    snapshot = workspace.publish_snapshot(
        task.id,
        staging,
        workspace.manifest_for(task, result, staging),
    )
    store.create_task(replace(task, state="completed"))
    store.upsert_snapshot(snapshot)

    chart_response = client.get(
        f"/api/v1/tasks/{task.id}/report-artifact",
        params={"artifact": "commits_by_month.png"},
        headers=desktop_headers(),
    )
    metrics_response = client.get(
        f"/api/v1/tasks/{task.id}/report-artifact",
        params={"artifact": "metrics.json"},
        headers=desktop_headers(),
    )
    traversal_response = client.get(
        f"/api/v1/tasks/{task.id}/report-artifact",
        params={"artifact": "../metrics.json"},
        headers=desktop_headers(),
    )
    unknown_response = client.get(
        f"/api/v1/tasks/{task.id}/report-artifact",
        params={"artifact": "future-secret.json"},
        headers=desktop_headers(),
    )

    assert chart_response.status_code == 200
    assert chart_response.headers["content-type"] == "image/png"
    assert chart_response.content == b"chart-bytes"
    assert metrics_response.status_code == 200
    assert metrics_response.headers["content-type"] == "application/json"
    assert metrics_response.content == b'{"score": 1}'
    assert traversal_response.status_code == 422
    assert unknown_response.status_code == 422


def test_api_maps_report_integrity_read_errors_to_a_conflict(tmp_path: Path) -> None:
    client, store, workspace = api_client(tmp_path, raise_server_exceptions=False)
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    snapshot = workspace.publish_snapshot(
        task.id,
        staging,
        workspace.manifest_for(task, result, staging),
    )
    store.create_task(replace(task, state="completed"))
    store.upsert_snapshot(snapshot)

    def fail_after_verification(_: str) -> str:
        raise ValueError("snapshot changed while reading")

    workspace.read_snapshot_report = fail_after_verification  # type: ignore[method-assign]
    response = client.get(
        f"/api/v1/tasks/{task.id}/report",
        headers=desktop_headers(),
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "snapshot integrity verification failed"
