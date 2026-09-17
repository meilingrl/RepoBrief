"""Controlled desktop evidence workspace tests."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

import repobrief.adapters.desktop.workspace as workspace_module
from repobrief.adapters.desktop.workspace import (
    DesktopWorkspace,
    WorkspaceIntegrityError,
)
from repobrief.application.desktop.models import TaskRecord, TaskRequest
from repobrief.application.models import DatasetSummary, ReportResult
from repobrief.application.report import ReportService
from repobrief.domain.errors import RequestFailure
from repobrief.runtime import LocalBackend
from tests.test_end_to_end import collection_client


def sha256(path: Path) -> str:
    """Return the independently calculated SHA-256 for one fixture file."""

    return hashlib.sha256(path.read_bytes()).hexdigest()


def canonical_json_bytes(value: Any, *, allow_nan: bool = False) -> bytes:
    """Encode one fixture using the manifest's required physical JSON form."""

    return json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=allow_nan,
    ).encode("utf-8")


def allow_owner_write(path: Path) -> None:
    """Let a test simulate a same-UID actor that deliberately bypasses sealing."""

    details = path.lstat()
    mode = stat.S_IMODE(details.st_mode) | stat.S_IRUSR | stat.S_IWUSR
    if stat.S_ISDIR(details.st_mode):
        mode |= stat.S_IXUSR
    path.chmod(mode, follow_symlinks=False)


def manifest_for(staging: Path) -> dict[str, object]:
    """Build a complete desktop manifest request for one report fixture."""

    report = staging / "report.md"
    return {
        "repository": "owner/repo",
        "branch": "main",
        "requested_from": "2025-01-01T00:00:00Z",
        "requested_to_exclusive": "2026-01-01T00:00:00Z",
        "collected_at": "2026-01-01T00:00:00Z",
        "dataset_completeness": {"commits": "complete"},
        "raw_hashes": {"commits": ["a" * 64]},
        "analyzer_version": "0.1.0",
        "raw_manifest_schema_version": 1,
        "app_version": "0.1.0",
        "actual_budget": {"max_pages": 100},
        "triggered_limits": [],
        "files": [{"path": "report.md", "sha256": sha256(report)}],
    }


def publish_fixture(
    workspace: DesktopWorkspace,
    *,
    task_id: str = "task-1",
    branch: str = "main",
) -> tuple[str, Path]:
    """Publish one small snapshot and return its ID and controlled root."""

    staging = workspace.task_staging(task_id)
    (staging / "report.md").write_text("facts", encoding="utf-8")
    manifest = manifest_for(staging)
    manifest["branch"] = branch
    snapshot = workspace.publish_snapshot(task_id, staging, manifest)
    return snapshot.id, workspace.snapshot_paths(snapshot.id).root


def rewrite_manifest(
    manifest_path: Path,
    *,
    remove: str | None = None,
    update: dict[str, Any] | None = None,
) -> None:
    """Rewrite a published manifest with an independently recomputed self-hash."""

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.pop("manifest_sha256", None)
    if remove is not None:
        manifest.pop(remove, None)
    if update is not None:
        manifest.update(update)
    try:
        encoded = canonical_json_bytes(manifest)
    except ValueError:
        encoded = canonical_json_bytes(manifest, allow_nan=True)
    manifest["manifest_sha256"] = hashlib.sha256(encoded).hexdigest()
    allow_owner_write(manifest_path)
    try:
        manifest_bytes = canonical_json_bytes(manifest)
    except ValueError:
        manifest_bytes = canonical_json_bytes(manifest, allow_nan=True)
    manifest_path.write_bytes(manifest_bytes)


def desktop_task(
    *, task_id: str = "00000000-0000-4000-8000-000000000001"
) -> TaskRecord:
    """Return one immutable task record with non-default request facts."""

    return TaskRecord(
        id=task_id,
        state="running",
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        request=TaskRequest.from_input(
            "owner/repo",
            from_date="2025-01-01",
            to_date="2025-12-31",
            branch="release/2025",
            max_pages=37,
        ),
    )


def controlled_report_result(
    workspace: DesktopWorkspace, task: TaskRecord
) -> tuple[Path, ReportResult]:
    """Write the minimal controlled raw and analysis evidence for one task."""

    staging = workspace.task_staging(task.id)
    request = workspace.report_request_for(task)
    raw_root = staging / "raw"
    raw_manifest = raw_root / "snapshot" / "manifest.json"
    raw_page = raw_manifest.with_name("commits.json")
    selection = raw_root / "selection.json"
    processed = request.processed_dir / "snapshot" / "run-1"
    report = request.output_dir / "snapshot" / "run-1" / "report.md"
    metadata = processed / "analysis-metadata.json"
    raw_manifest.parent.mkdir(parents=True)
    processed.mkdir(parents=True)
    report.parent.mkdir(parents=True)
    raw_page.write_text('[{"sha":"trusted"}]\n', encoding="utf-8")
    raw_manifest.write_text(
        json.dumps(
            {
                "manifest_schema_version": 1,
                "repository": "owner/repo",
                "branch": "release/2025",
                "snapshot_id": "snapshot",
                "requested_from": "2025-01-01T00:00:00Z",
                "requested_to_exclusive": "2026-01-01T00:00:00Z",
                "collected_at": "2026-01-01T00:00:00Z",
                "max_pages": 37,
                "status": "complete",
                "datasets": {
                    "commits": {
                        "completeness": "complete",
                        "files": [{"path": "commits.json", "sha256": sha256(raw_page)}],
                    }
                },
                "url": "https://api.github.com/repos/owner/repo",
            }
        ),
        encoding="utf-8",
    )
    selection.write_text(
        json.dumps(
            {
                "selection_schema_version": 1,
                "selected_at": "2026-01-01T00:00:00Z",
                "data_source": "api",
                "manifest": "snapshot/manifest.json",
            }
        ),
        encoding="utf-8",
    )
    metrics = processed / "metrics.json"
    metrics.write_text('{"score": 1}', encoding="utf-8")
    metadata.write_text(
        json.dumps(
            {
                "analysis_schema_version": 1,
                "repository": "owner/repo",
                "branch": "release/2025",
                "snapshot_id": "snapshot",
                "analysis_id": "run-1",
                "created_at": "2026-01-01T00:00:00Z",
                "requested_from": "2025-01-01T00:00:00Z",
                "requested_to_exclusive": "2026-01-01T00:00:00Z",
                "collected_at": "2026-01-01T00:00:00Z",
                "analyzer_version": "0.1.0",
                "raw_manifest_schema_version": 1,
                "raw_hashes": {"commits": [sha256(raw_page)]},
                "actual_budget": {"max_pages": 37},
                "triggered_limits": [],
                "input": {
                    "manifest": "snapshot/manifest.json",
                    "manifest_sha256": sha256(raw_manifest),
                    "selection_sha256": sha256(selection),
                },
                "datasets": {"commits": {"effective_completeness": "complete"}},
                "csv_files": {},
                "metrics": {"path": "metrics.json", "sha256": sha256(metrics)},
                "artifacts": {"report": {"path": "report.md", "generated": True}},
                "status": "complete",
                "data_source": "api",
            }
        ),
        encoding="utf-8",
    )
    report.write_text("facts", encoding="utf-8")
    return staging, ReportResult(
        report_path=report,
        processed_dir=processed,
        selection_path=selection,
        status="complete",
        data_source="api",
        collected_at="2026-01-01T00:00:00Z",
        datasets=(DatasetSummary("commits", "complete"),),
    )


