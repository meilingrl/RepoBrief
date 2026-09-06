"""Controlled desktop evidence workspace tests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from repobrief.adapters.desktop.workspace import (
    DesktopWorkspace,
    WorkspaceIntegrityError,
)


def sha256(path: Path) -> str:
    """Return the independently calculated SHA-256 for one fixture file."""

    return hashlib.sha256(path.read_bytes()).hexdigest()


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
    report.write_text("tampered facts", encoding="utf-8")

    verification = workspace.verify_snapshot(snapshot.id)

    assert verification.verified is False
    assert report.read_text(encoding="utf-8") == "tampered facts"
    assert workspace.snapshot_paths(snapshot.id).root.exists()
