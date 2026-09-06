"""Controlled desktop evidence workspace tests."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

import repobrief.adapters.desktop.workspace as workspace_module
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
    encoded = json.dumps(
        manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    manifest["manifest_sha256"] = hashlib.sha256(encoded).hexdigest()
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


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
    encoded = json.dumps(
        manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    manifest["manifest_sha256"] = hashlib.sha256(encoded).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    assert workspace.verify_snapshot(snapshot_id).verified is False
    assert manifest_path.exists()


@pytest.mark.parametrize("manifest_bytes", [b"{", b"\xff\xfe\xfd"])
def test_malformed_manifest_returns_unverified_and_retains_snapshot(
    tmp_path: Path, manifest_bytes: bytes
) -> None:
    workspace = DesktopWorkspace(tmp_path)
    snapshot_id, snapshot_root = publish_fixture(workspace)
    manifest_path = workspace.snapshot_paths(snapshot_id).manifest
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
    (snapshot_root / "report.md").write_text("tampered", encoding="utf-8")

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

    text = manifest_path.read_text(encoding="utf-8")
    assert original in text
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
        '"branch": "main",',
        f'"branch": "{discarded_credential}",\n  "branch": "main",',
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
        '"path": "report.md",',
        '"path": "credentials=discarded",\n      "path": "report.md",',
    )

    assert workspace.verify_snapshot(snapshot_id).verified is False


def test_duplicate_actual_budget_key_is_unverified(tmp_path: Path) -> None:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    snapshot_id, _ = publish_fixture(workspace)
    _write_duplicate_key(
        workspace.snapshot_paths(snapshot_id).manifest,
        '"max_pages": 100',
        '"max_pages": 1,\n    "max_pages": 100',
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
        '"limit": 100,',
        '"limit": 1,\n      "limit": 100,',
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