def test_report_request_for_uses_only_the_task_controlled_staging_roots(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = desktop_task()

    request = workspace.report_request_for(task)
    staging = workspace.task_staging(task.id)

    assert request.repository == "owner/repo"
    assert request.requested_from == task.request.requested_from
    assert request.requested_to_exclusive == task.request.requested_to_exclusive
    assert request.branch == "release/2025"
    assert request.max_pages == 37
    assert request.data_dir == staging
    assert request.processed_dir == staging / "processed"
    assert request.output_dir == staging / "output"
    assert all(
        root.parent == staging for root in (request.processed_dir, request.output_dir)
    )


def test_report_request_for_runs_real_pipeline_inside_controlled_staging(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = TaskRecord(
        id="00000000-0000-4000-8000-000000000002",
        state="running",
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        request=TaskRequest.from_input(
            "example/project",
            from_date="2025-01-01",
            to_date="2025-12-31",
            max_pages=37,
        ),
    )
    request = workspace.report_request_for(task)
    result = ReportService(LocalBackend(collection_client())).run(request)
    staging = workspace.task_staging(task.id)

    assert result.selection_path.parent == staging / "raw"
    assert result.selection_path.name.startswith("selection-")
    assert result.selection_path.is_file()
    assert result.processed_dir.is_relative_to(staging / "processed")
    assert result.report_path.is_relative_to(staging / "output")
    assert not (staging / "raw" / "raw").exists()

    manifest = workspace.manifest_for(task, result, staging)
    snapshot = workspace.publish_snapshot(task.id, staging, manifest)
    exported = workspace.export_snapshot(snapshot.id)

    assert workspace.verify_snapshot(snapshot.id).verified is True
    assert (workspace.snapshot_paths(snapshot.id).root / "raw").is_dir()
    assert (workspace.snapshot_paths(snapshot.id).root / "processed").is_dir()
    assert (workspace.snapshot_paths(snapshot.id).root / "output").is_dir()
    assert (exported / "raw").is_dir()
    assert (exported / "processed").is_dir()
    assert (exported / "output").is_dir()


def test_manifest_for_derives_only_controlled_metadata_and_relative_evidence(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)

    manifest = workspace.manifest_for(task, result, staging)
    assert manifest["repository"] == "owner/repo"
    assert manifest["branch"] == "release/2025"
    assert manifest["requested_from"] == "2025-01-01T00:00:00Z"
    assert manifest["requested_to_exclusive"] == "2026-01-01T00:00:00Z"
    assert manifest["collected_at"] == "2026-01-01T00:00:00Z"
    assert manifest["dataset_completeness"] == {"commits": "complete"}
    assert manifest["raw_hashes"] == {
        "commits": [sha256(staging / "raw" / "snapshot" / "commits.json")]
    }
    assert manifest["actual_budget"] == {"max_pages": 37}
    assert manifest["app_version"] == "0.1.0-preview.1"
    assert {item["path"] for item in manifest["files"]} == {
        "raw/selection.json",
        "raw/snapshot/commits.json",
        "raw/snapshot/manifest.json",
        "processed/snapshot/run-1/analysis-metadata.json",
        "processed/snapshot/run-1/metrics.json",
        "output/snapshot/run-1/report.md",
    }
    assert not (staging / "snapshot-manifest.json").exists()
    assert list(workspace.snapshots_root.iterdir()) == []

    snapshot = workspace.publish_snapshot(task.id, staging, manifest)
    assert workspace.verify_snapshot(snapshot.id).verified is True


@pytest.mark.parametrize(
    ("field", "forged_value"),
    [
        ("status", "partial"),
        ("data_source", "cache"),
        ("collected_at", "2026-01-02T00:00:00Z"),
        ("datasets", (DatasetSummary("commits", "partial"),)),
    ],
)
def test_manifest_for_rejects_forged_report_result_metadata(
    tmp_path: Path, field: str, forged_value: object
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    values = {
        "status": result.status,
        "data_source": result.data_source,
        "collected_at": result.collected_at,
        "datasets": result.datasets,
    }
    values[field] = forged_value
    forged = ReportResult(
        report_path=result.report_path,
        processed_dir=result.processed_dir,
        selection_path=result.selection_path,
        status=values["status"],  # type: ignore[arg-type]
        data_source=values["data_source"],  # type: ignore[arg-type]
        collected_at=values["collected_at"],  # type: ignore[arg-type]
        datasets=values["datasets"],  # type: ignore[arg-type]
    )

    with pytest.raises(WorkspaceIntegrityError, match="ReportResult|result|分析"):
        workspace.manifest_for(task, forged, staging)

    assert staging.exists()
    assert list(workspace.snapshots_root.iterdir()) == []
    assert list(workspace.exports_root.iterdir()) == []


def test_manifest_for_rejects_sensitive_analysis_diagnostics_before_publish_or_export(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    metadata_path = result.processed_dir / "analysis-metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["diagnostics"] = {
        "machine_path": "/Users/private-machine",
        "authorization": "Bearer private-token",
    }
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")

    with pytest.raises(WorkspaceIntegrityError, match="metadata|字段|未声明"):
        workspace.manifest_for(task, result, staging)

    assert metadata_path.exists()
    assert staging.exists()
    assert list(workspace.snapshots_root.iterdir()) == []
    assert list(workspace.exports_root.iterdir()) == []


def test_manifest_for_rejects_raw_page_changed_after_analysis(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    raw_page = staging / "raw" / "snapshot" / "commits.json"
    raw_page.write_text('[{"sha":"tampered"}]\n', encoding="utf-8")

    with pytest.raises(WorkspaceIntegrityError, match="raw manifest|原始|哈希"):
        workspace.manifest_for(task, result, staging)

    assert raw_page.read_text(encoding="utf-8") == '[{"sha":"tampered"}]\n'
    assert list(workspace.snapshots_root.iterdir()) == []
    assert list(workspace.exports_root.iterdir()) == []


def test_manifest_for_revalidates_raw_page_after_enumerating_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    raw_page = staging / "raw" / "snapshot" / "commits.json"
    original_inventory = workspace._inventory_tree_fd
    mutated = False

    def inventory_then_mutate(*args: Any, **kwargs: Any):
        nonlocal mutated
        inventory = original_inventory(*args, **kwargs)
        if not mutated:
            raw_page.write_text('[{"sha":"tampered"}]\n', encoding="utf-8")
            mutated = True
        return inventory

    monkeypatch.setattr(workspace, "_inventory_tree_fd", inventory_then_mutate)

    with pytest.raises(WorkspaceIntegrityError, match="raw manifest|原始|哈希"):
        workspace.manifest_for(task, result, staging)

    assert mutated is True
    assert list(workspace.snapshots_root.iterdir()) == []


@pytest.mark.parametrize("artifact", ["selection", "raw_manifest"])
def test_manifest_for_revalidates_input_hashes_after_enumerating_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, artifact: str
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    targets = {
        "selection": staging / "raw" / "selection.json",
        "raw_manifest": staging / "raw" / "snapshot" / "manifest.json",
    }
    original_inventory = workspace._inventory_tree_fd
    mutated = False

    def inventory_then_replace_input(*args: Any, **kwargs: Any):
        nonlocal mutated
        inventory = original_inventory(*args, **kwargs)
        if not mutated:
            targets[artifact].write_text('{"replaced":true}\n', encoding="utf-8")
            mutated = True
        return inventory

    monkeypatch.setattr(workspace, "_inventory_tree_fd", inventory_then_replace_input)

    with pytest.raises(WorkspaceIntegrityError, match="input|哈希"):
        workspace.manifest_for(task, result, staging)

    assert mutated is True
    assert list(workspace.snapshots_root.iterdir()) == []


def test_manifest_for_revalidates_analysis_metadata_after_enumerating_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    metadata = result.processed_dir / "analysis-metadata.json"
    original_inventory = workspace._inventory_tree_fd
    mutated = False

    def inventory_then_replace_metadata(*args: Any, **kwargs: Any):
        nonlocal mutated
        inventory = original_inventory(*args, **kwargs)
        if not mutated:
            metadata.write_text(
                '{"authorization":"Bearer private-token"}\n', encoding="utf-8"
            )
            mutated = True
        return inventory

    monkeypatch.setattr(
        workspace, "_inventory_tree_fd", inventory_then_replace_metadata
    )

    with pytest.raises(WorkspaceIntegrityError, match="metadata|字段|有效"):
        workspace.manifest_for(task, result, staging)

    assert mutated is True
    assert list(workspace.snapshots_root.iterdir()) == []


def test_manifest_for_accepts_normalized_github_http_failure_in_partial_evidence(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = TaskRecord(
        id="00000000-0000-4000-8000-000000000003",
        state="running",
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        request=TaskRequest.from_input(
            "example/project", from_date="2025-01-01", to_date="2025-12-31"
        ),
    )
    client = collection_client()
    client.outcomes[-1] = RequestFailure(
        "http_error", "GitHub API returned HTTP 500", status_code=500
    )
    request = workspace.report_request_for(task)

    result = ReportService(LocalBackend(client)).run(request)

    assert result.status == "partial"
    manifest = workspace.manifest_for(task, result, workspace.task_staging(task.id))
    assert manifest["dataset_completeness"]["releases"] == "unavailable"


@pytest.mark.parametrize("location", ["limitation_note", "chart_note"])
def test_manifest_for_rejects_sensitive_free_text_metadata(
    tmp_path: Path, location: str
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    metadata_path = result.processed_dir / "analysis-metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    sensitive_text = "error at /Users/alice Authorization: Bearer secret"
    if location == "limitation_note":
        metadata["datasets"]["commits"]["limitation_notes"] = [sensitive_text]
    else:
        metadata["artifacts"]["commits_by_month"] = {
            "generated": False,
            "note": sensitive_text,
            "path": None,
            "status": "unavailable",
        }
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")

    with pytest.raises(WorkspaceIntegrityError, match="不安全|metadata"):
        workspace.manifest_for(task, result, staging)

    assert sensitive_text in metadata_path.read_text(encoding="utf-8")
    assert list(workspace.snapshots_root.iterdir()) == []
    assert list(workspace.exports_root.iterdir()) == []


@pytest.mark.parametrize(
    "sensitive_text",
    [
        "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789abcdef",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signaturepartlong",
    ],
)
def test_manifest_for_rejects_opaque_credential_in_free_text_metadata(
    tmp_path: Path, sensitive_text: str
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    metadata_path = result.processed_dir / "analysis-metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["datasets"]["commits"]["limitation_notes"] = [sensitive_text]
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")

    with pytest.raises(WorkspaceIntegrityError, match="不安全|metadata"):
        workspace.manifest_for(task, result, staging)

    persisted = json.loads(metadata_path.read_text(encoding="utf-8"))
    assert persisted["datasets"]["commits"]["limitation_notes"] == [sensitive_text]
    assert list(workspace.snapshots_root.iterdir()) == []


@pytest.mark.parametrize(
    "sensitive_text",
    [
        "mailto:alice@example.com",
        "MacBook-Pro",
        "device_id=abc",
        "GitHub API returned HTTP 500 203.0.113.1",
        "123456789012345",
        "4111 1111 1111 1111",
        "4111  1111  1111  1111",
        "4111，1111，1111，1111",
        "4111.1111.1111.1111",
        "123 456 7890",
        "123.456.7890",
        "12345 67890",
    ],
)
def test_manifest_for_rejects_personal_or_machine_free_text_metadata(
    tmp_path: Path, sensitive_text: str
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    metadata_path = result.processed_dir / "analysis-metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["datasets"]["commits"]["limitation_notes"] = [sensitive_text]
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")

    with pytest.raises(WorkspaceIntegrityError, match="不安全|metadata"):
        workspace.manifest_for(task, result, staging)

    persisted = json.loads(metadata_path.read_text(encoding="utf-8"))
    assert persisted["datasets"]["commits"]["limitation_notes"] == [sensitive_text]
    assert list(workspace.snapshots_root.iterdir()) == []


@pytest.mark.parametrize(
    ("location", "sensitive_value"),
    [
        ("top_level", "Bearer private-token"),
        ("nested", "/Users/private-machine"),
    ],
)
def test_manifest_for_rejects_unknown_sensitive_analysis_metadata_fields(
    tmp_path: Path, location: str, sensitive_value: str
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    metadata_path = result.processed_dir / "analysis-metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    if location == "top_level":
        metadata["authorization"] = sensitive_value
    else:
        metadata["datasets"]["commits"]["machine_path"] = sensitive_value
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")

    with pytest.raises(WorkspaceIntegrityError, match="metadata|字段|未声明"):
        workspace.manifest_for(task, result, staging)

    assert sensitive_value in metadata_path.read_text(encoding="utf-8")
    assert list(workspace.snapshots_root.iterdir()) == []
    assert list(workspace.exports_root.iterdir()) == []


def test_manifest_for_rejects_report_path_that_disagrees_with_metadata_artifact(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    alternate = result.report_path.with_name("alternate.md")
    alternate.write_text("unbound report", encoding="utf-8")
    forged = ReportResult(
        report_path=alternate,
        processed_dir=result.processed_dir,
        selection_path=result.selection_path,
        status=result.status,
        data_source=result.data_source,
        collected_at=result.collected_at,
        datasets=result.datasets,
    )

    with pytest.raises(WorkspaceIntegrityError, match="report|产物|路径"):
        workspace.manifest_for(task, forged, staging)

    assert alternate.read_text(encoding="utf-8") == "unbound report"
    assert list(workspace.snapshots_root.iterdir()) == []


@pytest.mark.parametrize("field", ["manifest_sha256", "selection_sha256"])
def test_manifest_for_rejects_input_hash_chain_mismatch(
    tmp_path: Path, field: str
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    metadata_path = result.processed_dir / "analysis-metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["input"][field] = "f" * 64
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")

    with pytest.raises(WorkspaceIntegrityError, match="input|哈希|selection"):
        workspace.manifest_for(task, result, staging)

    assert list(workspace.snapshots_root.iterdir()) == []


def test_manifest_for_rejects_status_that_disagrees_with_dataset_reduction(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    metadata_path = result.processed_dir / "analysis-metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["datasets"]["commits"]["effective_completeness"] = "partial"
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
    forged = ReportResult(
        report_path=result.report_path,
        processed_dir=result.processed_dir,
        selection_path=result.selection_path,
        status="complete",
        data_source=result.data_source,
        collected_at=result.collected_at,
        datasets=(DatasetSummary("commits", "partial"),),
    )

    with pytest.raises(WorkspaceIntegrityError, match="status|状态|完整性"):
        workspace.manifest_for(task, forged, staging)

    assert list(workspace.snapshots_root.iterdir()) == []


def test_manifest_for_rejects_boolean_raw_manifest_schema_version(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    raw_manifest_path = staging / "raw" / "snapshot" / "manifest.json"
    metadata_path = result.processed_dir / "analysis-metadata.json"
    raw_manifest = json.loads(raw_manifest_path.read_text(encoding="utf-8"))
    raw_manifest["manifest_schema_version"] = True
    raw_manifest_path.write_text(json.dumps(raw_manifest), encoding="utf-8")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["input"]["manifest_sha256"] = sha256(raw_manifest_path)
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")

    with pytest.raises(WorkspaceIntegrityError, match="schema|raw manifest"):
        workspace.manifest_for(task, result, staging)

    assert list(workspace.snapshots_root.iterdir()) == []


def test_manifest_for_rejects_raw_and_analysis_dataset_set_mismatch(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    raw_manifest_path = staging / "raw" / "snapshot" / "manifest.json"
    metadata_path = result.processed_dir / "analysis-metadata.json"
    raw_manifest = json.loads(raw_manifest_path.read_text(encoding="utf-8"))
    raw_manifest["datasets"]["releases"] = {"files": []}
    raw_manifest_path.write_text(json.dumps(raw_manifest), encoding="utf-8")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["input"]["manifest_sha256"] = sha256(raw_manifest_path)
    metadata["raw_hashes"]["releases"] = []
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")

    with pytest.raises(WorkspaceIntegrityError, match="dataset|数据集"):
        workspace.manifest_for(task, result, staging)

    assert list(workspace.snapshots_root.iterdir()) == []


@pytest.mark.parametrize(
    "path_name", ["report_path", "processed_dir", "selection_path"]
)
def test_manifest_for_rejects_result_paths_outside_controlled_staging(
    tmp_path: Path, path_name: str
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    outside = tmp_path / "outside"
    outside.mkdir()
    paths = {
        "report_path": result.report_path,
        "processed_dir": result.processed_dir,
        "selection_path": result.selection_path,
    }
    paths[path_name] = outside / paths[path_name].name
    invalid_result = ReportResult(
        report_path=paths["report_path"],
        processed_dir=paths["processed_dir"],
        selection_path=paths["selection_path"],
        status=result.status,
        data_source=result.data_source,
        collected_at=result.collected_at,
        datasets=result.datasets,
    )

    with pytest.raises(WorkspaceIntegrityError, match="受控|staging|路径"):
        workspace.manifest_for(task, invalid_result, staging)

    assert not (staging / "snapshot-manifest.json").exists()
    assert list(workspace.snapshots_root.iterdir()) == []


def test_discard_staging_removes_only_the_exact_task_tree_and_is_idempotent(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    staging = workspace.task_staging("task-1")
    retained = workspace.task_staging("task-2")
    (staging / "raw" / "nested").mkdir(parents=True)
    (staging / "raw" / "nested" / "evidence.json").write_text("facts", encoding="utf-8")
    sentinel = retained / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")

    workspace.discard_staging("task-1")
    workspace.discard_staging("task-1")

    assert not staging.exists()
    assert sentinel.read_text(encoding="utf-8") == "keep"

    outside = tmp_path / "outside"
    outside.mkdir()
    protected = outside / "protected.txt"
    protected.write_text("protected", encoding="utf-8")
    swapped = workspace.task_staging("task-3")
    swapped.rmdir()
    swapped.symlink_to(outside, target_is_directory=True)

    with pytest.raises(WorkspaceIntegrityError, match="受控|目录|staging"):
        workspace.discard_staging("task-3")

    assert protected.read_text(encoding="utf-8") == "protected"
    assert sentinel.read_text(encoding="utf-8") == "keep"


def test_discard_staging_preflights_entire_tree_before_any_deletion(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    staging = workspace.task_staging("task-1")
    regular = staging / "a-regular.txt"
    regular.write_text("preserve", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    (staging / "z-symlink").symlink_to(outside)

    with pytest.raises(WorkspaceIntegrityError, match="符号链接|普通|staging"):
        workspace.discard_staging("task-1")

    assert regular.read_text(encoding="utf-8") == "preserve"
    assert outside.read_text(encoding="utf-8") == "outside"


def test_discard_staging_does_not_delete_evidence_when_tree_changes_after_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    staging = workspace.task_staging("task-1")
    regular = staging / "a-regular.txt"
    regular.write_text("preserve", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    original_preflight = workspace._preflight_removable_tree_at
    injected = False

    def preflight_then_inject(*args: Any, **kwargs: Any) -> None:
        nonlocal injected
        original_preflight(*args, **kwargs)
        if not injected and args[1] == "task-1":
            (staging / "z-injected-symlink").symlink_to(outside)
            injected = True

    monkeypatch.setattr(
        workspace, "_preflight_removable_tree_at", preflight_then_inject
    )

    workspace.discard_staging("task-1")

    assert not staging.exists()
    discarded = list(workspace.trash_root.iterdir())
    assert len(discarded) == 1
    assert (discarded[0] / "a-regular.txt").read_text(encoding="utf-8") == "preserve"
    assert (discarded[0] / "z-injected-symlink").is_symlink()
    assert outside.read_text(encoding="utf-8") == "outside"


def test_discard_staging_commits_after_atomic_rename_despite_visible_trash_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    staging = workspace.task_staging("task-1")
    evidence = staging / "raw" / "evidence.json"
    evidence.parent.mkdir()
    evidence.write_text("preserve", encoding="utf-8")
    retained_trash = tmp_path / "retained-trash"
    original_rename = workspace_module._rename_no_replace_at

    def rename_then_replace_visible_trash(*args: Any, **kwargs: Any) -> None:
        original_rename(*args, **kwargs)
        os.replace(workspace.trash_root, retained_trash)
        workspace.trash_root.mkdir()

    monkeypatch.setattr(
        workspace_module, "_rename_no_replace_at", rename_then_replace_visible_trash
    )

    workspace.discard_staging("task-1")

    discarded = list(retained_trash.iterdir())
    assert not staging.exists()
    assert len(discarded) == 1
    assert (discarded[0] / "raw" / "evidence.json").read_text(encoding="utf-8") == (
        "preserve"
    )


def test_manifest_for_rejects_staging_replaced_after_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    task = desktop_task()
    staging, result = controlled_report_result(workspace, task)
    retained = tmp_path / "retained-staging"
    original_matches = workspace._require_entry_matches_fd
    swapped = False

    def match_then_replace(
        parent_fd: int, name: str, descriptor: int, label: str
    ) -> None:
        nonlocal swapped
        original_matches(parent_fd, name, descriptor, label)
        if label == "task staging" and not swapped:
            os.replace(staging, retained)
            shutil.copytree(retained, staging)
            (staging / "output" / "snapshot" / "run-1" / "report.md").write_text(
                "substituted facts", encoding="utf-8"
            )
            swapped = True

    monkeypatch.setattr(workspace, "_require_entry_matches_fd", match_then_replace)

    with pytest.raises(WorkspaceIntegrityError, match="task staging|受控|变化"):
        workspace.manifest_for(task, result, staging)

    assert (retained / "output" / "snapshot" / "run-1" / "report.md").read_text(
        encoding="utf-8"
    ) == "facts"
    assert (staging / "output" / "snapshot" / "run-1" / "report.md").read_text(
        encoding="utf-8"
    ) == "substituted facts"
    assert list(workspace.snapshots_root.iterdir()) == []


@pytest.mark.parametrize("managed_child", ["staging", "snapshots", "exports", "trash"])
def test_workspace_rejects_preexisting_managed_child_symlink(
    tmp_path: Path, managed_child: str
) -> None:
    root = tmp_path / "workspace"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / managed_child).symlink_to(outside, target_is_directory=True)

    with pytest.raises(WorkspaceIntegrityError, match="符号链接|受控"):
        DesktopWorkspace(root)


def test_publish_rechecks_managed_roots_before_mutation(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    workspace = DesktopWorkspace(root)
    staging = workspace.task_staging("task-1")
    (staging / "report.md").write_text("facts", encoding="utf-8")
    manifest = manifest_for(staging)
    outside = tmp_path / "outside-snapshots"
    outside.mkdir()
    workspace.snapshots_root.rmdir()
    workspace.snapshots_root.symlink_to(outside, target_is_directory=True)

    with pytest.raises(WorkspaceIntegrityError, match="符号链接|受控"):
        workspace.publish_snapshot("task-1", staging, manifest)

    assert (staging / "report.md").read_text(encoding="utf-8") == "facts"
    assert list(outside.iterdir()) == []


def test_publish_requires_hashes_then_atomically_exposes_immutable_snapshot(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path)
    staging = workspace.task_staging("task-1")
    (staging / "report.md").write_text("facts", encoding="utf-8")

    snapshot = workspace.publish_snapshot("task-1", staging, manifest_for(staging))

    assert workspace.verify_snapshot(snapshot.id).verified is True
    assert not staging.exists()
    assert (
        workspace.snapshot_paths(snapshot.id)
        .root.joinpath("report.md")
        .read_text(encoding="utf-8")
        == "facts"
    )
    published_manifest = json.loads(
        workspace.snapshot_paths(snapshot.id).manifest.read_text(encoding="utf-8")
    )
    assert published_manifest["desktop_manifest_version"] == 1
    assert published_manifest["files"] == [
        {
            "path": "report.md",
            "sha256": sha256(workspace.snapshot_paths(snapshot.id).root / "report.md"),
        }
    ]


def test_workspace_rejects_a_manifest_path_that_escapes_snapshot(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path)
    staging = workspace.task_staging("task-1")
    (staging / "report.md").write_text("facts", encoding="utf-8")
    manifest = manifest_for(staging)
    manifest["files"] = [{"path": "../x", "sha256": "a" * 64}]

    with pytest.raises(WorkspaceIntegrityError, match="路径"):
        workspace.publish_snapshot("task-1", staging, manifest)


def test_workspace_rejects_url_like_manifest_paths(tmp_path: Path) -> None:
    workspace = DesktopWorkspace(tmp_path)
    staging = workspace.task_staging("task-1")
    (staging / "report.md").write_text("facts", encoding="utf-8")
    url_like_path = staging / "https:/example.com/report.md"
    url_like_path.parent.mkdir(parents=True)
    url_like_path.write_text("facts", encoding="utf-8")
    manifest = manifest_for(staging)
    manifest["files"] = [
        {"path": "https://example.com/report.md", "sha256": sha256(url_like_path)}
    ]

    with pytest.raises(WorkspaceIntegrityError, match="路径"):
        workspace.publish_snapshot("task-1", staging, manifest)


def test_workspace_rejects_url_like_manifest_metadata(tmp_path: Path) -> None:
    workspace = DesktopWorkspace(tmp_path)
    staging = workspace.task_staging("task-1")
    (staging / "report.md").write_text("facts", encoding="utf-8")
    manifest = manifest_for(staging)
    manifest["branch"] = "https://example.com/main"

    with pytest.raises(WorkspaceIntegrityError, match="不安全"):
        workspace.publish_snapshot("task-1", staging, manifest)


def test_tampered_evidence_returns_unverified_without_deleting_snapshot(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path)
    staging = workspace.task_staging("task-1")
    (staging / "report.md").write_text("facts", encoding="utf-8")
    snapshot = workspace.publish_snapshot("task-1", staging, manifest_for(staging))
    report = workspace.snapshot_paths(snapshot.id).root / "report.md"
    allow_owner_write(report)
    report.write_text("tampered facts", encoding="utf-8")

    verification = workspace.verify_snapshot(snapshot.id)

    assert verification.verified is False
    assert report.read_text(encoding="utf-8") == "tampered facts"
    assert workspace.snapshot_paths(snapshot.id).root.exists()


@pytest.mark.parametrize(
    "missing_field",
    [
        "desktop_manifest_version",
        "task_id",
        "snapshot_id",
        "repository",
        "branch",
        "requested_from",
        "requested_to_exclusive",
        "collected_at",
        "created_at",
        "dataset_completeness",
        "raw_hashes",
        "analyzer_version",
        "raw_manifest_schema_version",
        "app_version",
        "actual_budget",
        "triggered_limits",
        "files",
    ],
)
def test_rehashed_manifest_missing_required_fact_is_unverified(
    tmp_path: Path, missing_field: str
) -> None:
    workspace = DesktopWorkspace(tmp_path)
    snapshot_id, _ = publish_fixture(workspace)
    manifest_path = workspace.snapshot_paths(snapshot_id).manifest
    rewrite_manifest(manifest_path, remove=missing_field)

    verification = workspace.verify_snapshot(snapshot_id)

    assert verification.verified is False
    assert manifest_path.exists()


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("desktop_manifest_version", 2),
        ("task_id", "../task"),
        ("snapshot_id", "other-snapshot"),
        ("repository", "owner"),
        ("branch", "main\nmalformed"),
        ("requested_from", "2025-01-01T00:00:00"),
        ("requested_to_exclusive", "2025-01-01T00:00:00Z"),
        ("collected_at", "not-a-time"),
        ("created_at", "2026-01-01T00:00:00"),
        ("dataset_completeness", {"commits": "unknown"}),
        ("raw_hashes", {"commits": ["not-a-hash"]}),
        ("analyzer_version", "9.9.9"),
        ("raw_manifest_schema_version", True),
        ("app_version", "bad version"),
        ("actual_budget", {"headers": "authorization"}),
        (
            "triggered_limits",
            [{"dataset": "commits", "name": "max_pages", "credentials": "x"}],
        ),
    ],
)
def test_rehashed_manifest_with_invalid_metadata_is_unverified(
    tmp_path: Path, field: str, invalid_value: Any
) -> None:
    workspace = DesktopWorkspace(tmp_path)
    snapshot_id, _ = publish_fixture(workspace)
    manifest_path = workspace.snapshot_paths(snapshot_id).manifest
    rewrite_manifest(manifest_path, update={field: invalid_value})

    verification = workspace.verify_snapshot(snapshot_id)

    assert verification.verified is False
    assert manifest_path.exists()


def test_rehashed_manifest_rejects_undeclared_top_level_and_file_fields(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path)
    snapshot_id, _ = publish_fixture(workspace)
    manifest_path = workspace.snapshot_paths(snapshot_id).manifest
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["authorization"] = {"token": "secret"}
    manifest["files"][0]["headers"] = {"authorization": "secret"}
    manifest.pop("manifest_sha256")
    encoded = canonical_json_bytes(manifest)
    manifest["manifest_sha256"] = hashlib.sha256(encoded).hexdigest()
    allow_owner_write(manifest_path)
    manifest_path.write_bytes(canonical_json_bytes(manifest))

    assert workspace.verify_snapshot(snapshot_id).verified is False
    assert manifest_path.exists()


@pytest.mark.parametrize("manifest_bytes", [b"{", b"\xff\xfe\xfd"])
def test_malformed_manifest_returns_unverified_and_retains_snapshot(
    tmp_path: Path, manifest_bytes: bytes
) -> None:
    workspace = DesktopWorkspace(tmp_path)
    snapshot_id, snapshot_root = publish_fixture(workspace)
    manifest_path = workspace.snapshot_paths(snapshot_id).manifest
    allow_owner_write(manifest_path)
    manifest_path.write_bytes(manifest_bytes)

    verification = workspace.verify_snapshot(snapshot_id)

    assert verification.verified is False
    assert snapshot_root.exists()
    assert manifest_path.read_bytes() == manifest_bytes


def test_staging_fifo_is_rejected_when_platform_supports_it(tmp_path: Path) -> None:
    if not hasattr(os, "mkfifo"):
        pytest.skip("FIFO creation is not supported on this platform")
    workspace = DesktopWorkspace(tmp_path)
    staging = workspace.task_staging("task-1")
    (staging / "report.md").write_text("facts", encoding="utf-8")
    try:
        os.mkfifo(staging / "unexpected.pipe")
    except (NotImplementedError, OSError) as error:
        pytest.skip(f"FIFO creation is not supported: {error}")

    with pytest.raises(WorkspaceIntegrityError, match="普通|文件系统|类型"):
        workspace.publish_snapshot("task-1", staging, manifest_for(staging))


def test_snapshot_fifo_makes_verification_fail_when_platform_supports_it(
    tmp_path: Path,
) -> None:
    if not hasattr(os, "mkfifo"):
        pytest.skip("FIFO creation is not supported on this platform")
    workspace = DesktopWorkspace(tmp_path)
    snapshot_id, snapshot_root = publish_fixture(workspace)
    allow_owner_write(snapshot_root)
    try:
        os.mkfifo(snapshot_root / "unexpected.pipe")
    except (NotImplementedError, OSError) as error:
        pytest.skip(f"FIFO creation is not supported: {error}")

    verification = workspace.verify_snapshot(snapshot_id)

    assert verification.verified is False
    assert snapshot_root.exists()


@pytest.mark.parametrize("branch", ["feature/users/login", "feature/api-key-cookie"])
def test_publish_accepts_valid_slash_containing_git_branch(
    tmp_path: Path, branch: str
) -> None:
    workspace = DesktopWorkspace(tmp_path)

    snapshot_id, _ = publish_fixture(workspace, branch=branch)

    published = json.loads(
        workspace.snapshot_paths(snapshot_id).manifest.read_text(encoding="utf-8")
    )
    assert published["branch"] == branch
    assert workspace.verify_snapshot(snapshot_id).verified is True


def test_failed_publish_retains_evidence_and_allows_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path)
    staging = workspace.task_staging("task-1")
    report = staging / "report.md"
    report.write_text("facts", encoding="utf-8")
    manifest = manifest_for(staging)

    def fail_placement(source: Path, destination: Path, **_kwargs: Any) -> None:
        raise OSError(f"cannot place {source} at {destination}")

    monkeypatch.setattr(
        workspace_module, "_rename_no_replace", fail_placement, raising=False
    )
    with pytest.raises(WorkspaceIntegrityError, match="发布"):
        workspace.publish_snapshot("task-1", staging, manifest)

    assert report.read_text(encoding="utf-8") == "facts"
    assert not (staging / "snapshot-manifest.json").exists()

    monkeypatch.undo()
    snapshot = workspace.publish_snapshot("task-1", staging, manifest)
    assert workspace.verify_snapshot(snapshot.id).verified is True


def test_export_refuses_declared_file_swapped_to_symlink_after_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    snapshot_id, snapshot_root = publish_fixture(workspace)
    report = snapshot_root / "report.md"
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("secret outside bytes", encoding="utf-8")
    real_verify = workspace.verify_snapshot

    def verify_then_swap(value: str):
        verification = real_verify(value)
        allow_owner_write(snapshot_root)
        report.unlink()
        report.symlink_to(outside)
        return verification

    monkeypatch.setattr(workspace, "verify_snapshot", verify_then_swap)

    with pytest.raises(WorkspaceIntegrityError, match="导出|校验"):
        workspace.export_snapshot(snapshot_id)

    assert not (workspace.exports_root / snapshot_id).exists()
    assert outside.read_text(encoding="utf-8") == "secret outside bytes"


def test_export_contains_manifest_and_every_and_only_declared_file(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path)
    staging = workspace.task_staging("task-1")
    report = staging / "report.md"
    nested = staging / "evidence" / "metrics.json"
    nested.parent.mkdir()
    report.write_text("facts", encoding="utf-8")
    nested.write_text('{"score": 1}', encoding="utf-8")
    manifest = manifest_for(staging)
    manifest["files"] = [
        {"path": "report.md", "sha256": sha256(report)},
        {"path": "evidence/metrics.json", "sha256": sha256(nested)},
    ]
    snapshot = workspace.publish_snapshot("task-1", staging, manifest)

    exported = workspace.export_snapshot(snapshot.id)

    exported_files = {
        path.relative_to(exported).as_posix()
        for path in exported.rglob("*")
        if path.is_file()
    }
    assert exported_files == {
        "snapshot-manifest.json",
        "report.md",
        "evidence/metrics.json",
    }
    assert (exported / "report.md").read_text(encoding="utf-8") == "facts"
    assert workspace.verify_snapshot(snapshot.id).verified is True


def test_export_never_overwrites_existing_directory(tmp_path: Path) -> None:
    workspace = DesktopWorkspace(tmp_path)
    snapshot_id, _ = publish_fixture(workspace)
    destination = workspace.exports_root / snapshot_id
    destination.mkdir()
    sentinel = destination / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")

    with pytest.raises(WorkspaceIntegrityError, match="不覆盖|已存在"):
        workspace.export_snapshot(snapshot_id)

    assert sentinel.read_text(encoding="utf-8") == "keep"


def test_export_refuses_unverified_snapshot_without_creating_destination(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path)
    snapshot_id, snapshot_root = publish_fixture(workspace)
    report = snapshot_root / "report.md"
    allow_owner_write(report)
    report.write_text("tampered", encoding="utf-8")

    with pytest.raises(WorkspaceIntegrityError, match="校验"):
        workspace.export_snapshot(snapshot_id)

    assert not (workspace.exports_root / snapshot_id).exists()
    assert snapshot_root.exists()


def test_move_snapshot_to_trash_is_recoverable_and_never_overwrites(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path)
    first_id, first_root = publish_fixture(workspace, task_id="task-1")
    moved = workspace.move_snapshot_to_trash(first_id)

    assert moved == workspace.trash_root / first_id
    assert not first_root.exists()
    assert (moved / "report.md").read_text(encoding="utf-8") == "facts"

    second_id, second_root = publish_fixture(workspace, task_id="task-2")
    collision = workspace.trash_root / second_id
    collision.mkdir()
    sentinel = collision / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")

    with pytest.raises(WorkspaceIntegrityError, match="不覆盖|已存在"):
        workspace.move_snapshot_to_trash(second_id)

    assert second_root.exists()
    assert sentinel.read_text(encoding="utf-8") == "keep"


def _directory_change_times(path: Path) -> tuple[int, int]:
    """Return metadata that changes when an outside directory is mutated."""

    details = path.stat()
    return details.st_mtime_ns, details.st_ctime_ns


def _swap_managed_root_after_assertion(
    workspace: DesktopWorkspace,
    monkeypatch: pytest.MonkeyPatch,
    *,
    assertion_number: int,
    managed_root: Path,
    outside: Path,
) -> None:
    """Replace one managed root immediately after a known operation check."""

    original_assert = workspace._assert_managed_roots
    assertions = 0

    def assert_then_swap() -> None:
        nonlocal assertions
        original_assert()
        assertions += 1
        if assertions == assertion_number:
            managed_root.rmdir()
            managed_root.symlink_to(outside, target_is_directory=True)

    monkeypatch.setattr(workspace, "_assert_managed_roots", assert_then_swap)


def test_task_staging_rejects_staging_root_swapped_after_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    outside = tmp_path / "outside"
    outside.mkdir()
    _swap_managed_root_after_assertion(
        workspace,
        monkeypatch,
        assertion_number=1,
        managed_root=workspace.staging_root,
        outside=outside,
    )

    with pytest.raises(WorkspaceIntegrityError, match="受控|目录|发布"):
        workspace.task_staging("task-1")

    assert list(outside.iterdir()) == []


def test_publish_rejects_snapshots_root_swapped_after_final_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    staging = workspace.task_staging("task-1")
    (staging / "report.md").write_text("facts", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    _swap_managed_root_after_assertion(
        workspace,
        monkeypatch,
        assertion_number=2,
        managed_root=workspace.snapshots_root,
        outside=outside,
    )

    with pytest.raises(WorkspaceIntegrityError, match="受控|目录|发布"):
        workspace.publish_snapshot("task-1", staging, manifest_for(staging))

    assert (staging / "report.md").read_text(encoding="utf-8") == "facts"
    assert list(outside.iterdir()) == []


def test_export_rejects_exports_root_swapped_after_final_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    snapshot_id, _ = publish_fixture(workspace)
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_times = _directory_change_times(outside)
    _swap_managed_root_after_assertion(
        workspace,
        monkeypatch,
        assertion_number=3,
        managed_root=workspace.exports_root,
        outside=outside,
    )

    with pytest.raises(WorkspaceIntegrityError, match="受控|目录|导出|managed"):
        workspace.export_snapshot(snapshot_id)

    assert list(outside.iterdir()) == []
    assert _directory_change_times(outside) == outside_times


def test_trash_move_rejects_trash_root_swapped_after_final_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    snapshot_id, snapshot_root = publish_fixture(workspace)
    outside = tmp_path / "outside"
    outside.mkdir()
    _swap_managed_root_after_assertion(
        workspace,
        monkeypatch,
        assertion_number=2,
        managed_root=workspace.trash_root,
        outside=outside,
    )

    with pytest.raises(WorkspaceIntegrityError, match="受控|目录|回收"):
        workspace.move_snapshot_to_trash(snapshot_id)

    assert snapshot_root.exists()
    assert list(outside.iterdir()) == []


def test_export_nested_destination_symlink_swap_cannot_create_outside_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    staging = workspace.task_staging("task-1")
    nested = staging / "evidence" / "metrics.json"
    nested.parent.mkdir()
    (staging / "report.md").write_text("facts", encoding="utf-8")
    nested.write_text('{"score": 1}', encoding="utf-8")
    manifest = manifest_for(staging)
    manifest["files"] = [
        {"path": "report.md", "sha256": sha256(staging / "report.md")},
        {"path": "evidence/metrics.json", "sha256": sha256(nested)},
    ]
    snapshot = workspace.publish_snapshot("task-1", staging, manifest)
    outside = tmp_path / "outside"
    outside.mkdir()
    original_copy = workspace._copy_verified_file

    def swap_nested_destination(*args: Any, **kwargs: Any) -> None:
        destination = args[2]
        assert isinstance(destination, Path)
        if destination.name == "metrics.json":
            destination.parent.rmdir()
            destination.parent.symlink_to(outside, target_is_directory=True)
        original_copy(*args, **kwargs)

    monkeypatch.setattr(workspace, "_copy_verified_file", swap_nested_destination)

    with pytest.raises(WorkspaceIntegrityError, match="导出|校验|文件"):
        workspace.export_snapshot(snapshot.id)

    assert not (outside / "metrics.json").exists()
    assert list(outside.iterdir()) == []


def _write_duplicate_key(manifest_path: Path, original: str, duplicate: str) -> None:
    """Inject one physical duplicate key without changing the parsed mapping."""

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    text = canonical_json_bytes(manifest).decode("utf-8")
    assert original in text
    allow_owner_write(manifest_path)
    manifest_path.write_text(text.replace(original, duplicate, 1), encoding="utf-8")


def test_duplicate_top_level_key_with_credential_blocks_verification_and_export(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    snapshot_id, _ = publish_fixture(workspace)
    manifest_path = workspace.snapshot_paths(snapshot_id).manifest
    discarded_credential = "Bearer discarded-credential-value"
    _write_duplicate_key(
        manifest_path,
        '"branch":"main",',
        f'"branch":"{discarded_credential}","branch":"main",',
    )

    verification = workspace.verify_snapshot(snapshot_id)

    assert verification.verified is False
    assert discarded_credential in manifest_path.read_text(encoding="utf-8")
    with pytest.raises(WorkspaceIntegrityError, match="校验"):
        workspace.export_snapshot(snapshot_id)
    assert not (workspace.exports_root / snapshot_id).exists()


def test_duplicate_file_item_key_is_unverified(tmp_path: Path) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    snapshot_id, _ = publish_fixture(workspace)
    _write_duplicate_key(
        workspace.snapshot_paths(snapshot_id).manifest,
        '"path":"report.md",',
        '"path":"credentials=discarded","path":"report.md",',
    )

    assert workspace.verify_snapshot(snapshot_id).verified is False


def test_duplicate_actual_budget_key_is_unverified(tmp_path: Path) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    snapshot_id, _ = publish_fixture(workspace)
    _write_duplicate_key(
        workspace.snapshot_paths(snapshot_id).manifest,
        '"max_pages":100',
        '"max_pages":1,"max_pages":100',
    )

    assert workspace.verify_snapshot(snapshot_id).verified is False


def test_duplicate_triggered_limit_key_is_unverified(tmp_path: Path) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    snapshot_id, _ = publish_fixture(workspace)
    manifest_path = workspace.snapshot_paths(snapshot_id).manifest
    rewrite_manifest(
        manifest_path,
        update={
            "triggered_limits": [
                {
                    "dataset": "commits",
                    "limit": 100,
                    "name": "max_pages",
                    "observed": 100,
                    "reason": "page cap",
                }
            ]
        },
    )
    _write_duplicate_key(
        manifest_path,
        '"limit":100,',
        '"limit":1,"limit":100,',
    )

    assert workspace.verify_snapshot(snapshot_id).verified is False


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_publish_rejects_nonfinite_triggered_limit_values(
    tmp_path: Path, value: float
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    staging = workspace.task_staging("task-1")
    (staging / "report.md").write_text("facts", encoding="utf-8")
    manifest = manifest_for(staging)
    manifest["triggered_limits"] = [
        {
            "dataset": "commits",
            "limit": value,
            "name": "max_pages",
            "observed": 100,
            "reason": "page cap",
        }
    ]

    with pytest.raises(WorkspaceIntegrityError, match="limit|JSON|manifest"):
        workspace.publish_snapshot("task-1", staging, manifest)

    assert not (staging / "snapshot-manifest.json").exists()


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_nonfinite_manifest_literals_are_unverified(
    tmp_path: Path, value: float
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    snapshot_id, _ = publish_fixture(workspace)
    manifest_path = workspace.snapshot_paths(snapshot_id).manifest
    rewrite_manifest(
        manifest_path,
        update={
            "triggered_limits": [
                {
                    "dataset": "commits",
                    "limit": value,
                    "name": "max_pages",
                    "observed": 100,
                    "reason": "page cap",
                }
            ]
        },
    )

    with pytest.raises(WorkspaceIntegrityError, match="JSON|有限|数值"):
        workspace._read_manifest(workspace.snapshot_paths(snapshot_id).root)
    assert workspace.verify_snapshot(snapshot_id).verified is False


def test_manifest_sealing_never_overwrites_file_injected_after_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    staging = workspace.task_staging("task-1")
    (staging / "report.md").write_text("facts", encoding="utf-8")
    manifest_path = staging / "snapshot-manifest.json"
    injected = b'{"adversarial": "keep"}\n'
    original_exists = workspace_module._path_exists_no_follow
    injected_once = False

    def inject_after_preflight(path: Path) -> bool:
        nonlocal injected_once
        exists = original_exists(path)
        if path == manifest_path and not injected_once:
            manifest_path.write_bytes(injected)
            injected_once = True
        return exists

    monkeypatch.setattr(
        workspace_module, "_path_exists_no_follow", inject_after_preflight
    )

    with pytest.raises(WorkspaceIntegrityError, match="manifest|发布|保留"):
        workspace.publish_snapshot("task-1", staging, manifest_for(staging))

    assert manifest_path.read_bytes() == injected
    assert (staging / "report.md").read_text(encoding="utf-8") == "facts"
    assert list(workspace.snapshots_root.iterdir()) == []

    with pytest.raises(WorkspaceIntegrityError, match="保留|manifest"):
        workspace.publish_snapshot("task-1", staging, manifest_for(staging))
    assert manifest_path.read_bytes() == injected

    manifest_path.unlink()
    snapshot = workspace.publish_snapshot("task-1", staging, manifest_for(staging))
    assert workspace.verify_snapshot(snapshot.id).verified is True


def test_publish_revalidates_mutations_after_initial_verification_before_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    staging = workspace.task_staging("task-1")
    report = staging / "report.md"
    report.write_text("facts", encoding="utf-8")
    original_verify = workspace._verify_directory_fd
    verification_count = 0

    def verify_then_mutate(*args: Any, **kwargs: Any):
        nonlocal verification_count
        verification = original_verify(*args, **kwargs)
        verification_count += 1
        if verification_count == 1:
            report.write_text("changed after verification", encoding="utf-8")
            undeclared = staging / "late" / "nested" / "undeclared.txt"
            undeclared.parent.mkdir(parents=True)
            undeclared.write_text("undeclared", encoding="utf-8")
        return verification

    monkeypatch.setattr(workspace, "_verify_directory_fd", verify_then_mutate)

    with pytest.raises(WorkspaceIntegrityError, match="发布|校验|变化|证据"):
        workspace.publish_snapshot("task-1", staging, manifest_for(staging))

    assert report.read_text(encoding="utf-8") == "changed after verification"
    assert (staging / "late" / "nested" / "undeclared.txt").exists()
    assert not (staging / "snapshot-manifest.json").exists()
    assert stat.S_IMODE(staging.stat().st_mode) & stat.S_IWUSR
    assert list(workspace.snapshots_root.iterdir()) == []


def test_publish_rejects_coherent_manifest_and_evidence_rewrite_after_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    staging = workspace.task_staging("task-1")
    report = staging / "report.md"
    report.write_text("facts", encoding="utf-8")
    original_verify = workspace._verify_directory_fd
    verification_count = 0

    def verify_then_rewrite(*args: Any, **kwargs: Any):
        nonlocal verification_count
        verification = original_verify(*args, **kwargs)
        verification_count += 1
        if verification_count == 1:
            report.write_text("coherently changed", encoding="utf-8")
            manifest_path = staging / "snapshot-manifest.json"
            changed_manifest = json.loads(manifest_path.read_bytes())
            changed_manifest["files"][0]["sha256"] = sha256(report)
            changed_manifest.pop("manifest_sha256")
            changed_manifest["manifest_sha256"] = hashlib.sha256(
                canonical_json_bytes(changed_manifest)
            ).hexdigest()
            manifest_path.write_bytes(canonical_json_bytes(changed_manifest))
        return verification

    monkeypatch.setattr(workspace, "_verify_directory_fd", verify_then_rewrite)

    with pytest.raises(WorkspaceIntegrityError, match="发布|校验|变化|证据"):
        workspace.publish_snapshot("task-1", staging, manifest_for(staging))

    assert report.read_text(encoding="utf-8") == "coherently changed"
    assert not (staging / "snapshot-manifest.json").exists()
    assert list(workspace.snapshots_root.iterdir()) == []


def test_publish_rejects_empty_nested_directory_added_after_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    staging = workspace.task_staging("task-1")
    (staging / "report.md").write_text("facts", encoding="utf-8")
    original_verify = workspace._verify_directory_fd
    verification_count = 0

    def verify_then_add_directory(*args: Any, **kwargs: Any):
        nonlocal verification_count
        verification = original_verify(*args, **kwargs)
        verification_count += 1
        if verification_count == 1:
            (staging / "late" / "empty").mkdir(parents=True)
        return verification

    monkeypatch.setattr(workspace, "_verify_directory_fd", verify_then_add_directory)

    with pytest.raises(WorkspaceIntegrityError, match="发布|校验|变化|证据"):
        workspace.publish_snapshot("task-1", staging, manifest_for(staging))

    assert (staging / "late" / "empty").is_dir()
    assert not (staging / "snapshot-manifest.json").exists()
    assert list(workspace.snapshots_root.iterdir()) == []


def test_export_revalidates_nested_symlink_swap_after_temporary_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    staging = workspace.task_staging("task-1")
    report = staging / "report.md"
    nested = staging / "evidence" / "metrics.json"
    nested.parent.mkdir()
    report.write_text("facts", encoding="utf-8")
    nested.write_text('{"score": 1}', encoding="utf-8")
    manifest = manifest_for(staging)
    manifest["files"] = [
        {"path": "report.md", "sha256": sha256(report)},
        {"path": "evidence/metrics.json", "sha256": sha256(nested)},
    ]
    snapshot = workspace.publish_snapshot("task-1", staging, manifest)
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = outside / "not-evidence.txt"
    outside_file.write_text("outside bytes", encoding="utf-8")
    original_verify = workspace._verify_directory_fd
    verification_count = 0

    def verify_then_swap(*args: Any, **kwargs: Any):
        nonlocal verification_count
        verification = original_verify(*args, **kwargs)
        verification_count += 1
        if verification_count == 4:
            temporary = next(
                path
                for path in workspace.exports_root.iterdir()
                if path.name.startswith(f".{snapshot.id}.tmp-")
            )
            exported_nested = temporary / "evidence"
            (exported_nested / "metrics.json").unlink()
            exported_nested.rmdir()
            exported_nested.symlink_to(outside, target_is_directory=True)
        return verification

    monkeypatch.setattr(workspace, "_verify_directory_fd", verify_then_swap)

    with pytest.raises(WorkspaceIntegrityError, match="导出|校验|变化|符号链接"):
        workspace.export_snapshot(snapshot.id)

    assert not (workspace.exports_root / snapshot.id).exists()
    assert not any(
        path.name.startswith(f".{snapshot.id}.tmp-")
        for path in workspace.exports_root.iterdir()
    )
    assert outside_file.read_text(encoding="utf-8") == "outside bytes"
    assert list(outside.iterdir()) == [outside_file]


def test_published_snapshot_and_export_trees_are_read_only(tmp_path: Path) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    snapshot_id, snapshot_root = publish_fixture(workspace)

    exported = workspace.export_snapshot(snapshot_id)

    for root in (snapshot_root, exported):
        for path in (root, *root.rglob("*")):
            assert stat.S_IMODE(path.lstat().st_mode) & 0o222 == 0


def test_publish_rejects_hard_link_without_changing_outside_inode(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    staging = workspace.task_staging("task-1")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside facts", encoding="utf-8")
    outside_mode = stat.S_IMODE(outside.stat().st_mode)
    try:
        os.link(outside, staging / "report.md")
    except (NotImplementedError, OSError) as error:
        pytest.skip(f"hard links are not supported on this platform: {error}")

    with pytest.raises(WorkspaceIntegrityError, match="链接|普通文件|证据"):
        workspace.publish_snapshot("task-1", staging, manifest_for(staging))

    assert outside.read_text(encoding="utf-8") == "outside facts"
    assert stat.S_IMODE(outside.stat().st_mode) == outside_mode
    assert not (staging / "snapshot-manifest.json").exists()
    assert list(workspace.snapshots_root.iterdir()) == []


def _replace_empty_directory_with_symlink(directory: Path, outside: Path) -> None:
    directory.rmdir()
    directory.symlink_to(outside, target_is_directory=True)


def test_publish_returns_snapshot_after_commit_despite_post_rename_root_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    staging = workspace.task_staging("task-1")
    (staging / "report.md").write_text("facts", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    original_rename = workspace_module._rename_no_replace

    def rename_then_swap(*args: Any, **kwargs: Any) -> None:
        original_rename(*args, **kwargs)
        _replace_empty_directory_with_symlink(workspace.staging_root, outside)

    monkeypatch.setattr(workspace_module, "_rename_no_replace", rename_then_swap)

    snapshot = workspace.publish_snapshot("task-1", staging, manifest_for(staging))

    snapshot_root = workspace.snapshot_paths(snapshot.id).root
    assert snapshot.verified is True
    assert (snapshot_root / "report.md").read_text(encoding="utf-8") == "facts"
    assert list(outside.iterdir()) == []


def test_export_returns_path_after_commit_despite_post_rename_root_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    snapshot_id, _ = publish_fixture(workspace)
    outside = tmp_path / "outside"
    outside.mkdir()
    original_rename = workspace_module._rename_no_replace

    def rename_then_swap(*args: Any, **kwargs: Any) -> None:
        original_rename(*args, **kwargs)
        _replace_empty_directory_with_symlink(workspace.staging_root, outside)

    monkeypatch.setattr(workspace_module, "_rename_no_replace", rename_then_swap)

    exported = workspace.export_snapshot(snapshot_id)

    assert exported == workspace.exports_root / snapshot_id
    assert (exported / "report.md").read_text(encoding="utf-8") == "facts"
    assert list(outside.iterdir()) == []


def test_trash_returns_path_after_commit_despite_post_rename_root_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    snapshot_id, snapshot_root = publish_fixture(workspace)
    outside = tmp_path / "outside"
    outside.mkdir()
    original_rename = workspace_module._rename_no_replace

    def rename_then_swap(*args: Any, **kwargs: Any) -> None:
        original_rename(*args, **kwargs)
        _replace_empty_directory_with_symlink(workspace.staging_root, outside)

    monkeypatch.setattr(workspace_module, "_rename_no_replace", rename_then_swap)

    trashed = workspace.move_snapshot_to_trash(snapshot_id)

    assert trashed == workspace.trash_root / snapshot_id
    assert not snapshot_root.exists()
    assert (trashed / "report.md").read_text(encoding="utf-8") == "facts"
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("variant", ["whitespace", "order", "escaping"])
def test_equivalent_noncanonical_manifest_bytes_are_unverified(
    tmp_path: Path, variant: str
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    snapshot_id, _ = publish_fixture(workspace)
    manifest_path = workspace.snapshot_paths(snapshot_id).manifest
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    canonical = canonical_json_bytes(manifest)
    if variant == "whitespace":
        changed = canonical + b"\n"
    elif variant == "order":
        changed = json.dumps(
            dict(reversed(tuple(manifest.items()))),
            ensure_ascii=True,
            sort_keys=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    else:
        changed = canonical.replace(b"owner/repo", b"owner\\/repo", 1)
    assert changed != canonical
    assert json.loads(changed) == manifest
    allow_owner_write(manifest_path)
    manifest_path.write_bytes(changed)

    verification = workspace.verify_snapshot(snapshot_id)

    assert verification.verified is False
    assert manifest_path.read_bytes() == changed


def test_published_manifest_uses_one_canonical_standard_json_encoding(
    tmp_path: Path,
) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    snapshot_id, _ = publish_fixture(workspace)
    manifest_path = workspace.snapshot_paths(snapshot_id).manifest
    manifest_bytes = manifest_path.read_bytes()

    assert manifest_bytes == canonical_json_bytes(json.loads(manifest_bytes))


def test_close_is_idempotent_and_closes_owned_descriptors(tmp_path: Path) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    owned_descriptors = (
        workspace._root_fd,
        *workspace._managed_root_fds.values(),
    )

    workspace.close()
    workspace.close()

    for descriptor in owned_descriptors:
        assert descriptor is not None
        with pytest.raises(OSError):
            os.fstat(descriptor)
    with pytest.raises(WorkspaceIntegrityError, match="描述符|workspace root"):
        workspace.task_staging("task-1")


def test_context_manager_closes_workspace_on_exit(tmp_path: Path) -> None:
    with DesktopWorkspace(tmp_path / "workspace") as workspace:
        staging = workspace.task_staging("task-1")
        assert staging.exists()

    with pytest.raises(WorkspaceIntegrityError, match="描述符|workspace root"):
        workspace.task_staging("task-2")
