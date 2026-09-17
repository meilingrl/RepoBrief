from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path
from zipfile import ZipFile

import pytest

from repobrief.adapters.desktop.sqlite_store import SqliteTaskStore
from repobrief.adapters.desktop.workspace import DesktopWorkspace
from repobrief.application.desktop.snapshots import (
    SnapshotNotFoundError,
    SnapshotService,
    _SnapshotWorkspace,
)
from tests.test_desktop_workspace import (
    allow_owner_write,
    controlled_report_result,
    desktop_task,
)


def prepared_snapshot(tmp_path: Path) -> tuple[SnapshotService, DesktopWorkspace, str]:
    workspace = DesktopWorkspace(tmp_path / "workspace")
    store = SqliteTaskStore(tmp_path / "index.sqlite3")
    task = desktop_task()
    result_staging, result = controlled_report_result(workspace, task)
    manifest = workspace.manifest_for(task, result, result_staging)
    snapshot = workspace.publish_snapshot(task.id, result_staging, manifest)
    store.create_task(replace(task, state="completed"))
    store.upsert_snapshot(snapshot)
    return SnapshotService(store=store, workspace=workspace), workspace, snapshot.id


def test_list_and_detail_return_index_and_manifest(tmp_path: Path) -> None:
    service, workspace, snapshot_id = prepared_snapshot(tmp_path)

    listed = service.list()
    detail = service.detail(snapshot_id)

    assert [item.id for item in listed] == [snapshot_id]
    assert detail.snapshot.id == snapshot_id
    assert detail.verification.verified is True
    assert detail.manifest["repository"] == "owner/repo"
    assert detail.paths.root == workspace.snapshot_paths(snapshot_id).root


def test_verify_distinguishes_missing_and_tampered_snapshots(tmp_path: Path) -> None:
    service, workspace, snapshot_id = prepared_snapshot(tmp_path)

    assert service.verify(snapshot_id).status == "verified"
    report = (
        workspace.snapshot_paths(snapshot_id).root / "output/snapshot/run-1/report.md"
    )
    report.chmod(0o600)
    report.write_text("tampered", encoding="utf-8")

    assert service.verify(snapshot_id).status == "unverified"
    assert service.verify("00000000-0000-4000-8000-000000000099").status == "missing"


def test_export_contains_only_verified_evidence_and_no_sensitive_values(
    tmp_path: Path,
) -> None:
    service, _, snapshot_id = prepared_snapshot(tmp_path)

    archive = service.export(snapshot_id)

    assert archive.suffix == ".zip"
    with ZipFile(archive) as package:
        names = package.namelist()
        assert "snapshot-manifest.json" in names
        assert all(
            name.startswith(("raw/", "processed/", "output/", "snapshot-manifest.json"))
            for name in names
        )
        assert all(not name.startswith("/") for name in names)
        assert all("diagnostic" not in name.lower() for name in names)
        payload = "\n".join(
            package.read(name).decode("utf-8", errors="ignore")
            for name in names
            if not name.endswith("/")
        )
        assert "/Users/" not in payload
        assert "ghp_" not in payload


def test_export_rejects_tampered_snapshot_without_creating_archive(
    tmp_path: Path,
) -> None:
    service, workspace, snapshot_id = prepared_snapshot(tmp_path)
    manifest_path = workspace.snapshot_paths(snapshot_id).manifest
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    report = (
        workspace.snapshot_paths(snapshot_id).root / "output/snapshot/run-1/report.md"
    )
    report.chmod(0o600)
    report.write_text("tampered", encoding="utf-8")

    with pytest.raises(ValueError, match="校验|验证|完整"):
        service.export(snapshot_id)

    assert manifest_path.exists()
    assert list(workspace.exports_root.glob("*.zip")) == []
    assert manifest["snapshot_id"] == snapshot_id


def test_export_ignores_files_added_after_verified_export_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, workspace, snapshot_id = prepared_snapshot(tmp_path)
    original_export = workspace.export_snapshot

    def export_then_add_file(value: str) -> Path:
        exported = original_export(value)
        allow_owner_write(exported)
        (exported / "diagnostic.log").write_text("must not ship", encoding="utf-8")
        return exported

    monkeypatch.setattr(workspace, "export_snapshot", export_then_add_file)

    archive = service.export(snapshot_id)

    with ZipFile(archive) as package:
        assert "diagnostic.log" not in package.namelist()


def test_delete_restores_snapshot_when_index_removal_fails(tmp_path: Path) -> None:
    service, workspace, snapshot_id = prepared_snapshot(tmp_path)
    original_delete = service.store.delete_snapshot

    def fail_delete(value: str) -> None:
        raise RuntimeError("index unavailable")

    service.store.delete_snapshot = fail_delete  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="index unavailable"):
        service.delete(snapshot_id)

    assert workspace.snapshot_paths(snapshot_id).root.exists()
    assert list(workspace.trash_root.iterdir()) == []
    service.store.delete_snapshot = original_delete  # type: ignore[method-assign]


def test_delete_uses_timestamped_recoverable_trash_name(tmp_path: Path) -> None:
    service, workspace, snapshot_id = prepared_snapshot(tmp_path)

    deleted = service.delete(snapshot_id)

    assert re.fullmatch(
        rf"{re.escape(snapshot_id)}-\d{{8}}T\d{{6}}Z", deleted.location.name
    )
    assert deleted.location.parent == workspace.trash_root


def test_snapshot_workspace_protocol_declares_timestamped_trash_operations() -> None:
    assert hasattr(_SnapshotWorkspace, "move_snapshot_to_timestamped_trash")
    assert hasattr(_SnapshotWorkspace, "restore_snapshot_from_timestamped_trash")


def test_delete_preview_reports_impact_and_delete_moves_snapshot_to_trash(
    tmp_path: Path,
) -> None:
    service, workspace, snapshot_id = prepared_snapshot(tmp_path)

    preview = service.delete_preview(snapshot_id)
    deleted = service.delete(snapshot_id)

    assert preview.file_count >= 7
    assert preview.reclaimable_bytes > 0
    assert deleted.recoverable is True
    assert deleted.location.parent == workspace.trash_root
    assert not workspace.snapshot_paths(snapshot_id).root.exists()
    assert service.list() == []
    with pytest.raises(SnapshotNotFoundError):
        service.detail(snapshot_id)


def test_delete_is_idempotently_rejected_after_index_removal(tmp_path: Path) -> None:
    service, _, snapshot_id = prepared_snapshot(tmp_path)

    service.delete(snapshot_id)

    with pytest.raises(SnapshotNotFoundError):
        service.delete_preview(snapshot_id)
