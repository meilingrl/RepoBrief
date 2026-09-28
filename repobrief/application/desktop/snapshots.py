"""Application services for browsing, exporting, and deleting snapshots."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from repobrief.application.desktop.models import SnapshotRecord

IntegrityStatus = Literal["verified", "unverified", "missing"]
ReportArtifactName = Literal[
    "commits_by_month.png",
    "open_issue_age_distribution.png",
    "commits.csv",
    "open_issues.csv",
    "closed_issues.csv",
    "releases.csv",
    "metrics.json",
    "analysis-metadata.json",
]

REPORT_ARTIFACT_PREFIXES: dict[ReportArtifactName, str] = {
    "commits_by_month.png": "output/",
    "open_issue_age_distribution.png": "output/",
    "commits.csv": "processed/",
    "open_issues.csv": "processed/",
    "closed_issues.csv": "processed/",
    "releases.csv": "processed/",
    "metrics.json": "processed/",
    "analysis-metadata.json": "processed/",
}


class _SnapshotPaths(Protocol):
    root: Path
    manifest: Path


class _SnapshotStore(Protocol):
    def list_snapshots(self) -> list[SnapshotRecord]: ...

    def get_snapshot(self, snapshot_id: str) -> SnapshotRecord | None: ...

    def delete_snapshot(self, snapshot_id: str) -> None: ...


class _SnapshotWorkspace(Protocol):
    def snapshot_paths(self, snapshot_id: str) -> _SnapshotPaths: ...

    def verify_snapshot(self, snapshot_id: str) -> Any: ...

    def read_snapshot_manifest(self, snapshot_id: str) -> dict[str, Any]: ...

    def read_snapshot_report(self, snapshot_id: str) -> str: ...

    def read_snapshot_report_artifact(
        self, snapshot_id: str, artifact: ReportArtifactName
    ) -> tuple[str, bytes]: ...

    def export_snapshot_archive(self, snapshot_id: str) -> Path: ...

    def snapshot_usage(self, snapshot_id: str) -> Any: ...

    def move_snapshot_to_timestamped_trash(self, snapshot_id: str) -> Path: ...

    def restore_snapshot_from_timestamped_trash(
        self, snapshot_id: str, trash_name: str
    ) -> Path: ...


class SnapshotNotFoundError(LookupError):
    """Raised when a snapshot is absent from the durable index."""


class SnapshotIntegrityError(ValueError):
    """Raised when an operation requires verified evidence."""


class SnapshotArtifactNotFoundError(LookupError):
    """Raised when a report does not declare the requested artifact."""


@dataclass(frozen=True)
class SnapshotReport:
    """A verified snapshot report without exposing controlled filesystem paths."""

    snapshot_id: str
    integrity: Literal["verified"]
    markdown: str


@dataclass(frozen=True)
class SnapshotArtifact:
    """One verified report-linked artifact without filesystem paths."""

    snapshot_id: str
    path: str
    content: bytes = field(repr=False)


@dataclass(frozen=True)
class SnapshotInspection:
    """Stable service-level integrity result."""

    snapshot_id: str
    status: IntegrityStatus
    errors: tuple[str, ...] = ()

    @property
    def verified(self) -> bool:
        return self.status == "verified"


@dataclass(frozen=True)
class SnapshotDetail:
    """Snapshot index, controlled paths, manifest, and integrity state."""

    snapshot: SnapshotRecord
    paths: _SnapshotPaths
    manifest: dict[str, Any]
    verification: SnapshotInspection


@dataclass(frozen=True)
class DeletePreview:
    """User-visible impact summary shown before deletion."""

    snapshot_id: str
    file_count: int
    reclaimable_bytes: int


@dataclass(frozen=True)
class DeleteResult:
    """Result of moving a snapshot to recoverable workspace trash."""

    snapshot_id: str
    recoverable: bool
    location: Path


class SnapshotService:
    """Coordinate durable snapshot indexes with controlled workspace operations."""

    def __init__(self, *, store: _SnapshotStore, workspace: _SnapshotWorkspace) -> None:
        self.store = store
        self.workspace = workspace

    def list(self) -> list[SnapshotRecord]:
        """List snapshot indexes in the store's stable newest-first order."""

        return self.store.list_snapshots()

    def detail(self, snapshot_id: str) -> SnapshotDetail:
        """Return a snapshot's manifest and non-destructive integrity state."""

        snapshot = self._snapshot(snapshot_id)
        paths = self.workspace.snapshot_paths(snapshot.id)
        inspection = self.verify(snapshot.id)
        if inspection.status == "missing":
            raise SnapshotNotFoundError(f"snapshot does not exist: {snapshot.id}")
        try:
            manifest = self.workspace.read_snapshot_manifest(snapshot.id)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as error:
            manifest = {}
            inspection = SnapshotInspection(
                snapshot.id, "unverified", inspection.errors + (str(error),)
            )
        if not isinstance(manifest, dict):
            manifest = {}
        return SnapshotDetail(snapshot, paths, manifest, inspection)

    def verify(self, snapshot_id: str) -> SnapshotInspection:
        """Return verified, unverified, or missing without modifying evidence."""

        snapshot = self.store.get_snapshot(snapshot_id)
        if snapshot is None:
            return SnapshotInspection(
                snapshot_id, "missing", ("snapshot index missing",)
            )
        result = self.workspace.verify_snapshot(snapshot.id)
        if result.verified:
            return SnapshotInspection(snapshot.id, "verified")
        root = self.workspace.snapshot_paths(snapshot.id).root
        if not root.exists():
            return SnapshotInspection(snapshot.id, "missing", result.errors)
        return SnapshotInspection(snapshot.id, "unverified", result.errors)

    def export(self, snapshot_id: str) -> Path:
        """Export one verified snapshot as a controlled evidence-only ZIP."""

        snapshot = self._snapshot(snapshot_id)
        inspection = self.verify(snapshot.id)
        if inspection.status != "verified":
            raise SnapshotIntegrityError(
                f"快照校验状态为 {inspection.status}: {snapshot.id}"
            )
        return self.workspace.export_snapshot_archive(snapshot.id)

    def report(self, snapshot_id: str) -> SnapshotReport:
        """Return Markdown only after the immutable snapshot verifies."""

        snapshot = self._snapshot(snapshot_id)
        inspection = self.verify(snapshot.id)
        if inspection.status != "verified":
            raise SnapshotIntegrityError(
                f"快照校验状态为 {inspection.status}: {snapshot.id}"
            )
        try:
            markdown = self.workspace.read_snapshot_report(snapshot.id)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as error:
            raise SnapshotIntegrityError("无法安全读取事实报告") from error
        return SnapshotReport(snapshot.id, "verified", markdown)

    def report_artifact(
        self, snapshot_id: str, artifact: ReportArtifactName
    ) -> SnapshotArtifact:
        """Read one verified artifact from the fixed desktop product contract."""

        snapshot = self._snapshot(snapshot_id)
        inspection = self.verify(snapshot.id)
        if inspection.status != "verified":
            raise SnapshotIntegrityError(
                f"快照校验状态为 {inspection.status}: {snapshot.id}"
            )
        try:
            path, content = self.workspace.read_snapshot_report_artifact(
                snapshot.id, artifact
            )
        except FileNotFoundError as error:
            raise SnapshotArtifactNotFoundError("report artifact not found") from error
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as error:
            raise SnapshotIntegrityError("无法安全读取报告产物") from error
        return SnapshotArtifact(snapshot.id, path, content)

    def delete_preview(self, snapshot_id: str) -> DeletePreview:
        """Calculate deletion impact before moving any evidence."""

        snapshot = self._snapshot(snapshot_id)
        usage = self.workspace.snapshot_usage(snapshot.id)
        return DeletePreview(
            snapshot_id=snapshot.id,
            file_count=usage.file_count,
            reclaimable_bytes=usage.reclaimable_bytes,
        )

    def delete(self, snapshot_id: str) -> DeleteResult:
        """Move evidence to recoverable trash, then remove its live index."""

        snapshot = self._snapshot(snapshot_id)
        location = self.workspace.move_snapshot_to_timestamped_trash(snapshot.id)
        try:
            self.store.delete_snapshot(snapshot.id)
        except Exception:
            self.workspace.restore_snapshot_from_timestamped_trash(
                snapshot.id, location.name
            )
            raise
        return DeleteResult(
            snapshot.id, recoverable=location.exists(), location=location
        )

    def _snapshot(self, snapshot_id: str) -> SnapshotRecord:
        snapshot = self.store.get_snapshot(snapshot_id)
        if snapshot is None:
            raise SnapshotNotFoundError(f"snapshot does not exist: {snapshot_id}")
        return snapshot
