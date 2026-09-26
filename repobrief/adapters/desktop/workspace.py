"""Controlled, immutable desktop evidence workspace."""

from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import math
import os
import re
import stat
import sys
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, Self
from uuid import uuid4

from repobrief.application.desktop.models import SnapshotRecord, TaskRecord
from repobrief.application.models import DatasetSummary, ReportRequest, ReportResult
from repobrief.domain.analysis_rules import format_utc
from repobrief.domain.schemas import (
    ANALYSIS_SCHEMA_VERSION,
    ANALYZER_VERSION,
    EXPECTED_MANIFEST_SCHEMA_VERSION,
    EXPECTED_SELECTION_SCHEMA_VERSION,
    REPOSITORY_RE,
    VALID_COMPLETENESS,
)

DESKTOP_MANIFEST_VERSION = 1
DESKTOP_APP_VERSION = "0.1.0-preview.1"
_MANIFEST_NAME = "snapshot-manifest.json"
_MANAGED_CHILDREN = ("staging", "snapshots", "exports", "trash")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
_SAFE_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_WINDOWS_ABSOLUTE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_SENSITIVE_METADATA_TEXT_RE = re.compile(
    r"\b(?:authorization|bearer|token|secret|password|api[ _-]?key|cookie|"
    r"session|machine|device|hostname|serial)\b",
    re.IGNORECASE,
)
_OPAQUE_CREDENTIAL_RE = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"eyJ[A-Za-z0-9_-]*\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+|"
    r"[A-Za-z0-9_-]{32,})\b"
)
_IPV4_ADDRESS_RE = re.compile(
    r"(?<!\d)(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}"
    r"(?:25[0-5]|2[0-4]\d|1?\d?\d)(?!\d)"
)
_NUMERIC_IDENTIFIER_CANDIDATE_RE = re.compile(r"(?<!\d)[\d ，。；、（）.]+(?!\d)")
_SAFE_METADATA_TEXT_RE = re.compile(
    r"(?:[\u4e00-\u9fff0-9 ，。；、（）]+|Commit|Release|Issue|GitHub|API|HTTP|"
    r"returned|Not|Found|Repository|is|empty|JSON|repository|latest_commit|"
    r"commits|open_issues|closed_issues|releases|sha|committer_date|open|closed|"
    r"state|page|cap|\.)+"
)
_DESKTOP_MANIFEST_FIELDS = frozenset(
    {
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
        "manifest_sha256",
    }
)
_FILE_FIELDS = frozenset({"path", "sha256"})
_LIMIT_FIELDS = frozenset({"name", "reason", "limit", "observed", "dataset"})
_ANALYSIS_METADATA_FIELDS = frozenset(
    {
        "analysis_schema_version",
        "analyzer_version",
        "analysis_id",
        "created_at",
        "status",
        "repository",
        "branch",
        "snapshot_id",
        "requested_from",
        "requested_to_exclusive",
        "collected_at",
        "data_source",
        "raw_manifest_schema_version",
        "raw_hashes",
        "actual_budget",
        "triggered_limits",
        "input",
        "datasets",
        "csv_files",
        "metrics",
        "artifacts",
    }
)
_ANALYSIS_INPUT_FIELDS = frozenset({"manifest", "manifest_sha256", "selection_sha256"})
_ANALYSIS_DATASET_FIELDS = frozenset(
    {
        "collection_completeness",
        "effective_completeness",
        "raw_records",
        "output_records",
        "excluded_counts",
        "field_missing_counts",
        "limitation_notes",
        "pages_fetched",
        "actual_from",
        "actual_to",
    }
)
_CSV_FILE_FIELDS = frozenset({"path", "rows", "columns", "sha256"})
_METRICS_FIELDS = frozenset({"path", "sha256"})
_REPORT_ARTIFACT_FIELDS = frozenset({"path", "generated"})
_CHART_ARTIFACT_FIELDS = frozenset({"path", "generated", "status", "sha256", "note"})
_CHART_ARTIFACT_NAMES = frozenset({"commits_by_month", "open_issue_age_distribution"})
_DIRECTORY_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
)
_FILE_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
_WRITE_FILE_FLAGS = (
    os.O_WRONLY
    | os.O_CREAT
    | os.O_EXCL
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
)
_RENAME_EXCL = 0x00000004
_RENAME_NOFOLLOW_ANY = 0x00000010
_RENAME_NOREPLACE = 0x00000001


class WorkspaceIntegrityError(ValueError):
    """Raised when a workspace input or manifest cannot be trusted."""


@dataclass(frozen=True)
class SnapshotPaths:
    """Controlled paths belonging to one generated snapshot."""

    id: str
    root: Path
    manifest: Path


@dataclass(frozen=True)
class SnapshotVerification:
    """Non-destructive result of checking one published snapshot."""

    id: str
    verified: bool
    errors: tuple[str, ...] = ()


@dataclass(frozen=True)
class SnapshotUsage:
    """Bounded, non-secret impact summary for recoverable deletion."""

    id: str
    file_count: int
    reclaimable_bytes: int


@dataclass(frozen=True)
class _ValidatedManifest:
    """Validated, side-effect-free view of a desktop manifest."""

    snapshot_id: str
    files: tuple[tuple[str, str], ...]


def _path_exists_no_follow(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _descriptor_operations_available() -> bool:
    """Return whether the no-follow descriptor primitives are available."""

    if not bool(
        getattr(os, "O_DIRECTORY", 0)
        and getattr(os, "O_NOFOLLOW", 0)
        and hasattr(os, "fchmod")
        and os.open in os.supports_dir_fd
        and os.mkdir in os.supports_dir_fd
        and os.rename in os.supports_dir_fd
        and os.stat in os.supports_dir_fd
        and os.stat in os.supports_follow_symlinks
        and os.unlink in os.supports_dir_fd
        and os.rmdir in os.supports_dir_fd
        and os.listdir in os.supports_fd
    ):
        return False
    if sys.platform == "darwin":
        return hasattr(ctypes.CDLL(None), "renameatx_np")
    if sys.platform.startswith("linux"):
        return hasattr(ctypes.CDLL(None), "renameat2")
    return False


def _require_descriptor_operations() -> None:
    if not _descriptor_operations_available():
        raise OSError(
            errno.ENOTSUP, "descriptor-relative no-follow operations unavailable"
        )


def _identity(value: os.stat_result) -> tuple[int, int]:
    return value.st_dev, value.st_ino


def _reject_duplicate_json_keys(
    pairs: list[tuple[str, Any]],
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise WorkspaceIntegrityError("JSON 对象包含重复键")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> Any:
    raise WorkspaceIntegrityError(f"JSON 不允许非标准数值：{value}")


def _parse_json_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        raise WorkspaceIntegrityError("JSON 数值必须是有限值")
    return parsed


def _absolute_path(path: Path) -> Path:
    return Path(os.path.abspath(os.fspath(Path(path).expanduser())))


def _open_directory_path(path: Path) -> int:
    _require_descriptor_operations()
    requested = _absolute_path(path)
    current_fd = os.open(requested.anchor, _DIRECTORY_FLAGS)
    try:
        for name in requested.parts[1:]:
            next_fd: int | None = None
            try:
                next_fd = os.open(name, _DIRECTORY_FLAGS, dir_fd=current_fd)
                opened = os.fstat(next_fd)
                named = os.stat(name, dir_fd=current_fd, follow_symlinks=False)
                if (
                    not stat.S_ISDIR(opened.st_mode)
                    or not stat.S_ISDIR(named.st_mode)
                    or _identity(opened) != _identity(named)
                ):
                    raise OSError(errno.ESTALE, "directory changed while opening")
            except OSError:
                if next_fd is not None:
                    os.close(next_fd)
                raise
            os.close(current_fd)
            current_fd = next_fd
        return current_fd
    except OSError:
        os.close(current_fd)
        raise


def _open_or_create_directory_path(path: Path, label: str) -> tuple[int, Path]:
    """Create a path through directory descriptors and return its stable FD."""

    requested = _absolute_path(path)
    while True:
        try:
            current_fd = os.open(requested.anchor, _DIRECTORY_FLAGS)
            break
        except InterruptedError:
            continue
        except OSError as error:
            raise WorkspaceIntegrityError(f"{label} 父目录不可安全打开") from error

    try:
        for name in requested.parts[1:]:
            try:
                os.mkdir(name, 0o700, dir_fd=current_fd)
            except FileExistsError:
                pass
            next_fd: int | None = None
            try:
                next_fd = os.open(name, _DIRECTORY_FLAGS, dir_fd=current_fd)
                opened = os.fstat(next_fd)
                named = os.stat(name, dir_fd=current_fd, follow_symlinks=False)
                if (
                    not stat.S_ISDIR(opened.st_mode)
                    or not stat.S_ISDIR(named.st_mode)
                    or _identity(opened) != _identity(named)
                ):
                    raise WorkspaceIntegrityError(f"{label} 不是受控目录")
            except (OSError, WorkspaceIntegrityError):
                if next_fd is not None:
                    os.close(next_fd)
                raise
            os.close(current_fd)
            current_fd = next_fd
        named_path = requested.lstat()
        if not stat.S_ISDIR(named_path.st_mode) or _identity(named_path) != _identity(
            os.fstat(current_fd)
        ):
            raise WorkspaceIntegrityError(f"{label} 不是受控目录")
        validation_fd = _open_directory_path(requested)
        try:
            if _identity(os.fstat(validation_fd)) != _identity(os.fstat(current_fd)):
                raise WorkspaceIntegrityError(f"{label} 不是受控目录")
        finally:
            os.close(validation_fd)
        return current_fd, requested
    except WorkspaceIntegrityError:
        os.close(current_fd)
        raise
    except OSError as error:
        os.close(current_fd)
        raise WorkspaceIntegrityError(f"{label} 不可安全创建") from error


def _entry_exists_at(parent_fd: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    except OSError as error:
        raise WorkspaceIntegrityError(f"文件系统条目不可用：{name}") from error
    return True


def _close_descriptor_quietly(descriptor: int | None) -> None:
    if descriptor is None:
        return
    try:
        os.close(descriptor)
    except OSError:
        pass


def _rename_no_replace_at(
    source_parent_fd: int,
    source_name: str,
    destination_parent_fd: int,
    destination_name: str,
    *,
    destination: Path,
) -> None:
    """Atomically rename relative to open parents without replacing a target."""

    _require_descriptor_operations()
    if "/" in source_name or "/" in destination_name:
        raise OSError(errno.EINVAL, "rename names must be single path components")
    source_bytes = os.fsencode(source_name)
    destination_bytes = os.fsencode(destination_name)
    if sys.platform == "darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        try:
            renameatx_np = libc.renameatx_np
        except AttributeError as error:
            raise OSError(
                errno.ENOTSUP, "atomic no-replace rename is unavailable"
            ) from error
        renameatx_np.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        ]
        renameatx_np.restype = ctypes.c_int
        flags = _RENAME_EXCL | _RENAME_NOFOLLOW_ANY
        if (
            renameatx_np(
                source_parent_fd,
                source_bytes,
                destination_parent_fd,
                destination_bytes,
                flags,
            )
            != 0
        ):
            error_number = ctypes.get_errno()
            raise OSError(error_number, os.strerror(error_number), destination)
        return
    if sys.platform.startswith("linux"):
        libc = ctypes.CDLL(None, use_errno=True)
        try:
            renameat2 = libc.renameat2
        except AttributeError as error:
            raise OSError(
                errno.ENOTSUP, "atomic no-replace rename is unavailable"
            ) from error
        renameat2.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        ]
        renameat2.restype = ctypes.c_int
        if (
            renameat2(
                source_parent_fd,
                source_bytes,
                destination_parent_fd,
                destination_bytes,
                _RENAME_NOREPLACE,
            )
            != 0
        ):
            error_number = ctypes.get_errno()
            raise OSError(error_number, os.strerror(error_number), destination)
        return
    raise OSError(errno.ENOTSUP, "atomic no-replace rename is unavailable")


def _rename_no_replace(
    source: Path,
    destination: Path,
    *,
    source_parent_fd: int | None = None,
    destination_parent_fd: int | None = None,
    source_name: str | None = None,
    destination_name: str | None = None,
) -> None:
    """Rename using checked parent descriptors and refuse an existing target."""

    if source_parent_fd is None or destination_parent_fd is None:
        raise OSError(
            errno.ENOTSUP,
            "descriptor-relative no-replace rename requires parent descriptors",
        )
    _rename_no_replace_at(
        source_parent_fd,
        source_name or source.name,
        destination_parent_fd,
        destination_name or destination.name,
        destination=destination,
    )


class DesktopWorkspace:
    """Own all desktop evidence paths below one caller-selected root."""

    def __init__(self, root: Path) -> None:
        self._root_fd: int | None = None
        self._root_identity: tuple[int, int] | None = None
        self._managed_root_fds: dict[str, int] = {}
        self._managed_root_identities: dict[str, tuple[int, int]] = {}
        try:
            _require_descriptor_operations()
        except OSError as error:
            raise WorkspaceIntegrityError(
                "桌面工作区缺少安全的描述符操作支持"
            ) from error

        try:
            requested_root = Path(root).expanduser().absolute()
            self._root_fd, self.root = _open_or_create_directory_path(
                requested_root, "workspace root"
            )
            self._root_identity = _identity(os.fstat(self._root_fd))
            self.staging_root = self.root / "staging"
            self.snapshots_root = self.root / "snapshots"
            self.exports_root = self.root / "exports"
            self.trash_root = self.root / "trash"
            for name in _MANAGED_CHILDREN:
                try:
                    entry = os.stat(
                        name,
                        dir_fd=self._root_fd,
                        follow_symlinks=False,
                    )
                except FileNotFoundError:
                    os.mkdir(name, 0o700, dir_fd=self._root_fd)
                except OSError as error:
                    raise WorkspaceIntegrityError(
                        f"managed {name} root 不可用"
                    ) from error
                else:
                    if stat.S_ISLNK(entry.st_mode):
                        raise WorkspaceIntegrityError(
                            f"managed {name} root 不得是符号链接"
                        )
                    if not stat.S_ISDIR(entry.st_mode):
                        raise WorkspaceIntegrityError(
                            f"managed {name} root 必须是普通目录"
                        )
                managed_fd = self._open_directory_at(
                    self._root_fd, name, f"managed {name} root"
                )
                self._managed_root_fds[name] = managed_fd
                self._managed_root_identities[name] = _identity(os.fstat(managed_fd))
            self._assert_managed_roots()
        except Exception:
            self._close_descriptors()
            raise

    def __del__(self) -> None:
        self.close()

    def __enter__(self) -> Self:
        self._assert_managed_roots()
        return self

    def __exit__(
        self,
        _exc_type: object,
        _exc_value: object,
        _traceback: object,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Release all workspace-owned descriptors; repeated calls are harmless."""

        self._close_descriptors()

    def _close_descriptors(self) -> None:
        """Close owned descriptors without allowing cleanup to escape."""

        managed = getattr(self, "_managed_root_fds", {})
        for descriptor in list(managed.values()):
            _close_descriptor_quietly(descriptor)
        managed.clear()
        root_fd = getattr(self, "_root_fd", None)
        if root_fd is not None:
            _close_descriptor_quietly(root_fd)
            self._root_fd = None

    def task_staging(self, task_id: str) -> Path:
        """Return the controlled staging directory for one opaque task ID."""

        task_id = self._validate_id(task_id, "task ID")
        self._assert_managed_roots()
        path = self.staging_root / task_id
        created = False
        try:
            with self._managed_root_fd("staging") as staging_parent_fd:
                try:
                    os.mkdir(task_id, 0o700, dir_fd=staging_parent_fd)
                    created = True
                except FileExistsError:
                    pass
                task_fd = self._open_directory_at(
                    staging_parent_fd, task_id, "task staging"
                )
                try:
                    self._require_entry_matches_fd(
                        staging_parent_fd, task_id, task_fd, "task staging"
                    )
                    self._require_same_managed_root_fd("staging", staging_parent_fd)
                finally:
                    os.close(task_fd)
        except WorkspaceIntegrityError:
            raise
        except OSError as error:
            raise WorkspaceIntegrityError("无法创建受控任务 staging 目录") from error
        if created:
            self._assert_managed_roots()
        return path

    def report_request_for(self, task: TaskRecord) -> ReportRequest:
        """Build a report request whose storage roots belong only to one task."""

        task_id = self._validate_id(task.id, "task ID")
        staging = self.task_staging(task_id)
        return ReportRequest(
            repository=task.request.repository,
            requested_from=task.request.requested_from,
            requested_to_exclusive=task.request.requested_to_exclusive,
            data_dir=staging,
            processed_dir=staging / "processed",
            output_dir=staging / "output",
            branch=task.request.branch,
            max_pages=task.request.max_pages,
        )

    def manifest_for(
        self,
        task: TaskRecord,
        result: ReportResult,
        staging_dir: Path,
    ) -> dict[str, object]:
        """Derive publication facts from the task's controlled evidence only."""

        task_id = self._validate_id(task.id, "task ID")
        staging = self._validate_staging_path(task_id, staging_dir)
        raw_root = staging / "raw"
        processed_root = staging / "processed"
        output_root = staging / "output"
        selection_under_raw = self._result_relative_to_root(
            result.selection_path, raw_root, "selection"
        )
        if len(PurePosixPath(selection_under_raw).parts) != 1:
            raise WorkspaceIntegrityError("selection 必须位于受控 raw 根目录")
        selection_relative = (PurePosixPath("raw") / selection_under_raw).as_posix()
        processed_under_root = self._result_relative_to_root(
            result.processed_dir, processed_root, "processed result"
        )
        processed_relative = (
            PurePosixPath("processed") / processed_under_root
        ).as_posix()
        report_under_root = self._result_relative_to_root(
            result.report_path, output_root, "report"
        )
        report_relative = (PurePosixPath("output") / report_under_root).as_posix()
        metadata_relative = (
            PurePosixPath(processed_relative) / "analysis-metadata.json"
        ).as_posix()

        try:
            self._assert_managed_roots()
            with self._managed_root_fd("staging") as staging_parent_fd:
                staging_fd = self._open_directory_at(
                    staging_parent_fd, task_id, "task staging"
                )
                try:
                    self._require_entry_matches_fd(
                        staging_parent_fd, task_id, staging_fd, "task staging"
                    )
                    self._require_same_managed_root_fd("staging", staging_parent_fd)

                    selection = self._read_json_relative_fd(
                        staging_fd, selection_relative, "selection"
                    )
                    selection_manifest = self._safe_relative_path(
                        selection.get("manifest")
                    )
                    raw_manifest_relative = (
                        PurePosixPath("raw") / selection_manifest
                    ).as_posix()
                    raw_manifest = self._read_json_relative_fd(
                        staging_fd, raw_manifest_relative, "raw manifest"
                    )
                    self._verify_raw_manifest_files(
                        staging_fd, raw_manifest_relative, raw_manifest
                    )
                    metadata = self._read_json_relative_fd(
                        staging_fd, metadata_relative, "analysis metadata"
                    )
                    self._validate_analysis_metadata_schema(metadata)
                    manifest = self._manifest_from_controlled_metadata(
                        task,
                        raw_manifest,
                        metadata,
                    )
                    self._require_report_result_matches_metadata(
                        result,
                        metadata,
                        selection,
                        raw_manifest,
                        staging_fd=staging_fd,
                        selection_relative=selection_relative,
                        raw_manifest_relative=raw_manifest_relative,
                        processed_under_root=processed_under_root,
                        report_under_root=report_under_root,
                    )

                    actual_files, actual_directories, _ = self._inventory_tree_fd(
                        staging_fd
                    )
                    if (
                        _MANIFEST_NAME in actual_files
                        or _MANIFEST_NAME in actual_directories
                    ):
                        raise WorkspaceIntegrityError(
                            "staging 不得预先包含保留 manifest 文件"
                        )
                    allowed_roots = {"raw", "processed", "output"}
                    if any(
                        PurePosixPath(relative).parts[0] not in allowed_roots
                        for relative in actual_files | actual_directories
                    ):
                        raise WorkspaceIntegrityError(
                            "staging 包含受控报告根目录外的文件"
                        )
                    for required in ("raw", "processed", "output"):
                        if required not in actual_directories:
                            raise WorkspaceIntegrityError("staging 缺少受控报告根目录")
                    required_results = {
                        selection_relative,
                        metadata_relative,
                        report_relative,
                    }
                    if not required_results.issubset(actual_files):
                        raise WorkspaceIntegrityError(
                            "report 结果未保留在受控 staging 中"
                        )
                    metadata_bytes = self._read_relative_bytes_fd(
                        staging_fd, metadata_relative
                    )
                    metadata = self._decode_json_object(
                        metadata_bytes, "analysis metadata"
                    )
                    metadata_sha256 = hashlib.sha256(metadata_bytes).hexdigest()
                    self._validate_analysis_metadata_schema(metadata)
                    manifest = self._manifest_from_controlled_metadata(
                        task,
                        raw_manifest,
                        metadata,
                    )
                    manifest["files"] = [
                        {
                            "path": relative,
                            "sha256": (
                                metadata_sha256
                                if relative == metadata_relative
                                else self._sha256_relative_file_fd(staging_fd, relative)
                            ),
                        }
                        for relative in sorted(actual_files)
                    ]
                    self._require_report_result_matches_metadata(
                        result,
                        metadata,
                        selection,
                        raw_manifest,
                        staging_fd=staging_fd,
                        selection_relative=selection_relative,
                        raw_manifest_relative=raw_manifest_relative,
                        processed_under_root=processed_under_root,
                        report_under_root=report_under_root,
                    )
                    self._verify_raw_manifest_files(
                        staging_fd, raw_manifest_relative, raw_manifest
                    )
                    self._verify_analysis_input_hashes(
                        staging_fd,
                        metadata["input"],
                        selection_relative,
                        raw_manifest_relative,
                    )
                    self._validate_staging_evidence(
                        staging, manifest, root_fd=staging_fd
                    )
                    self._require_entry_matches_fd(
                        staging_parent_fd, task_id, staging_fd, "task staging"
                    )
                    self._require_same_managed_root_fd("staging", staging_parent_fd)
                    return manifest
                finally:
                    _close_descriptor_quietly(staging_fd)
        except WorkspaceIntegrityError:
            raise
        except OSError as error:
            raise WorkspaceIntegrityError("无法安全读取 task staging") from error

    def discard_staging(self, task_id: str) -> None:
        """Atomically hand one staging tree to controlled recoverable trash."""

        task_id = self._validate_id(task_id, "task ID")
        self._assert_managed_roots()
        try:
            with (
                self._managed_root_fd("staging") as staging_parent_fd,
                self._managed_root_fd("trash") as trash_fd,
            ):
                try:
                    details = os.stat(
                        task_id,
                        dir_fd=staging_parent_fd,
                        follow_symlinks=False,
                    )
                except FileNotFoundError:
                    return
                except OSError as error:
                    raise WorkspaceIntegrityError(
                        "task staging 不可安全打开"
                    ) from error
                if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
                    raise WorkspaceIntegrityError("task staging 不是受控目录")
                staging_fd = self._open_directory_at(
                    staging_parent_fd, task_id, "task staging"
                )
                try:
                    self._require_entry_matches_fd(
                        staging_parent_fd, task_id, staging_fd, "task staging"
                    )
                    self._preflight_removable_tree_at(
                        staging_parent_fd,
                        task_id,
                        expected_identity=_identity(details),
                    )
                    self._require_entry_matches_fd(
                        staging_parent_fd, task_id, staging_fd, "task staging"
                    )
                    self._require_same_managed_root_fd("staging", staging_parent_fd)
                    self._require_same_managed_root_fd("trash", trash_fd)
                    discarded_name = f"staging-{task_id}-{uuid4().hex}"
                    _rename_no_replace_at(
                        staging_parent_fd,
                        task_id,
                        trash_fd,
                        discarded_name,
                        destination=self.trash_root / discarded_name,
                    )
                finally:
                    _close_descriptor_quietly(staging_fd)
        except WorkspaceIntegrityError:
            raise
        except OSError as error:
            raise WorkspaceIntegrityError("无法安全清理 task staging") from error

    def publish_snapshot(
        self, task_id: str, staging: Path, manifest: dict[str, object]
    ) -> SnapshotRecord:
        """Validate, seal, verify, and atomically publish one new snapshot."""

        task_id = self._validate_id(task_id, "task ID")
        self._assert_managed_roots()
        staging_path = self._validate_staging_path(task_id, staging)
        snapshot_id = str(uuid4())
        final = self.snapshots_root / snapshot_id
        try:
            with self._managed_root_fd("staging") as staging_parent_fd:
                staging_fd = self._open_directory_at(
                    staging_parent_fd, task_id, "task staging"
                )
                manifest_identity: tuple[int, int] | None = None
                finalization_started = False
                committed = False
                try:
                    files = self._validate_staging_evidence(
                        staging_path, manifest, root_fd=staging_fd
                    )
                    desktop_manifest = self._desktop_manifest(
                        task_id=task_id,
                        snapshot_id=snapshot_id,
                        manifest=manifest,
                        files=files,
                    )
                    self._validate_desktop_manifest(
                        desktop_manifest,
                        expected_snapshot_id=snapshot_id,
                        expected_task_id=task_id,
                    )
                    manifest_path = staging_path / _MANIFEST_NAME
                    manifest_identity = self._atomic_write_json(
                        manifest_path,
                        desktop_manifest,
                        parent_fd=staging_fd,
                        name=_MANIFEST_NAME,
                    )
                    loaded, manifest_bytes = self._read_manifest_fd(staging_fd)
                    _, _, initial_tree_state = self._inventory_tree_fd(staging_fd)
                    verification = self._verify_directory_fd(
                        staging_fd,
                        loaded,
                        expected_snapshot_id=snapshot_id,
                        expected_task_id=task_id,
                        manifest_bytes=manifest_bytes,
                    )
                    if not verification.verified:
                        raise WorkspaceIntegrityError("发布前快照校验失败")

                    self._assert_managed_roots()
                    with self._managed_root_fd("snapshots") as snapshots_fd:
                        self._require_same_managed_root_fd("staging", staging_parent_fd)
                        self._require_entry_matches_fd(
                            staging_parent_fd,
                            task_id,
                            staging_fd,
                            "task staging",
                        )
                        if _entry_exists_at(snapshots_fd, snapshot_id):
                            raise WorkspaceIntegrityError("生成的快照 ID 已存在")

                        finalization_started = True
                        self._finalize_tree_read_only_fd(staging_fd)
                        final_verification = self._verify_directory_fd(
                            staging_fd,
                            loaded,
                            expected_snapshot_id=snapshot_id,
                            expected_task_id=task_id,
                            manifest_bytes=manifest_bytes,
                            expected_tree_state=initial_tree_state,
                        )
                        if not final_verification.verified:
                            raise WorkspaceIntegrityError(
                                "提交边界的发布前快照校验失败"
                            )
                        self._require_same_managed_root_fd("staging", staging_parent_fd)
                        self._require_entry_matches_fd(
                            staging_parent_fd,
                            task_id,
                            staging_fd,
                            "task staging",
                        )
                        self._rename_finalized_tree_no_replace(
                            staging_fd,
                            staging_path,
                            final,
                            source_parent_fd=staging_parent_fd,
                            destination_parent_fd=snapshots_fd,
                            source_name=task_id,
                            destination_name=snapshot_id,
                            require_read_only=True,
                        )
                        committed = True
                except WorkspaceIntegrityError:
                    raise
                except OSError as error:
                    raise WorkspaceIntegrityError("无法原子发布桌面快照") from error
                finally:
                    if not committed and finalization_started:
                        self._best_effort_make_tree_owner_writable_fd(staging_fd)
                    if not committed and manifest_identity is not None:
                        self._best_effort_unlink_at_if_same(
                            staging_fd, _MANIFEST_NAME, manifest_identity
                        )
                    _close_descriptor_quietly(staging_fd)
        except WorkspaceIntegrityError:
            raise
        except OSError as error:
            raise WorkspaceIntegrityError("无法原子发布桌面快照") from error
        return SnapshotRecord(
            task_id=task_id,
            verified=True,
            created_at=datetime.now(timezone.utc),
            id=snapshot_id,
        )

    def verify_snapshot(self, snapshot_id: str) -> SnapshotVerification:
        """Verify a snapshot without deleting or modifying it."""

        snapshot_id = self._validate_id(snapshot_id, "snapshot ID")
        try:
            self._assert_managed_roots()
            with self._managed_root_fd("snapshots") as snapshots_fd:
                snapshot_fd = self._open_directory_at(
                    snapshots_fd, snapshot_id, "snapshot"
                )
                try:
                    self._require_entry_matches_fd(
                        snapshots_fd, snapshot_id, snapshot_fd, "snapshot"
                    )
                    manifest, manifest_bytes = self._read_manifest_fd(snapshot_fd)
                    verification = self._verify_directory_fd(
                        snapshot_fd,
                        manifest,
                        expected_snapshot_id=snapshot_id,
                        manifest_bytes=manifest_bytes,
                    )
                    self._require_entry_matches_fd(
                        snapshots_fd, snapshot_id, snapshot_fd, "snapshot"
                    )
                    self._require_same_managed_root_fd("snapshots", snapshots_fd)
                    return verification
                finally:
                    os.close(snapshot_fd)
        except (WorkspaceIntegrityError, OSError, UnicodeError, json.JSONDecodeError):
            return SnapshotVerification(
                snapshot_id, False, ("snapshot manifest or evidence invalid",)
            )

    def read_snapshot_manifest(self, snapshot_id: str) -> dict[str, Any]:
        """Read one snapshot manifest through the controlled descriptor boundary."""

        snapshot_id = self._validate_id(snapshot_id, "snapshot ID")
        self._assert_managed_roots()
        try:
            with self._managed_root_fd("snapshots") as snapshots_fd:
                snapshot_fd = self._open_directory_at(
                    snapshots_fd, snapshot_id, "snapshot"
                )
                try:
                    self._require_entry_matches_fd(
                        snapshots_fd, snapshot_id, snapshot_fd, "snapshot"
                    )
                    manifest, _ = self._read_manifest_fd(snapshot_fd)
                    self._require_entry_matches_fd(
                        snapshots_fd, snapshot_id, snapshot_fd, "snapshot"
                    )
                    return manifest
                finally:
                    _close_descriptor_quietly(snapshot_fd)
        except (WorkspaceIntegrityError, OSError, UnicodeError, json.JSONDecodeError):
            raise WorkspaceIntegrityError("无法安全读取快照 manifest") from None

    def read_snapshot_report(self, snapshot_id: str) -> str:
        """Read the sole declared Markdown report from a verified snapshot."""

        snapshot_id = self._validate_id(snapshot_id, "snapshot ID")
        self._assert_managed_roots()
        try:
            with self._managed_root_fd("snapshots") as snapshots_fd:
                snapshot_fd = self._open_directory_at(
                    snapshots_fd, snapshot_id, "snapshot"
                )
                try:
                    self._require_entry_matches_fd(
                        snapshots_fd, snapshot_id, snapshot_fd, "snapshot"
                    )
                    manifest, manifest_bytes = self._read_manifest_fd(snapshot_fd)
                    verification = self._verify_directory_fd(
                        snapshot_fd,
                        manifest,
                        expected_snapshot_id=snapshot_id,
                        manifest_bytes=manifest_bytes,
                    )
                    if not verification.verified:
                        raise WorkspaceIntegrityError("不能读取未通过校验的快照")
                    report_relative = self._report_path_from_manifest(manifest)
                    report = self._read_relative_bytes_fd(
                        snapshot_fd, report_relative
                    )
                    expected_hash = self._manifest_file_hash(manifest, report_relative)
                    if hashlib.sha256(report).hexdigest() != expected_hash:
                        raise WorkspaceIntegrityError("事实报告哈希不匹配")
                    self._require_entry_matches_fd(
                        snapshots_fd, snapshot_id, snapshot_fd, "snapshot"
                    )
                    return report.decode("utf-8")
                finally:
                    _close_descriptor_quietly(snapshot_fd)
        except (WorkspaceIntegrityError, OSError, UnicodeError, json.JSONDecodeError):
            raise WorkspaceIntegrityError("无法安全读取事实报告") from None

    def read_snapshot_report_artifact(
        self, snapshot_id: str, reference: str
    ) -> tuple[str, bytes]:
        """Read a verified report-relative image or traceability artifact only."""

        snapshot_id = self._validate_id(snapshot_id, "snapshot ID")
        self._assert_managed_roots()
        try:
            with self._managed_root_fd("snapshots") as snapshots_fd:
                snapshot_fd = self._open_directory_at(
                    snapshots_fd, snapshot_id, "snapshot"
                )
                try:
                    self._require_entry_matches_fd(
                        snapshots_fd, snapshot_id, snapshot_fd, "snapshot"
                    )
                    manifest, manifest_bytes = self._read_manifest_fd(snapshot_fd)
                    verification = self._verify_directory_fd(
                        snapshot_fd,
                        manifest,
                        expected_snapshot_id=snapshot_id,
                        manifest_bytes=manifest_bytes,
                    )
                    if not verification.verified:
                        raise WorkspaceIntegrityError("不能读取未通过校验的快照")
                    report_relative = self._report_path_from_manifest(manifest)
                    artifact_relative = self._resolve_report_reference(
                        report_relative, reference
                    )
                    if not artifact_relative.startswith(("output/", "processed/")):
                        raise FileNotFoundError("report artifact not found")
                    expected_hash = self._manifest_file_hash(
                        manifest, artifact_relative
                    )
                    content = self._read_relative_bytes_fd(
                        snapshot_fd, artifact_relative
                    )
                    if hashlib.sha256(content).hexdigest() != expected_hash:
                        raise WorkspaceIntegrityError("报告产物哈希不匹配")
                    self._require_entry_matches_fd(
                        snapshots_fd, snapshot_id, snapshot_fd, "snapshot"
                    )
                    return artifact_relative, content
                finally:
                    _close_descriptor_quietly(snapshot_fd)
        except FileNotFoundError:
            raise
        except (WorkspaceIntegrityError, OSError, UnicodeError, json.JSONDecodeError):
            raise WorkspaceIntegrityError("无法安全读取报告产物") from None

    def snapshot_paths(self, snapshot_id: str) -> SnapshotPaths:
        """Return paths derived only from a validated opaque snapshot ID."""

        snapshot_id = self._validate_id(snapshot_id, "snapshot ID")
        root = self.snapshots_root / snapshot_id
        return SnapshotPaths(snapshot_id, root, root / _MANIFEST_NAME)

    @staticmethod
    def _report_path_from_manifest(manifest: dict[str, Any]) -> str:
        report_paths = [
            item["path"]
            for item in manifest["files"]
            if isinstance(item, dict)
            and isinstance(item.get("path"), str)
            and item["path"].startswith("output/")
            and item["path"].endswith("/report.md")
        ]
        if len(report_paths) != 1:
            raise WorkspaceIntegrityError("快照缺少唯一事实报告")
        return report_paths[0]

    @staticmethod
    def _manifest_file_hash(manifest: dict[str, Any], relative: str) -> str:
        for item in manifest["files"]:
            if isinstance(item, dict) and item.get("path") == relative:
                digest = item.get("sha256")
                if isinstance(digest, str):
                    return digest
        raise FileNotFoundError("report artifact not found")

    @classmethod
    def _resolve_report_reference(cls, report_relative: str, reference: str) -> str:
        if (
            not isinstance(reference, str)
            or not reference
            or len(reference) > 512
            or cls._contains_control(reference)
            or "\\" in reference
            or reference.startswith("/")
            or _WINDOWS_ABSOLUTE_RE.match(reference)
            or "://" in reference
            or "?" in reference
            or "#" in reference
        ):
            raise FileNotFoundError("report artifact not found")
        parts = list(PurePosixPath(report_relative).parent.parts)
        for part in reference.split("/"):
            if part in {"", "."}:
                raise FileNotFoundError("report artifact not found")
            if part == "..":
                if not parts:
                    raise FileNotFoundError("report artifact not found")
                parts.pop()
            else:
                parts.append(part)
        relative = PurePosixPath(*parts).as_posix()
        try:
            return cls._safe_relative_path(relative)
        except WorkspaceIntegrityError:
            raise FileNotFoundError("report artifact not found") from None

    def export_snapshot(self, snapshot_id: str) -> Path:
        """Copy exactly one verified manifest inventory into a controlled export."""

        snapshot_id = self._validate_id(snapshot_id, "snapshot ID")
        self._assert_managed_roots()
        verification = self.verify_snapshot(snapshot_id)
        if not verification.verified:
            raise WorkspaceIntegrityError("不能导出未通过校验的快照")

        self._assert_managed_roots()
        source = self.snapshot_paths(snapshot_id).root
        destination = self.exports_root / snapshot_id
        temporary_name = f".{snapshot_id}.tmp-{uuid4().hex}"
        temporary = self.exports_root / temporary_name
        temporary_created = False
        temporary_identity: tuple[int, int] | None = None
        finalization_started = False
        published = False
        try:
            with (
                self._managed_root_fd("snapshots") as snapshots_fd,
                self._managed_root_fd("exports") as exports_fd,
            ):
                source_fd: int | None = None
                temporary_fd: int | None = None
                try:
                    source_fd = self._open_directory_at(
                        snapshots_fd, snapshot_id, "snapshot"
                    )
                    self._require_entry_matches_fd(
                        snapshots_fd, snapshot_id, source_fd, "snapshot"
                    )
                    if _entry_exists_at(exports_fd, snapshot_id):
                        raise WorkspaceIntegrityError("导出目录已存在，不覆盖既有导出")
                    os.mkdir(temporary_name, 0o700, dir_fd=exports_fd)
                    temporary_created = True
                    temporary_fd = self._open_directory_at(
                        exports_fd, temporary_name, "temporary export"
                    )
                    temporary_identity = _identity(os.fstat(temporary_fd))
                    self._require_entry_matches_fd(
                        exports_fd,
                        temporary_name,
                        temporary_fd,
                        "temporary export",
                    )

                    manifest, manifest_bytes = self._read_manifest_fd(source_fd)
                    validated = self._validate_desktop_manifest(
                        manifest, expected_snapshot_id=snapshot_id
                    )
                    source_verification = self._verify_directory_fd(
                        source_fd,
                        manifest,
                        expected_snapshot_id=snapshot_id,
                        manifest_bytes=manifest_bytes,
                    )
                    if not source_verification.verified:
                        raise WorkspaceIntegrityError("导出前快照校验失败")

                    self._write_new_file_at(
                        temporary_fd, _MANIFEST_NAME, manifest_bytes
                    )
                    for relative, expected_hash in validated.files:
                        parts = PurePosixPath(relative).parts
                        destination_file = temporary.joinpath(*parts)
                        destination_parent_fd = self._open_or_create_directory_path_at(
                            temporary_fd, parts[:-1], "temporary export"
                        )
                        try:
                            self._copy_verified_file(
                                source,
                                relative,
                                destination_file,
                                expected_hash=expected_hash,
                                source_root_fd=source_fd,
                                destination_parent_fd=destination_parent_fd,
                                destination_name=parts[-1],
                            )
                        finally:
                            os.close(destination_parent_fd)

                    final_source_verification = self._verify_directory_fd(
                        source_fd,
                        manifest,
                        expected_snapshot_id=snapshot_id,
                        manifest_bytes=manifest_bytes,
                    )
                    if not final_source_verification.verified:
                        raise WorkspaceIntegrityError("导出时快照内容发生变化")
                    exported_manifest, exported_bytes = self._read_manifest_fd(
                        temporary_fd
                    )
                    _, _, temporary_tree_state = self._inventory_tree_fd(temporary_fd)
                    temporary_verification = self._verify_directory_fd(
                        temporary_fd,
                        exported_manifest,
                        expected_snapshot_id=snapshot_id,
                        manifest_bytes=exported_bytes,
                    )
                    if not temporary_verification.verified:
                        raise WorkspaceIntegrityError("临时导出校验失败")

                    self._assert_managed_roots()
                    self._require_entry_matches_fd(
                        snapshots_fd, snapshot_id, source_fd, "snapshot"
                    )
                    self._require_entry_matches_fd(
                        exports_fd,
                        temporary_name,
                        temporary_fd,
                        "temporary export",
                    )
                    self._require_same_managed_root_fd("exports", exports_fd)
                    self._require_same_managed_root_fd("snapshots", snapshots_fd)
                    if _entry_exists_at(exports_fd, snapshot_id):
                        raise WorkspaceIntegrityError("导出目录已存在，不覆盖既有导出")

                    finalization_started = True
                    self._finalize_tree_read_only_fd(temporary_fd)
                    final_temporary_verification = self._verify_directory_fd(
                        temporary_fd,
                        exported_manifest,
                        expected_snapshot_id=snapshot_id,
                        manifest_bytes=exported_bytes,
                        expected_tree_state=temporary_tree_state,
                    )
                    if not final_temporary_verification.verified:
                        raise WorkspaceIntegrityError("提交边界的临时导出校验失败")
                    self._require_entry_matches_fd(
                        exports_fd,
                        temporary_name,
                        temporary_fd,
                        "temporary export",
                    )
                    self._require_same_managed_root_fd("exports", exports_fd)
                    self._rename_finalized_tree_no_replace(
                        temporary_fd,
                        temporary,
                        destination,
                        source_parent_fd=exports_fd,
                        destination_parent_fd=exports_fd,
                        source_name=temporary_name,
                        destination_name=snapshot_id,
                        require_read_only=True,
                    )
                    published = True
                finally:
                    if (
                        temporary_fd is not None
                        and not published
                        and finalization_started
                    ):
                        self._best_effort_make_tree_owner_writable_fd(temporary_fd)
                    if temporary_fd is not None:
                        _close_descriptor_quietly(temporary_fd)
                    if source_fd is not None:
                        _close_descriptor_quietly(source_fd)
                    if temporary_created and not published:
                        self._best_effort_remove_entry_at(
                            exports_fd,
                            temporary_name,
                            expected_identity=temporary_identity,
                        )
        except WorkspaceIntegrityError:
            raise
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise WorkspaceIntegrityError("无法创建快照导出") from error
        return destination

    def export_snapshot_archive(self, snapshot_id: str) -> Path:
        """Create a ZIP containing only the verified controlled export tree."""

        snapshot_id = self._validate_id(snapshot_id, "snapshot ID")
        exported = self.export_snapshot(snapshot_id)
        archive_name = f"{snapshot_id}-{uuid4().hex}.zip"
        archive = self.exports_root / archive_name
        temporary = self.exports_root / f".{archive_name}.tmp"
        try:
            with zipfile.ZipFile(
                temporary, mode="x", compression=zipfile.ZIP_DEFLATED
            ) as package:
                manifest, manifest_bytes = self._read_manifest(exported)
                validated = self._validate_desktop_manifest(
                    manifest, expected_snapshot_id=snapshot_id
                )
                package.writestr(_MANIFEST_NAME, manifest_bytes)
                for relative, expected_hash in validated.files:
                    content = self._read_relative_bytes(exported, relative)
                    if hashlib.sha256(content).hexdigest() != expected_hash:
                        raise WorkspaceIntegrityError(f"导出证据哈希不匹配：{relative}")
                    package.writestr(relative, content)
            os.replace(temporary, archive)
        except (
            OSError,
            ValueError,
            WorkspaceIntegrityError,
            zipfile.BadZipFile,
        ) as error:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise WorkspaceIntegrityError("无法创建证据 ZIP 导出") from error
        return archive

    def snapshot_usage(self, snapshot_id: str) -> SnapshotUsage:
        """Calculate deletion impact without following links or reading contents."""

        snapshot_id = self._validate_id(snapshot_id, "snapshot ID")
        self._assert_managed_roots()
        try:
            with self._managed_root_fd("snapshots") as snapshots_fd:
                snapshot_fd = self._open_directory_at(
                    snapshots_fd, snapshot_id, "snapshot"
                )
                try:
                    self._require_entry_matches_fd(
                        snapshots_fd, snapshot_id, snapshot_fd, "snapshot"
                    )
                    files, _, _ = self._inventory_tree_fd(snapshot_fd)
                    total = 0
                    for relative in files:
                        with self._open_regular_relative_fd(
                            snapshot_fd, relative
                        ) as handle:
                            total += os.fstat(handle.fileno()).st_size
                    return SnapshotUsage(snapshot_id, len(files), total)
                finally:
                    _close_descriptor_quietly(snapshot_fd)
        except FileNotFoundError as error:
            raise WorkspaceIntegrityError("快照不存在") from error
        except WorkspaceIntegrityError:
            raise
        except OSError as error:
            raise WorkspaceIntegrityError("无法计算快照删除影响") from error

    def move_snapshot_to_trash(self, snapshot_id: str) -> Path:
        """Move a snapshot to recoverable trash without recursive deletion."""

        snapshot_id = self._validate_id(snapshot_id, "snapshot ID")
        self._assert_managed_roots()
        source = self.snapshot_paths(snapshot_id).root
        destination = self.trash_root / snapshot_id
        try:
            self._assert_managed_roots()
            with (
                self._managed_root_fd("snapshots") as snapshots_fd,
                self._managed_root_fd("trash") as trash_fd,
            ):
                source_fd = self._open_directory_at(
                    snapshots_fd, snapshot_id, "snapshot"
                )
                try:
                    self._require_entry_matches_fd(
                        snapshots_fd, snapshot_id, source_fd, "snapshot"
                    )
                    if _entry_exists_at(trash_fd, snapshot_id):
                        raise WorkspaceIntegrityError(
                            "回收站目标已存在，不覆盖既有快照"
                        )
                    self._rename_finalized_tree_no_replace(
                        source_fd,
                        source,
                        destination,
                        source_parent_fd=snapshots_fd,
                        destination_parent_fd=trash_fd,
                        source_name=snapshot_id,
                        destination_name=snapshot_id,
                        require_read_only=False,
                    )
                finally:
                    _close_descriptor_quietly(source_fd)
        except OSError as error:
            raise WorkspaceIntegrityError("无法移动快照到回收站") from error
        return destination

    def move_snapshot_to_timestamped_trash(self, snapshot_id: str) -> Path:
        """Move a snapshot to a uniquely named, recoverable trash entry."""

        snapshot_id = self._validate_id(snapshot_id, "snapshot ID")
        self._assert_managed_roots()
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        trash_name = f"{snapshot_id}-{timestamp}"
        source = self.snapshots_root / snapshot_id
        destination = self.trash_root / trash_name
        try:
            with (
                self._managed_root_fd("snapshots") as snapshots_fd,
                self._managed_root_fd("trash") as trash_fd,
            ):
                source_fd = self._open_directory_at(
                    snapshots_fd, snapshot_id, "snapshot"
                )
                try:
                    self._require_entry_matches_fd(
                        snapshots_fd, snapshot_id, source_fd, "snapshot"
                    )
                    if _entry_exists_at(trash_fd, trash_name):
                        raise WorkspaceIntegrityError(
                            "带时间戳的回收站目标已存在，不覆盖既有快照"
                        )
                    self._rename_finalized_tree_no_replace(
                        source_fd,
                        source,
                        destination,
                        source_parent_fd=snapshots_fd,
                        destination_parent_fd=trash_fd,
                        source_name=snapshot_id,
                        destination_name=trash_name,
                        require_read_only=False,
                    )
                finally:
                    _close_descriptor_quietly(source_fd)
        except WorkspaceIntegrityError:
            raise
        except OSError as error:
            raise WorkspaceIntegrityError("无法移动快照到带时间戳的回收站") from error
        return destination

    def restore_snapshot_from_trash(self, snapshot_id: str) -> Path:
        """Restore one just-deleted snapshot from its controlled trash entry."""

        snapshot_id = self._validate_id(snapshot_id, "snapshot ID")
        self._assert_managed_roots()
        source = self.trash_root / snapshot_id
        destination = self.snapshots_root / snapshot_id
        try:
            with (
                self._managed_root_fd("snapshots") as snapshots_fd,
                self._managed_root_fd("trash") as trash_fd,
            ):
                source_fd = self._open_directory_at(
                    trash_fd, snapshot_id, "trash snapshot"
                )
                try:
                    self._require_entry_matches_fd(
                        trash_fd, snapshot_id, source_fd, "trash snapshot"
                    )
                    if _entry_exists_at(snapshots_fd, snapshot_id):
                        raise WorkspaceIntegrityError("快照恢复目标已存在")
                    self._rename_finalized_tree_no_replace(
                        source_fd,
                        source,
                        destination,
                        source_parent_fd=trash_fd,
                        destination_parent_fd=snapshots_fd,
                        source_name=snapshot_id,
                        destination_name=snapshot_id,
                        require_read_only=False,
                    )
                finally:
                    _close_descriptor_quietly(source_fd)
        except WorkspaceIntegrityError:
            raise
        except OSError as error:
            raise WorkspaceIntegrityError("无法从回收站恢复快照") from error
        return destination

    def restore_snapshot_from_timestamped_trash(
        self, snapshot_id: str, trash_name: str
    ) -> Path:
        """Restore a snapshot from its service-created timestamped trash entry."""

        snapshot_id = self._validate_id(snapshot_id, "snapshot ID")
        expected_prefix = f"{snapshot_id}-"
        if (
            not isinstance(trash_name, str)
            or not trash_name.startswith(expected_prefix)
            or not re.fullmatch(
                rf"{re.escape(expected_prefix)}\d{{8}}T\d{{6}}Z", trash_name
            )
        ):
            raise WorkspaceIntegrityError("回收站快照名称无效")
        self._assert_managed_roots()
        source = self.trash_root / trash_name
        destination = self.snapshots_root / snapshot_id
        try:
            with (
                self._managed_root_fd("snapshots") as snapshots_fd,
                self._managed_root_fd("trash") as trash_fd,
            ):
                source_fd = self._open_directory_at(
                    trash_fd, trash_name, "trash snapshot"
                )
                try:
                    self._require_entry_matches_fd(
                        trash_fd, trash_name, source_fd, "trash snapshot"
                    )
                    if _entry_exists_at(snapshots_fd, snapshot_id):
                        raise WorkspaceIntegrityError("快照恢复目标已存在")
                    self._rename_finalized_tree_no_replace(
                        source_fd,
                        source,
                        destination,
                        source_parent_fd=trash_fd,
                        destination_parent_fd=snapshots_fd,
                        source_name=trash_name,
                        destination_name=snapshot_id,
                        require_read_only=False,
                    )
                finally:
                    _close_descriptor_quietly(source_fd)
        except WorkspaceIntegrityError:
            raise
        except OSError as error:
            raise WorkspaceIntegrityError("无法从带时间戳的回收站恢复快照") from error
        return destination

    def _assert_managed_roots(self) -> None:
        if self._root_fd is None or self._root_identity is None:
            raise WorkspaceIntegrityError("workspace root 描述符不可用")
        self._require_directory(self.root, "workspace root")
        try:
            root_details = self.root.lstat()
        except OSError as error:
            raise WorkspaceIntegrityError("workspace root 不可用") from error
        if (
            stat.S_ISLNK(root_details.st_mode)
            or not stat.S_ISDIR(root_details.st_mode)
            or _identity(root_details) != self._root_identity
        ):
            raise WorkspaceIntegrityError("workspace root 不是受控目录")
        if _identity(os.fstat(self._root_fd)) != self._root_identity:
            raise WorkspaceIntegrityError("workspace root 描述符已变化")
        try:
            path_fd = _open_directory_path(self.root)
        except OSError as error:
            raise WorkspaceIntegrityError("workspace root 路径不是受控目录") from error
        try:
            if _identity(os.fstat(path_fd)) != self._root_identity:
                raise WorkspaceIntegrityError("workspace root 路径不是受控目录")
        finally:
            os.close(path_fd)
        for name in _MANAGED_CHILDREN:
            directory = self.root / name
            self._require_directory(directory, f"managed {name} root")
            try:
                current = os.stat(
                    name,
                    dir_fd=self._root_fd,
                    follow_symlinks=False,
                )
            except OSError as error:
                raise WorkspaceIntegrityError(f"managed {name} root 不可用") from error
            if not stat.S_ISDIR(current.st_mode):
                raise WorkspaceIntegrityError(f"managed {name} root 不是受控目录")
            expected = self._managed_root_identities.get(name)
            if expected is None or _identity(current) != expected:
                raise WorkspaceIntegrityError(f"managed {name} root 不是受控目录")

    @contextmanager
    def _managed_root_fd(self, name: str) -> Iterator[int]:
        if name not in _MANAGED_CHILDREN:
            raise WorkspaceIntegrityError("managed root 名称无效")
        descriptor = self._open_managed_root_fd(name)
        try:
            yield descriptor
        finally:
            _close_descriptor_quietly(descriptor)

    def _open_managed_root_fd(self, name: str) -> int:
        if self._root_fd is None:
            raise WorkspaceIntegrityError("workspace root 描述符不可用")
        expected = self._managed_root_identities.get(name)
        if expected is None:
            raise WorkspaceIntegrityError("managed root 名称无效")
        descriptor: int | None = None
        try:
            descriptor = os.open(name, _DIRECTORY_FLAGS, dir_fd=self._root_fd)
            current = os.fstat(descriptor)
            named = os.stat(name, dir_fd=self._root_fd, follow_symlinks=False)
        except OSError as error:
            if descriptor is not None:
                os.close(descriptor)
            raise WorkspaceIntegrityError(
                f"managed {name} root 不是受控目录或不可安全打开"
            ) from error
        if (
            not stat.S_ISDIR(current.st_mode)
            or not stat.S_ISDIR(named.st_mode)
            or _identity(current) != _identity(named)
            or _identity(current) != expected
        ):
            os.close(descriptor)
            raise WorkspaceIntegrityError(f"managed {name} root 不是受控目录")
        return descriptor

    def _require_same_managed_root_fd(self, name: str, descriptor: int) -> None:
        if self._root_fd is None:
            raise WorkspaceIntegrityError("workspace root 描述符不可用")
        self._require_same_directory_fd(descriptor, f"managed {name} root")
        expected = self._managed_root_identities.get(name)
        current = os.fstat(descriptor)
        if expected is None or _identity(current) != expected:
            raise WorkspaceIntegrityError(f"managed {name} root 不是受控目录")
        try:
            named = os.stat(name, dir_fd=self._root_fd, follow_symlinks=False)
        except OSError as error:
            raise WorkspaceIntegrityError(f"managed {name} root 不可用") from error
        if _identity(named) != _identity(current):
            raise WorkspaceIntegrityError(f"managed {name} root 不是受控目录")

    @staticmethod
    def _require_entry_matches_fd(
        parent_fd: int, name: str, descriptor: int, label: str
    ) -> None:
        try:
            expected = os.fstat(descriptor)
            actual = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except OSError as error:
            raise WorkspaceIntegrityError(f"{label} 不可用") from error
        if (
            not stat.S_ISDIR(expected.st_mode)
            or not stat.S_ISDIR(actual.st_mode)
            or _identity(actual) != _identity(expected)
        ):
            raise WorkspaceIntegrityError(f"{label} 不是受控目录")

    @staticmethod
    def _require_same_directory_fd(descriptor: int, label: str) -> None:
        try:
            details = os.fstat(descriptor)
        except OSError as error:
            raise WorkspaceIntegrityError(f"{label} 描述符不可用") from error
        if not stat.S_ISDIR(details.st_mode):
            raise WorkspaceIntegrityError(f"{label} 必须是普通目录")

    @staticmethod
    def _open_directory_at(parent_fd: int, name: str, label: str) -> int:
        descriptor: int | None = None
        try:
            descriptor = os.open(name, _DIRECTORY_FLAGS, dir_fd=parent_fd)
            details = os.fstat(descriptor)
            named = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except OSError as error:
            if descriptor is not None:
                os.close(descriptor)
            raise WorkspaceIntegrityError(f"{label} 不可安全打开") from error
        if (
            not stat.S_ISDIR(details.st_mode)
            or not stat.S_ISDIR(named.st_mode)
            or _identity(details) != _identity(named)
        ):
            os.close(descriptor)
            raise WorkspaceIntegrityError(f"{label} 不是受控目录")
        return descriptor

    @staticmethod
    def _entry_identity_at(parent_fd: int, name: str) -> tuple[int, int]:
        try:
            return _identity(os.stat(name, dir_fd=parent_fd, follow_symlinks=False))
        except OSError as error:
            raise WorkspaceIntegrityError(f"文件系统条目不可用：{name}") from error

    def _validate_staging_path(self, task_id: str, staging: Path) -> Path:
        expected = self.staging_root / task_id
        candidate = Path(staging).expanduser().absolute()
        if candidate != expected:
            raise WorkspaceIntegrityError("staging 必须是该任务的受控目录")
        return candidate

    @staticmethod
    def _require_directory(path: Path, label: str) -> None:
        try:
            mode = path.lstat().st_mode
        except OSError as error:
            raise WorkspaceIntegrityError(f"{label} 不可用") from error
        if stat.S_ISLNK(mode):
            raise WorkspaceIntegrityError(f"{label} 不得是符号链接")
        if not stat.S_ISDIR(mode):
            raise WorkspaceIntegrityError(f"{label} 必须是普通目录")

    def _require_controlled_directory(
        self, path: Path, parent: Path, label: str
    ) -> None:
        self._require_directory(path, label)
        if path.parent != parent or path.resolve(strict=True).parent != parent:
            raise WorkspaceIntegrityError(f"{label} 必须位于受控目录")
        if path.resolve(strict=True) != path:
            raise WorkspaceIntegrityError(f"{label} 不得通过符号链接访问")

    def _result_relative_to_root(self, value: Path, root: Path, label: str) -> str:
        """Return a lexical result path; descriptor reads verify its filesystem entry."""

        candidate = Path(value).expanduser().absolute()
        try:
            relative = candidate.relative_to(root)
        except ValueError as error:
            raise WorkspaceIntegrityError(f"{label} 必须位于受控 staging 中") from error
        if not relative.parts:
            raise WorkspaceIntegrityError(f"{label} 不得等于受控根目录")
        return self._safe_relative_path(relative.as_posix())

    def _read_json_relative_fd(
        self, root_fd: int, relative: str, label: str
    ) -> dict[str, Any]:
        try:
            content = self._read_relative_bytes_fd(root_fd, relative)
        except OSError as error:
            raise WorkspaceIntegrityError(f"无法读取有效 {label}") from error
        return self._decode_json_object(content, label)

    def _decode_json_object(self, content: bytes, label: str) -> dict[str, Any]:
        try:
            value = json.loads(
                content.decode("utf-8"),
                object_pairs_hook=_reject_duplicate_json_keys,
                parse_constant=_reject_json_constant,
                parse_float=_parse_json_float,
            )
        except (UnicodeError, json.JSONDecodeError) as error:
            raise WorkspaceIntegrityError(f"无法读取有效 {label}") from error
        if not isinstance(value, dict):
            raise WorkspaceIntegrityError(f"{label} 必须是 JSON 对象")
        self._ensure_finite_json_values(value)
        return value

    @staticmethod
    def _require_exact_metadata_fields(
        value: Any, fields: frozenset[str], label: str
    ) -> dict[str, Any]:
        if not isinstance(value, dict) or set(value) != fields:
            raise WorkspaceIntegrityError(f"{label} 字段不完整或包含未声明字段")
        return value

    @classmethod
    def _validate_nonnegative_integer(cls, value: Any, label: str) -> None:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise WorkspaceIntegrityError(f"{label} 必须是非负整数")

    @classmethod
    def _validate_count_mapping(cls, value: Any, label: str) -> None:
        if not isinstance(value, dict):
            raise WorkspaceIntegrityError(f"{label} 必须是对象")
        for name, count in value.items():
            cls._safe_key(name, label)
            cls._validate_nonnegative_integer(count, label)

    def _validate_analysis_metadata_schema(self, metadata: dict[str, Any]) -> None:
        """Allow only the fixed, non-sensitive analysis metadata schema."""

        self._require_exact_metadata_fields(
            metadata, _ANALYSIS_METADATA_FIELDS, "analysis metadata"
        )
        schema_version = metadata["analysis_schema_version"]
        if (
            isinstance(schema_version, bool)
            or not isinstance(schema_version, int)
            or schema_version != ANALYSIS_SCHEMA_VERSION
        ):
            raise WorkspaceIntegrityError("analysis metadata schema 无效")
        analyzer_version = self._version(
            metadata["analyzer_version"], "analysis metadata analyzer_version"
        )
        if analyzer_version != ANALYZER_VERSION:
            raise WorkspaceIntegrityError("analysis metadata analyzer_version 无效")
        self._validate_id(metadata["analysis_id"], "analysis ID")
        self._format_time(
            metadata["created_at"],
            "analysis metadata created_at",
            require_canonical=True,
        )
        if metadata["status"] not in {"complete", "partial"}:
            raise WorkspaceIntegrityError("analysis metadata status 无效")
        if not isinstance(metadata["repository"], str) or not REPOSITORY_RE.fullmatch(
            metadata["repository"]
        ):
            raise WorkspaceIntegrityError("analysis metadata repository 无效")
        self._validate_branch(metadata["branch"])
        self._validate_id(metadata["snapshot_id"], "analysis snapshot ID")
        for field in ("requested_from", "requested_to_exclusive", "collected_at"):
            self._format_time(
                metadata[field], f"analysis metadata {field}", require_canonical=True
            )
        if metadata["data_source"] not in {"api", "cache"}:
            raise WorkspaceIntegrityError("analysis metadata data_source 无效")
        raw_schema = metadata["raw_manifest_schema_version"]
        if (
            isinstance(raw_schema, bool)
            or not isinstance(raw_schema, int)
            or raw_schema != EXPECTED_MANIFEST_SCHEMA_VERSION
        ):
            raise WorkspaceIntegrityError("analysis metadata raw manifest schema 无效")
        self._validate_raw_hashes(metadata["raw_hashes"])
        self._validate_actual_budget(metadata["actual_budget"])
        self._validate_limits(metadata["triggered_limits"])

        analysis_input = self._require_exact_metadata_fields(
            metadata["input"], _ANALYSIS_INPUT_FIELDS, "analysis metadata input"
        )
        self._safe_relative_path(analysis_input["manifest"])
        for field in ("manifest_sha256", "selection_sha256"):
            if not isinstance(analysis_input[field], str) or not _SHA256_RE.fullmatch(
                analysis_input[field]
            ):
                raise WorkspaceIntegrityError(f"analysis metadata input {field} 无效")

        datasets = metadata["datasets"]
        if not isinstance(datasets, dict) or not datasets:
            raise WorkspaceIntegrityError("analysis metadata datasets 无效")
        for name, quality in datasets.items():
            self._safe_key(name, "analysis dataset")
            if (
                not isinstance(quality, dict)
                or "effective_completeness" not in quality
                or not set(quality).issubset(_ANALYSIS_DATASET_FIELDS)
            ):
                raise WorkspaceIntegrityError(
                    "analysis metadata dataset 包含未声明字段"
                )
            for field in ("collection_completeness", "effective_completeness"):
                if field in quality and quality[field] not in VALID_COMPLETENESS:
                    raise WorkspaceIntegrityError("analysis metadata dataset 状态无效")
            for field in ("raw_records", "output_records", "pages_fetched"):
                if field in quality:
                    self._validate_nonnegative_integer(
                        quality[field], f"analysis metadata dataset {field}"
                    )
            for field in ("excluded_counts", "field_missing_counts"):
                if field in quality:
                    self._validate_count_mapping(
                        quality[field], f"analysis metadata dataset {field}"
                    )
            if "limitation_notes" in quality:
                notes = quality["limitation_notes"]
                if not isinstance(notes, list):
                    raise WorkspaceIntegrityError(
                        "analysis metadata dataset limitation_notes 无效"
                    )
                for note in notes:
                    self._safe_metadata_text(
                        note, "analysis metadata dataset limitation note"
                    )
            for field in ("actual_from", "actual_to"):
                if quality.get(field) is not None:
                    self._format_time(
                        quality[field],
                        f"analysis metadata dataset {field}",
                        require_canonical=True,
                    )

        csv_files = metadata["csv_files"]
        if not isinstance(csv_files, dict):
            raise WorkspaceIntegrityError("analysis metadata csv_files 无效")
        for name, item in csv_files.items():
            self._safe_key(name, "analysis CSV")
            item = self._require_exact_metadata_fields(
                item, _CSV_FILE_FIELDS, "analysis metadata CSV"
            )
            self._safe_relative_path(item["path"])
            self._validate_nonnegative_integer(
                item["rows"], "analysis metadata CSV rows"
            )
            if not isinstance(item["columns"], list):
                raise WorkspaceIntegrityError("analysis metadata CSV columns 无效")
            for column in item["columns"]:
                self._safe_key(column, "analysis metadata CSV column")
            if not isinstance(item["sha256"], str) or not _SHA256_RE.fullmatch(
                item["sha256"]
            ):
                raise WorkspaceIntegrityError("analysis metadata CSV hash 无效")

        metrics = self._require_exact_metadata_fields(
            metadata["metrics"], _METRICS_FIELDS, "analysis metadata metrics"
        )
        self._safe_relative_path(metrics["path"])
        if not isinstance(metrics["sha256"], str) or not _SHA256_RE.fullmatch(
            metrics["sha256"]
        ):
            raise WorkspaceIntegrityError("analysis metadata metrics hash 无效")

        artifacts = metadata["artifacts"]
        if (
            not isinstance(artifacts, dict)
            or "report" not in artifacts
            or not set(artifacts).issubset(_CHART_ARTIFACT_NAMES | {"report"})
        ):
            raise WorkspaceIntegrityError("analysis metadata artifacts 包含未声明字段")
        report = self._require_exact_metadata_fields(
            artifacts["report"], _REPORT_ARTIFACT_FIELDS, "analysis metadata report"
        )
        if report["generated"] is not True:
            raise WorkspaceIntegrityError("analysis metadata report 必须已生成")
        self._safe_relative_path(report["path"])
        for name in _CHART_ARTIFACT_NAMES & set(artifacts):
            item = artifacts[name]
            if not isinstance(item, dict) or not set(item).issubset(
                _CHART_ARTIFACT_FIELDS
            ):
                raise WorkspaceIntegrityError("analysis metadata chart 包含未声明字段")
            if item.get("generated") is True:
                if set(item) != {"path", "generated", "status", "sha256"}:
                    raise WorkspaceIntegrityError("analysis metadata chart 无效")
                self._safe_relative_path(item["path"])
                if not isinstance(item["sha256"], str) or not _SHA256_RE.fullmatch(
                    item["sha256"]
                ):
                    raise WorkspaceIntegrityError("analysis metadata chart hash 无效")
            elif item.get("generated") is False:
                if set(item) != {"path", "generated", "status", "note"}:
                    raise WorkspaceIntegrityError("analysis metadata chart 无效")
                if item["path"] is not None:
                    raise WorkspaceIntegrityError("analysis metadata chart path 无效")
                self._safe_metadata_text(item["note"], "analysis metadata chart note")
            else:
                raise WorkspaceIntegrityError("analysis metadata chart generated 无效")
            if item.get("status") not in VALID_COMPLETENESS:
                raise WorkspaceIntegrityError("analysis metadata chart status 无效")

    def _manifest_from_controlled_metadata(
        self,
        task: TaskRecord,
        raw_manifest: dict[str, Any],
        metadata: dict[str, Any],
    ) -> dict[str, object]:
        if not isinstance(raw_manifest, dict) or not isinstance(metadata, dict):
            raise WorkspaceIntegrityError("受控 manifest 元数据无效")
        repository = metadata.get("repository")
        if (
            not isinstance(repository, str)
            or not REPOSITORY_RE.fullmatch(repository)
            or repository != task.request.repository
        ):
            raise WorkspaceIntegrityError("analysis metadata repository 与任务不一致")
        branch = self._validate_branch(metadata.get("branch"))
        if task.request.branch is not None and branch != task.request.branch:
            raise WorkspaceIntegrityError("analysis metadata branch 与任务不一致")

        requested_from = self._format_time(
            metadata.get("requested_from"),
            "analysis metadata requested_from",
            require_canonical=True,
        )
        requested_to = self._format_time(
            metadata.get("requested_to_exclusive"),
            "analysis metadata requested_to_exclusive",
            require_canonical=True,
        )
        if requested_from != format_utc(
            task.request.requested_from
        ) or requested_to != format_utc(task.request.requested_to_exclusive):
            raise WorkspaceIntegrityError("analysis metadata 时间范围与任务不一致")
        collected_at = self._format_time(
            metadata.get("collected_at"),
            "analysis metadata collected_at",
            require_canonical=True,
        )
        analyzer_version = self._version(
            metadata.get("analyzer_version"), "analysis metadata analyzer_version"
        )
        if analyzer_version != ANALYZER_VERSION:
            raise WorkspaceIntegrityError("analysis metadata analyzer_version 无效")
        raw_schema = metadata.get("raw_manifest_schema_version")
        if (
            isinstance(raw_schema, bool)
            or not isinstance(raw_schema, int)
            or raw_schema != EXPECTED_MANIFEST_SCHEMA_VERSION
        ):
            raise WorkspaceIntegrityError("analysis metadata raw manifest schema 无效")
        actual_budget = metadata.get("actual_budget")
        self._validate_actual_budget(actual_budget)
        if actual_budget["max_pages"] != task.request.max_pages:
            raise WorkspaceIntegrityError("analysis metadata 预算与任务不一致")
        triggered_limits = metadata.get("triggered_limits")
        self._validate_limits(triggered_limits)

        datasets = metadata.get("datasets")
        if not isinstance(datasets, dict) or not datasets:
            raise WorkspaceIntegrityError("analysis metadata datasets 无效")
        dataset_completeness: dict[str, str] = {}
        for name, quality in datasets.items():
            self._safe_key(name, "dataset")
            if not isinstance(quality, dict):
                raise WorkspaceIntegrityError("analysis metadata dataset 无效")
            status = quality.get("effective_completeness")
            if status not in VALID_COMPLETENESS:
                raise WorkspaceIntegrityError("analysis metadata dataset 状态无效")
            dataset_completeness[name] = status
        self._validate_completeness(dataset_completeness)

        raw_repository = raw_manifest.get("repository")
        raw_branch = self._validate_branch(raw_manifest.get("branch"))
        raw_from = self._format_time(
            raw_manifest.get("requested_from"),
            "raw manifest requested_from",
            require_canonical=True,
        )
        raw_to = self._format_time(
            raw_manifest.get("requested_to_exclusive"),
            "raw manifest requested_to_exclusive",
            require_canonical=True,
        )
        raw_collected_at = self._format_time(
            raw_manifest.get("collected_at"),
            "raw manifest collected_at",
            require_canonical=True,
        )
        raw_manifest_schema = raw_manifest.get("manifest_schema_version")
        if (
            isinstance(raw_manifest_schema, bool)
            or raw_manifest_schema != raw_schema
            or raw_repository != repository
            or raw_branch != branch
            or raw_from != requested_from
            or raw_to != requested_to
            or raw_collected_at != collected_at
            or raw_manifest.get("max_pages") != actual_budget["max_pages"]
            or raw_manifest.get("status") not in {"complete", "partial"}
        ):
            raise WorkspaceIntegrityError("raw manifest 与分析元数据不一致")

        raw_hashes = metadata.get("raw_hashes")
        self._validate_raw_hashes(raw_hashes)
        if raw_hashes != self._raw_manifest_hashes(raw_manifest):
            raise WorkspaceIntegrityError(
                "analysis metadata raw hashes 与原始 manifest 不一致"
            )
        raw_datasets = raw_manifest.get("datasets")
        if not isinstance(raw_datasets, dict):
            raise WorkspaceIntegrityError("raw manifest datasets 无效")
        if set(raw_datasets) != set(datasets):
            raise WorkspaceIntegrityError("raw manifest 与分析 metadata 数据集不一致")
        raw_limits = [
            {"dataset": name, "name": "max_pages"}
            for name, dataset in raw_datasets.items()
            if isinstance(dataset, dict)
            and dataset.get("stop_reason") == "max_pages_reached"
        ]
        if triggered_limits != raw_limits:
            raise WorkspaceIntegrityError("analysis metadata triggered limits 不一致")

        return {
            "repository": repository,
            "branch": branch,
            "requested_from": requested_from,
            "requested_to_exclusive": requested_to,
            "collected_at": collected_at,
            "dataset_completeness": dataset_completeness,
            "raw_hashes": raw_hashes,
            "analyzer_version": analyzer_version,
            "raw_manifest_schema_version": raw_schema,
            "app_version": DESKTOP_APP_VERSION,
            "actual_budget": actual_budget,
            "triggered_limits": triggered_limits,
        }

    def _require_report_result_matches_metadata(
        self,
        result: ReportResult,
        metadata: dict[str, Any],
        selection: dict[str, Any],
        raw_manifest: dict[str, Any],
        *,
        staging_fd: int,
        selection_relative: str,
        raw_manifest_relative: str,
        processed_under_root: str,
        report_under_root: str,
    ) -> None:
        """Treat the worker result as a receipt that must match verified evidence."""

        status = metadata.get("status")
        if status not in VALID_COMPLETENESS or result.status != status:
            raise WorkspaceIntegrityError("ReportResult status 与分析元数据不一致")
        data_source = metadata.get("data_source")
        if (
            data_source not in {"api", "cache"}
            or data_source != selection.get("data_source")
            or result.data_source != data_source
        ):
            raise WorkspaceIntegrityError("ReportResult data_source 与分析元数据不一致")
        collected_at = self._format_time(
            metadata.get("collected_at"),
            "analysis metadata collected_at",
            require_canonical=True,
        )
        if result.collected_at != collected_at:
            raise WorkspaceIntegrityError(
                "ReportResult collected_at 与分析元数据不一致"
            )
        datasets = metadata.get("datasets")
        if not isinstance(datasets, dict):
            raise WorkspaceIntegrityError("analysis metadata datasets 无效")
        expected_datasets: list[DatasetSummary] = []
        statuses: set[str] = set()
        for name, quality in datasets.items():
            self._safe_key(name, "dataset")
            if not isinstance(quality, dict):
                raise WorkspaceIntegrityError("analysis metadata dataset 无效")
            completeness = quality.get("effective_completeness")
            if completeness not in VALID_COMPLETENESS:
                raise WorkspaceIntegrityError("analysis metadata dataset 状态无效")
            expected_datasets.append(DatasetSummary(name, completeness))
            statuses.add(completeness)
        expected_status = "complete" if statuses == {"complete"} else "partial"
        if status != expected_status:
            raise WorkspaceIntegrityError(
                "analysis metadata status 与数据集完整性归约不一致"
            )
        if result.datasets != tuple(expected_datasets):
            raise WorkspaceIntegrityError("ReportResult datasets 与分析元数据不一致")

        if selection.get(
            "selection_schema_version"
        ) != EXPECTED_SELECTION_SCHEMA_VERSION or set(selection) != {
            "selection_schema_version",
            "selected_at",
            "data_source",
            "manifest",
        }:
            raise WorkspaceIntegrityError("selection 结构无效")
        self._format_time(
            selection.get("selected_at"),
            "selection selected_at",
            require_canonical=True,
        )
        selection_manifest = self._safe_relative_path(selection.get("manifest"))
        analysis_input = metadata["input"]
        if analysis_input["manifest"] != selection_manifest:
            raise WorkspaceIntegrityError("analysis metadata input manifest 不一致")
        self._verify_analysis_input_hashes(
            staging_fd,
            analysis_input,
            selection_relative,
            raw_manifest_relative,
        )
        raw_snapshot_id = self._validate_id(
            raw_manifest.get("snapshot_id"), "raw manifest snapshot ID"
        )
        if raw_snapshot_id != metadata["snapshot_id"]:
            raise WorkspaceIntegrityError(
                "analysis metadata snapshot 与原始 manifest 不一致"
            )

        processed_path = PurePosixPath(processed_under_root)
        if (
            len(processed_path.parts) < 2
            or processed_path.parts[-1] != metadata["analysis_id"]
            or processed_path.parts[-2] != metadata["snapshot_id"]
        ):
            raise WorkspaceIntegrityError("processed result 与分析元数据不一致")
        report_path = self._safe_relative_path(metadata["artifacts"]["report"]["path"])
        expected_report = (processed_path / report_path).as_posix()
        if report_under_root != expected_report:
            raise WorkspaceIntegrityError("ReportResult report 路径与分析产物不一致")

        def verify_processed_file(path: Any, expected_hash: Any, label: str) -> None:
            relative = (PurePosixPath("processed") / processed_path / path).as_posix()
            if self._sha256_relative_file_fd(staging_fd, relative) != expected_hash:
                raise WorkspaceIntegrityError(f"analysis metadata {label} 哈希不一致")

        for item in metadata["csv_files"].values():
            verify_processed_file(item["path"], item["sha256"], "CSV")
        verify_processed_file(
            metadata["metrics"]["path"], metadata["metrics"]["sha256"], "metrics"
        )
        for name in _CHART_ARTIFACT_NAMES & set(metadata["artifacts"]):
            artifact = metadata["artifacts"][name]
            if artifact["generated"]:
                relative = (
                    PurePosixPath("output") / processed_path / artifact["path"]
                ).as_posix()
                if (
                    self._sha256_relative_file_fd(staging_fd, relative)
                    != artifact["sha256"]
                ):
                    raise WorkspaceIntegrityError("analysis metadata chart 哈希不一致")

    @classmethod
    def _raw_manifest_hashes(cls, raw_manifest: dict[str, Any]) -> dict[str, list[str]]:
        datasets = raw_manifest.get("datasets")
        if not isinstance(datasets, dict):
            return {}
        hashes_by_dataset: dict[str, list[str]] = {}
        for name, dataset in datasets.items():
            if not isinstance(name, str) or not isinstance(dataset, dict):
                continue
            files = dataset.get("files")
            if not isinstance(files, list):
                continue
            hashes_by_dataset[name] = [
                item["sha256"]
                for item in files
                if isinstance(item, dict)
                and isinstance(item.get("sha256"), str)
                and _SHA256_RE.fullmatch(item["sha256"])
            ]
        return hashes_by_dataset

    def _verify_raw_manifest_files(
        self,
        staging_fd: int,
        raw_manifest_relative: str,
        raw_manifest: dict[str, Any],
    ) -> None:
        """Verify every raw page against its manifest before publication."""

        datasets = raw_manifest.get("datasets")
        if not isinstance(datasets, dict):
            raise WorkspaceIntegrityError("raw manifest datasets 无效")
        manifest_directory = PurePosixPath(raw_manifest_relative).parent
        for dataset_name, dataset in datasets.items():
            self._safe_key(dataset_name, "raw manifest dataset")
            if not isinstance(dataset, dict) or not isinstance(
                dataset.get("files"), list
            ):
                raise WorkspaceIntegrityError("raw manifest dataset files 无效")
            for entry in dataset["files"]:
                if not isinstance(entry, dict):
                    raise WorkspaceIntegrityError("raw manifest 文件条目无效")
                relative = self._safe_relative_path(entry.get("path"))
                expected_hash = entry.get("sha256")
                if not isinstance(expected_hash, str) or not _SHA256_RE.fullmatch(
                    expected_hash
                ):
                    raise WorkspaceIntegrityError("raw manifest 文件哈希无效")
                raw_file_relative = (manifest_directory / relative).as_posix()
                if (
                    self._sha256_relative_file_fd(staging_fd, raw_file_relative)
                    != expected_hash
                ):
                    raise WorkspaceIntegrityError("raw manifest 文件哈希不匹配")

    def _verify_analysis_input_hashes(
        self,
        staging_fd: int,
        analysis_input: dict[str, Any],
        selection_relative: str,
        raw_manifest_relative: str,
    ) -> None:
        """Bind the original selection and raw manifest bytes to analysis metadata."""

        if (
            self._sha256_relative_file_fd(staging_fd, selection_relative)
            != analysis_input["selection_sha256"]
            or self._sha256_relative_file_fd(staging_fd, raw_manifest_relative)
            != analysis_input["manifest_sha256"]
        ):
            raise WorkspaceIntegrityError("analysis metadata input 哈希不一致")

    @classmethod
    def _preflight_removable_tree_at(
        cls,
        parent_fd: int,
        name: str,
        *,
        expected_identity: tuple[int, int],
    ) -> None:
        """Reject unsafe entries in the complete tree before deleting anything."""

        try:
            details = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except OSError as error:
            raise WorkspaceIntegrityError("受控 staging 条目不可用") from error
        if _identity(details) != expected_identity:
            raise WorkspaceIntegrityError("受控 staging 条目已变化")
        if stat.S_ISLNK(details.st_mode):
            raise WorkspaceIntegrityError("受控 staging 不得是符号链接")
        if stat.S_ISREG(details.st_mode):
            if details.st_nlink != 1:
                raise WorkspaceIntegrityError("受控 staging 文件不得具有硬链接")
            return
        if not stat.S_ISDIR(details.st_mode):
            raise WorkspaceIntegrityError("受控 staging 包含非普通文件系统条目")

        directory_fd = cls._open_directory_at(parent_fd, name, "task staging")
        try:
            cls._require_entry_matches_fd(parent_fd, name, directory_fd, "task staging")
            if _identity(os.fstat(directory_fd)) != expected_identity:
                raise WorkspaceIntegrityError("受控 staging 条目已变化")
            for child_name in sorted(os.listdir(directory_fd)):
                child = os.stat(
                    child_name,
                    dir_fd=directory_fd,
                    follow_symlinks=False,
                )
                cls._preflight_removable_tree_at(
                    directory_fd,
                    child_name,
                    expected_identity=_identity(child),
                )
            cls._require_entry_matches_fd(parent_fd, name, directory_fd, "task staging")
        except WorkspaceIntegrityError:
            raise
        except OSError as error:
            raise WorkspaceIntegrityError("无法读取 staging 条目") from error
        finally:
            _close_descriptor_quietly(directory_fd)

    @staticmethod
    def _validate_id(value: Any, label: str) -> str:
        if not isinstance(value, str) or not _ID_RE.fullmatch(value):
            raise WorkspaceIntegrityError(f"{label}无效")
        return value

    def _validate_staging_evidence(
        self,
        staging: Path,
        manifest: dict[str, object],
        *,
        root_fd: int | None = None,
    ) -> list[dict[str, str]]:
        if root_fd is None:
            try:
                root_fd = _open_directory_path(staging)
            except OSError as error:
                raise WorkspaceIntegrityError("无法安全打开 staging 目录") from error
            try:
                return self._validate_staging_evidence(
                    staging, manifest, root_fd=root_fd
                )
            finally:
                os.close(root_fd)
        if not isinstance(manifest, dict):
            raise WorkspaceIntegrityError("manifest 必须是 JSON 对象")
        files = self._validate_file_entries(manifest.get("files"))
        actual_files, actual_directories, _ = self._inventory_tree_fd(root_fd)
        if _MANIFEST_NAME in actual_files or _MANIFEST_NAME in actual_directories:
            raise WorkspaceIntegrityError("staging 不得预先包含保留 manifest 文件")
        declared = dict(files)
        if set(actual_files) != set(declared):
            raise WorkspaceIntegrityError("manifest 未完整声明 staging 中的证据文件")
        if actual_directories != self._declared_directory_paths(files):
            raise WorkspaceIntegrityError("manifest 未完整声明 staging 目录结构")
        for relative, expected_hash in files:
            if self._sha256_relative_file_fd(root_fd, relative) != expected_hash:
                raise WorkspaceIntegrityError(f"文件哈希不匹配：{relative}")
        return [
            {"path": relative, "sha256": digest} for relative, digest in sorted(files)
        ]

    def _desktop_manifest(
        self,
        *,
        task_id: str,
        snapshot_id: str,
        manifest: dict[str, object],
        files: list[dict[str, str]],
    ) -> dict[str, object]:
        required = _DESKTOP_MANIFEST_FIELDS - {
            "desktop_manifest_version",
            "task_id",
            "snapshot_id",
            "created_at",
            "manifest_sha256",
        }
        missing = sorted(key for key in required if key not in manifest)
        if missing:
            raise WorkspaceIntegrityError(
                f"manifest 缺少必需事实：{', '.join(missing)}"
            )
        desktop_manifest: dict[str, object] = {
            "desktop_manifest_version": DESKTOP_MANIFEST_VERSION,
            "task_id": task_id,
            "snapshot_id": snapshot_id,
            "repository": manifest["repository"],
            "branch": manifest["branch"],
            "requested_from": self._format_time(
                manifest["requested_from"], "requested_from"
            ),
            "requested_to_exclusive": self._format_time(
                manifest["requested_to_exclusive"], "requested_to_exclusive"
            ),
            "collected_at": self._format_time(manifest["collected_at"], "collected_at"),
            "created_at": format_utc(datetime.now(timezone.utc)),
            "dataset_completeness": manifest["dataset_completeness"],
            "raw_hashes": manifest["raw_hashes"],
            "analyzer_version": manifest["analyzer_version"],
            "raw_manifest_schema_version": manifest["raw_manifest_schema_version"],
            "app_version": manifest["app_version"],
            "actual_budget": manifest["actual_budget"],
            "triggered_limits": manifest["triggered_limits"],
            "files": files,
        }
        desktop_manifest["manifest_sha256"] = self._manifest_hash(desktop_manifest)
        return desktop_manifest

    def _validate_desktop_manifest(
        self,
        manifest: Any,
        *,
        expected_snapshot_id: str,
        expected_task_id: str | None = None,
    ) -> _ValidatedManifest:
        if not isinstance(manifest, dict):
            raise WorkspaceIntegrityError("snapshot manifest 必须是对象")
        self._ensure_finite_json_values(manifest)
        if set(manifest) != _DESKTOP_MANIFEST_FIELDS:
            raise WorkspaceIntegrityError(
                "snapshot manifest 字段不完整或包含未声明字段"
            )
        desktop_version = manifest["desktop_manifest_version"]
        if (
            isinstance(desktop_version, bool)
            or not isinstance(desktop_version, int)
            or desktop_version != DESKTOP_MANIFEST_VERSION
        ):
            raise WorkspaceIntegrityError("desktop_manifest_version 无效")
        task_id = self._validate_id(manifest["task_id"], "task ID")
        snapshot_id = self._validate_id(manifest["snapshot_id"], "snapshot ID")
        if expected_task_id is not None and task_id != expected_task_id:
            raise WorkspaceIntegrityError("task ID 与发布任务不一致")
        if snapshot_id != expected_snapshot_id:
            raise WorkspaceIntegrityError("snapshot ID 与目录不一致")

        repository = manifest["repository"]
        if not isinstance(repository, str) or not REPOSITORY_RE.fullmatch(repository):
            raise WorkspaceIntegrityError("repository 无效")
        self._validate_branch(manifest["branch"])
        requested_from = self._format_time(
            manifest["requested_from"], "requested_from", require_canonical=True
        )
        requested_to = self._format_time(
            manifest["requested_to_exclusive"],
            "requested_to_exclusive",
            require_canonical=True,
        )
        self._format_time(
            manifest["collected_at"], "collected_at", require_canonical=True
        )
        self._format_time(manifest["created_at"], "created_at", require_canonical=True)
        if requested_from >= requested_to:
            raise WorkspaceIntegrityError("UTC 时间范围无效")

        self._validate_completeness(manifest["dataset_completeness"])
        self._validate_raw_hashes(manifest["raw_hashes"])
        analyzer_version = self._version(
            manifest["analyzer_version"], "analyzer_version"
        )
        if analyzer_version != ANALYZER_VERSION:
            raise WorkspaceIntegrityError("analyzer_version 与当前分析器不一致")
        raw_schema = manifest["raw_manifest_schema_version"]
        if (
            isinstance(raw_schema, bool)
            or not isinstance(raw_schema, int)
            or raw_schema != EXPECTED_MANIFEST_SCHEMA_VERSION
        ):
            raise WorkspaceIntegrityError("raw_manifest_schema_version 无效")
        self._version(manifest["app_version"], "app_version")
        self._validate_actual_budget(manifest["actual_budget"])
        self._validate_limits(manifest["triggered_limits"])
        files = tuple(self._validate_file_entries(manifest["files"]))

        expected_manifest_hash = manifest["manifest_sha256"]
        if not isinstance(expected_manifest_hash, str) or not _SHA256_RE.fullmatch(
            expected_manifest_hash
        ):
            raise WorkspaceIntegrityError("snapshot manifest hash 无效")
        manifest_body = dict(manifest)
        manifest_body.pop("manifest_sha256")
        if self._manifest_hash(manifest_body) != expected_manifest_hash:
            raise WorkspaceIntegrityError("snapshot manifest hash 不匹配")
        return _ValidatedManifest(snapshot_id=snapshot_id, files=files)

    def _verify_directory(
        self,
        root: Path,
        manifest: dict[str, Any],
        *,
        expected_snapshot_id: str,
        expected_task_id: str | None = None,
        manifest_bytes: bytes | None = None,
        expected_tree_state: dict[str, tuple[str, int, int]] | None = None,
    ) -> SnapshotVerification:
        try:
            root_fd = _open_directory_path(root)
        except OSError as error:
            return SnapshotVerification(
                expected_snapshot_id,
                False,
                (str(error) or "snapshot verification failed",),
            )
        try:
            return self._verify_directory_fd(
                root_fd,
                manifest,
                expected_snapshot_id=expected_snapshot_id,
                expected_task_id=expected_task_id,
                manifest_bytes=manifest_bytes,
                expected_tree_state=expected_tree_state,
            )
        finally:
            os.close(root_fd)

    def _verify_directory_fd(
        self,
        root_fd: int,
        manifest: dict[str, Any],
        *,
        expected_snapshot_id: str,
        expected_task_id: str | None = None,
        manifest_bytes: bytes | None = None,
        expected_tree_state: dict[str, tuple[str, int, int]] | None = None,
    ) -> SnapshotVerification:
        errors: list[str] = []
        try:
            validated = self._validate_desktop_manifest(
                manifest,
                expected_snapshot_id=expected_snapshot_id,
                expected_task_id=expected_task_id,
            )
            actual_files, actual_directories, tree_state = self._inventory_tree_fd(
                root_fd
            )
            declared = {relative for relative, _ in validated.files}
            if set(actual_files) != declared | {_MANIFEST_NAME}:
                raise WorkspaceIntegrityError("manifest 未完整覆盖快照文件")
            if actual_directories != self._declared_directory_paths(validated.files):
                raise WorkspaceIntegrityError("manifest 未完整覆盖快照目录")
            if expected_tree_state is not None and tree_state != expected_tree_state:
                raise WorkspaceIntegrityError("证据树在初始校验后发生变化")
            for relative, expected_hash in validated.files:
                if self._sha256_relative_file_fd(root_fd, relative) != expected_hash:
                    raise WorkspaceIntegrityError(f"文件哈希不匹配：{relative}")
            if manifest_bytes is not None:
                current_bytes = self._read_relative_bytes_fd(root_fd, _MANIFEST_NAME)
                if current_bytes != manifest_bytes:
                    raise WorkspaceIntegrityError(
                        "snapshot manifest 在校验期间发生变化"
                    )
        except (
            WorkspaceIntegrityError,
            OSError,
            UnicodeError,
            json.JSONDecodeError,
        ) as error:
            errors.append(str(error) or "snapshot verification failed")
        return SnapshotVerification(expected_snapshot_id, not errors, tuple(errors))

    def _inventory_tree(self, root: Path) -> tuple[dict[str, Path], set[str]]:
        try:
            root_fd = _open_directory_path(root)
        except OSError as error:
            raise WorkspaceIntegrityError("无法安全打开证据目录") from error
        try:
            files, directories, _ = self._inventory_tree_fd(root_fd)
        finally:
            os.close(root_fd)
        return {relative: root / relative for relative in files}, directories

    def _inventory_tree_fd(
        self, root_fd: int
    ) -> tuple[set[str], set[str], dict[str, tuple[str, int, int]]]:
        self._require_same_directory_fd(root_fd, "evidence directory")
        root_details = os.fstat(root_fd)
        files: set[str] = set()
        directories: set[str] = set()
        identities: dict[str, tuple[str, int, int]] = {
            ".": ("directory", *_identity(root_details))
        }

        def visit(directory_fd: int, prefix: PurePosixPath) -> None:
            try:
                entries = sorted(os.listdir(directory_fd))
            except OSError as error:
                raise WorkspaceIntegrityError("无法读取证据目录") from error
            for entry_name in entries:
                relative_path = prefix / entry_name
                relative = relative_path.as_posix()
                try:
                    entry = os.stat(
                        entry_name,
                        dir_fd=directory_fd,
                        follow_symlinks=False,
                    )
                except OSError as error:
                    raise WorkspaceIntegrityError(
                        f"无法读取文件系统条目：{relative}"
                    ) from error
                if stat.S_ISLNK(entry.st_mode):
                    raise WorkspaceIntegrityError(
                        f"证据目录不得包含符号链接：{relative}"
                    )
                if stat.S_ISDIR(entry.st_mode):
                    directories.add(relative)
                    child_fd = self._open_directory_at(
                        directory_fd, entry_name, f"证据目录：{relative}"
                    )
                    try:
                        child_details = os.fstat(child_fd)
                        identities[relative] = (
                            "directory",
                            *_identity(child_details),
                        )
                        visit(child_fd, relative_path)
                    finally:
                        _close_descriptor_quietly(child_fd)
                    continue
                if stat.S_ISREG(entry.st_mode):
                    file_fd: int | None = None
                    try:
                        file_fd = os.open(entry_name, _FILE_FLAGS, dir_fd=directory_fd)
                        opened = os.fstat(file_fd)
                        current = os.stat(
                            entry_name,
                            dir_fd=directory_fd,
                            follow_symlinks=False,
                        )
                        if (
                            not stat.S_ISREG(opened.st_mode)
                            or not stat.S_ISREG(current.st_mode)
                            or _identity(opened) != _identity(current)
                        ):
                            raise WorkspaceIntegrityError(
                                f"证据不是稳定普通文件：{relative}"
                            )
                        if opened.st_nlink != 1 or current.st_nlink != 1:
                            raise WorkspaceIntegrityError(
                                f"证据文件不得具有硬链接：{relative}"
                            )
                        files.add(relative)
                        identities[relative] = ("file", *_identity(opened))
                    except WorkspaceIntegrityError:
                        raise
                    except OSError as error:
                        raise WorkspaceIntegrityError(
                            f"无法安全读取证据文件：{relative}"
                        ) from error
                    finally:
                        _close_descriptor_quietly(file_fd)
                    continue
                raise WorkspaceIntegrityError(
                    f"证据目录只允许普通文件和普通目录：{relative}"
                )

        visit(root_fd, PurePosixPath())
        return files, directories, identities

    def _finalize_tree_read_only_fd(self, root_fd: int) -> None:
        """Seal an ordinary descriptor-rooted tree against normal-process writes."""

        self._require_same_directory_fd(root_fd, "evidence directory")

        def finalize(directory_fd: int, prefix: PurePosixPath) -> None:
            try:
                entries = sorted(os.listdir(directory_fd))
            except OSError as error:
                raise WorkspaceIntegrityError("无法读取待封存证据目录") from error
            for entry_name in entries:
                relative_path = prefix / entry_name
                relative = relative_path.as_posix()
                try:
                    named = os.stat(
                        entry_name,
                        dir_fd=directory_fd,
                        follow_symlinks=False,
                    )
                except OSError as error:
                    raise WorkspaceIntegrityError(
                        f"封存时无法读取文件系统条目：{relative}"
                    ) from error
                if stat.S_ISLNK(named.st_mode):
                    raise WorkspaceIntegrityError(f"封存树不得包含符号链接：{relative}")
                if stat.S_ISDIR(named.st_mode):
                    child_fd = self._open_directory_at(
                        directory_fd, entry_name, f"封存证据目录：{relative}"
                    )
                    try:
                        finalize(child_fd, relative_path)
                        self._require_entry_matches_fd(
                            directory_fd,
                            entry_name,
                            child_fd,
                            f"封存证据目录：{relative}",
                        )
                    finally:
                        _close_descriptor_quietly(child_fd)
                    continue
                if not stat.S_ISREG(named.st_mode):
                    raise WorkspaceIntegrityError(
                        f"封存树只允许普通文件和普通目录：{relative}"
                    )

                file_fd: int | None = None
                try:
                    file_fd = os.open(entry_name, _FILE_FLAGS, dir_fd=directory_fd)
                    opened = os.fstat(file_fd)
                    current = os.stat(
                        entry_name,
                        dir_fd=directory_fd,
                        follow_symlinks=False,
                    )
                    if (
                        not stat.S_ISREG(opened.st_mode)
                        or not stat.S_ISREG(current.st_mode)
                        or _identity(opened) != _identity(current)
                    ):
                        raise WorkspaceIntegrityError(
                            f"封存证据不是稳定普通文件：{relative}"
                        )
                    if opened.st_nlink != 1 or current.st_nlink != 1:
                        raise WorkspaceIntegrityError(
                            f"封存证据文件不得具有硬链接：{relative}"
                        )
                    self._make_descriptor_read_only(
                        file_fd, is_directory=False, label=relative
                    )
                    after = os.fstat(file_fd)
                    current = os.stat(
                        entry_name,
                        dir_fd=directory_fd,
                        follow_symlinks=False,
                    )
                    if (
                        not stat.S_ISREG(current.st_mode)
                        or _identity(after) != _identity(current)
                        or stat.S_IMODE(current.st_mode) & 0o222
                    ):
                        raise WorkspaceIntegrityError(
                            f"封存证据文件发生变化：{relative}"
                        )
                except WorkspaceIntegrityError:
                    raise
                except OSError as error:
                    raise WorkspaceIntegrityError(
                        f"无法只读封存证据文件：{relative}"
                    ) from error
                finally:
                    _close_descriptor_quietly(file_fd)

            try:
                if sorted(os.listdir(directory_fd)) != entries:
                    raise WorkspaceIntegrityError("证据树在封存期间发生变化")
            except OSError as error:
                raise WorkspaceIntegrityError("无法复核待封存证据目录") from error
            self._make_descriptor_read_only(
                directory_fd,
                is_directory=True,
                label=prefix.as_posix() or ".",
            )

        finalize(root_fd, PurePosixPath())

    @staticmethod
    def _make_descriptor_read_only(
        descriptor: int, *, is_directory: bool, label: str
    ) -> None:
        try:
            before = os.fstat(descriptor)
            expected_type = stat.S_ISDIR if is_directory else stat.S_ISREG
            if not expected_type(before.st_mode):
                raise WorkspaceIntegrityError(f"封存对象类型无效：{label}")
            required = stat.S_IRUSR | (stat.S_IXUSR if is_directory else 0)
            mode = (stat.S_IMODE(before.st_mode) | required) & ~0o222
            os.fchmod(descriptor, mode)
            after = os.fstat(descriptor)
        except WorkspaceIntegrityError:
            raise
        except OSError as error:
            raise WorkspaceIntegrityError(f"无法只读封存对象：{label}") from error
        if (
            _identity(before) != _identity(after)
            or not expected_type(after.st_mode)
            or stat.S_IMODE(after.st_mode) & 0o222
        ):
            raise WorkspaceIntegrityError(f"只读封存对象失败：{label}")

    @classmethod
    def _rename_finalized_tree_no_replace(
        cls,
        source_root_fd: int,
        source: Path,
        destination: Path,
        *,
        source_parent_fd: int,
        destination_parent_fd: int,
        source_name: str,
        destination_name: str,
        require_read_only: bool,
    ) -> None:
        """Rename a sealed tree while preserving the macOS mutation barrier."""

        try:
            details = os.fstat(source_root_fd)
        except OSError as error:
            raise WorkspaceIntegrityError("待提交目录描述符不可用") from error
        if not stat.S_ISDIR(details.st_mode):
            raise WorkspaceIntegrityError("待提交对象必须是普通目录")
        mode = stat.S_IMODE(details.st_mode)
        if require_read_only and mode & 0o222:
            raise WorkspaceIntegrityError("待提交目录尚未只读封存")

        macos_rename_barrier = sys.platform == "darwin" and not mode & 0o222
        if macos_rename_barrier:
            rename_mode = (mode & ~0o222 & ~stat.S_IXUSR) | stat.S_IRUSR | stat.S_IWUSR
            try:
                os.fchmod(source_root_fd, rename_mode)
                barrier_details = os.fstat(source_root_fd)
            except OSError as error:
                raise WorkspaceIntegrityError("无法建立 macOS 提交写入屏障") from error
            barrier_mode = stat.S_IMODE(barrier_details.st_mode)
            if (
                _identity(details) != _identity(barrier_details)
                or not barrier_mode & stat.S_IWUSR
                or barrier_mode & stat.S_IXUSR
                or barrier_mode & (stat.S_IWGRP | stat.S_IWOTH)
            ):
                raise WorkspaceIntegrityError("macOS 提交写入屏障无效")

        try:
            _rename_no_replace(
                source,
                destination,
                source_parent_fd=source_parent_fd,
                destination_parent_fd=destination_parent_fd,
                source_name=source_name,
                destination_name=destination_name,
            )
        except OSError:
            if macos_rename_barrier:
                try:
                    cls._make_descriptor_read_only(
                        source_root_fd,
                        is_directory=True,
                        label=source_name,
                    )
                except WorkspaceIntegrityError:
                    pass
            raise

        if macos_rename_barrier:
            try:
                cls._make_descriptor_read_only(
                    source_root_fd,
                    is_directory=True,
                    label=destination_name,
                )
            except WorkspaceIntegrityError:
                # The rename is the commit point; never roll it back or hide its ID.
                pass

    @staticmethod
    def _best_effort_make_tree_owner_writable_fd(root_fd: int) -> None:
        """Restore retry/cleanup access without following unexpected entries."""

        def restore(directory_fd: int) -> None:
            try:
                details = os.fstat(directory_fd)
                if not stat.S_ISDIR(details.st_mode):
                    return
                os.fchmod(
                    directory_fd,
                    stat.S_IMODE(details.st_mode)
                    | stat.S_IRUSR
                    | stat.S_IWUSR
                    | stat.S_IXUSR,
                )
                entries = os.listdir(directory_fd)
            except OSError:
                return
            for entry_name in entries:
                try:
                    named = os.stat(
                        entry_name,
                        dir_fd=directory_fd,
                        follow_symlinks=False,
                    )
                except OSError:
                    continue
                if stat.S_ISDIR(named.st_mode):
                    child_fd: int | None = None
                    try:
                        child_fd = os.open(
                            entry_name, _DIRECTORY_FLAGS, dir_fd=directory_fd
                        )
                        opened = os.fstat(child_fd)
                        if _identity(opened) == _identity(named):
                            restore(child_fd)
                    except OSError:
                        pass
                    finally:
                        _close_descriptor_quietly(child_fd)
                    continue
                if not stat.S_ISREG(named.st_mode):
                    continue
                file_fd: int | None = None
                try:
                    file_fd = os.open(entry_name, _FILE_FLAGS, dir_fd=directory_fd)
                    opened = os.fstat(file_fd)
                    if _identity(opened) != _identity(named):
                        continue
                    os.fchmod(
                        file_fd,
                        stat.S_IMODE(opened.st_mode) | stat.S_IRUSR | stat.S_IWUSR,
                    )
                except OSError:
                    pass
                finally:
                    _close_descriptor_quietly(file_fd)

        restore(root_fd)

    @staticmethod
    def _safe_relative_path(value: Any) -> str:
        if not isinstance(value, str) or not value:
            raise WorkspaceIntegrityError("文件路径缺少相对路径")
        if DesktopWorkspace._contains_control(value) or "\\" in value:
            raise WorkspaceIntegrityError("文件路径包含不安全路径片段")
        if value.startswith("/") or _WINDOWS_ABSOLUTE_RE.match(value) or "://" in value:
            raise WorkspaceIntegrityError("文件路径包含不安全路径片段")
        path = PurePosixPath(value)
        if any(part in {"", ".", ".."} for part in value.split("/")):
            raise WorkspaceIntegrityError("文件路径包含不安全路径片段")
        normalized = path.as_posix()
        if normalized == _MANIFEST_NAME:
            raise WorkspaceIntegrityError("不得声明保留 manifest 文件")
        return normalized

    @staticmethod
    def _validate_branch(value: Any) -> str:
        if not isinstance(value, str) or not value or value != value.strip():
            raise WorkspaceIntegrityError("branch 无效")
        if DesktopWorkspace._contains_control(value):
            raise WorkspaceIntegrityError("branch 包含不安全控制字符")
        if (
            value.startswith(("/", "-"))
            or value.endswith(("/", "."))
            or "\\" in value
            or "//" in value
            or ".." in value
            or "@{" in value
            or "://" in value
            or any(character in value for character in " ~^:?*[")
        ):
            raise WorkspaceIntegrityError("branch 包含不安全路径片段")
        parts = value.split("/")
        if any(
            not part
            or part in {".", ".."}
            or part.startswith(".")
            or part.endswith(".lock")
            for part in parts
        ):
            raise WorkspaceIntegrityError("branch 包含不安全路径片段")
        return value

    @classmethod
    def _format_time(
        cls, value: Any, label: str, *, require_canonical: bool = False
    ) -> str:
        if not isinstance(value, str):
            raise WorkspaceIntegrityError(f"{label} 必须是 UTC 时间")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as error:
            raise WorkspaceIntegrityError(f"{label} 无法解析") from error
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise WorkspaceIntegrityError(f"{label} 必须包含时区")
        formatted = format_utc(parsed)
        if require_canonical and formatted != value:
            raise WorkspaceIntegrityError(f"{label} 必须是规范 UTC 时间")
        return formatted

    @staticmethod
    def _version(value: Any, label: str) -> str:
        if not isinstance(value, str) or not _VERSION_RE.fullmatch(value):
            raise WorkspaceIntegrityError(f"{label} 无效")
        return value

    @staticmethod
    def _safe_key(value: Any, label: str) -> str:
        if not isinstance(value, str) or not _SAFE_KEY_RE.fullmatch(value):
            raise WorkspaceIntegrityError(f"{label} 名称无效")
        return value

    @classmethod
    def _validate_completeness(cls, value: Any) -> None:
        if not isinstance(value, dict) or not value:
            raise WorkspaceIntegrityError("dataset_completeness 无效")
        for name, status_value in value.items():
            cls._safe_key(name, "dataset")
            if status_value not in VALID_COMPLETENESS:
                raise WorkspaceIntegrityError(f"数据集完整性状态无效：{name}")

    @classmethod
    def _validate_raw_hashes(cls, value: Any) -> None:
        if not isinstance(value, dict):
            raise WorkspaceIntegrityError("raw_hashes 无效")
        for name, hashes in value.items():
            cls._safe_key(name, "raw hash dataset")
            if not isinstance(hashes, list) or not all(
                isinstance(digest, str) and _SHA256_RE.fullmatch(digest)
                for digest in hashes
            ):
                raise WorkspaceIntegrityError(f"原始数据集哈希无效：{name}")

    @staticmethod
    def _validate_actual_budget(value: Any) -> None:
        if not isinstance(value, dict) or set(value) != {"max_pages"}:
            raise WorkspaceIntegrityError("actual_budget 结构无效")
        max_pages = value["max_pages"]
        if (
            isinstance(max_pages, bool)
            or not isinstance(max_pages, int)
            or max_pages <= 0
        ):
            raise WorkspaceIntegrityError("actual_budget.max_pages 无效")

    @classmethod
    def _validate_limits(cls, value: Any) -> None:
        if not isinstance(value, list):
            raise WorkspaceIntegrityError("triggered_limits 必须是数组")
        for item in value:
            if (
                not isinstance(item, dict)
                or "name" not in item
                or not set(item).issubset(_LIMIT_FIELDS)
            ):
                raise WorkspaceIntegrityError("triggered_limits 条目无效")
            cls._safe_key(item["name"], "triggered limit")
            if "dataset" in item:
                cls._safe_key(item["dataset"], "triggered limit dataset")
            if "reason" in item:
                cls._safe_metadata_text(item["reason"], "triggered limit reason")
            for key in ("limit", "observed"):
                if key not in item:
                    continue
                number = item[key]
                if (
                    isinstance(number, bool)
                    or not isinstance(number, (int, float))
                    or (isinstance(number, float) and not math.isfinite(number))
                    or number < 0
                ):
                    raise WorkspaceIntegrityError(f"triggered limit {key} 无效")

    @classmethod
    def _safe_metadata_text(cls, value: Any, label: str) -> str:
        if not isinstance(value, str) or not value or value != value.strip():
            raise WorkspaceIntegrityError(f"{label} 无效")
        if (
            cls._contains_control(value)
            or not _SAFE_METADATA_TEXT_RE.fullmatch(value)
            or "/" in value
            or "\\" in value
            or _WINDOWS_ABSOLUTE_RE.match(value)
            or "://" in value
            or _SENSITIVE_METADATA_TEXT_RE.search(value)
            or _OPAQUE_CREDENTIAL_RE.search(value)
            or _IPV4_ADDRESS_RE.search(value)
            or cls._contains_long_numeric_identifier(value)
        ):
            raise WorkspaceIntegrityError(f"{label} 包含不安全文本")
        return value

    @classmethod
    def _validate_file_entries(cls, value: Any) -> list[tuple[str, str]]:
        if not isinstance(value, list) or not value:
            raise WorkspaceIntegrityError("manifest 缺少 files")
        files: list[tuple[str, str]] = []
        seen: set[str] = set()
        for entry in value:
            if not isinstance(entry, dict) or set(entry) != _FILE_FIELDS:
                raise WorkspaceIntegrityError("manifest 文件条目字段无效")
            relative = cls._safe_relative_path(entry["path"])
            digest = entry["sha256"]
            if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
                raise WorkspaceIntegrityError(f"文件缺少有效 SHA-256：{relative}")
            if relative in seen:
                raise WorkspaceIntegrityError(f"manifest 重复引用文件：{relative}")
            seen.add(relative)
            files.append((relative, digest))
        return files

    @staticmethod
    def _declared_directory_paths(
        files: tuple[tuple[str, str], ...] | list[tuple[str, str]],
    ) -> set[str]:
        directories: set[str] = set()
        for relative, _ in files:
            parts = PurePosixPath(relative).parts[:-1]
            for length in range(1, len(parts) + 1):
                directories.add(PurePosixPath(*parts[:length]).as_posix())
        return directories

    @staticmethod
    def _contains_control(value: str) -> bool:
        return any(ord(character) < 32 or ord(character) == 127 for character in value)

    @staticmethod
    def _contains_long_numeric_identifier(value: str) -> bool:
        return any(
            sum(character.isascii() and character.isdigit() for character in candidate)
            >= 10
            for candidate in _NUMERIC_IDENTIFIER_CANDIDATE_RE.findall(value)
        )

    @classmethod
    def _ensure_finite_json_values(cls, value: Any) -> None:
        if isinstance(value, float) and not math.isfinite(value):
            raise WorkspaceIntegrityError("JSON 数值必须是有限值")
        if isinstance(value, dict):
            for item in value.values():
                cls._ensure_finite_json_values(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                cls._ensure_finite_json_values(item)

    @staticmethod
    def _canonical_json_bytes(value: Any) -> bytes:
        try:
            return json.dumps(
                value,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError) as error:
            raise WorkspaceIntegrityError("snapshot manifest 不是安全 JSON") from error

    @classmethod
    def _manifest_hash(cls, manifest: dict[str, object]) -> str:
        return hashlib.sha256(cls._canonical_json_bytes(manifest)).hexdigest()

    @contextmanager
    def _open_regular_relative(self, root: Path, relative: str) -> Iterator[BinaryIO]:
        try:
            root_fd = _open_directory_path(root)
        except OSError as error:
            raise WorkspaceIntegrityError("无法安全打开证据目录") from error
        try:
            with self._open_regular_relative_fd(root_fd, relative) as handle:
                yield handle
        finally:
            os.close(root_fd)

    @contextmanager
    def _open_regular_relative_fd(
        self, root_fd: int, relative: str
    ) -> Iterator[BinaryIO]:
        parts = self._relative_parts_for_io(relative)
        directory_fds: list[int] = []
        file_descriptor: int | None = None
        try:
            directory_fds.append(os.dup(root_fd))
            self._require_same_directory_fd(directory_fds[0], "evidence directory")
            for part in parts[:-1]:
                child_fd = self._open_directory_at(
                    directory_fds[-1], part, f"证据目录：{relative}"
                )
                try:
                    self._require_entry_matches_fd(
                        directory_fds[-1],
                        part,
                        child_fd,
                        f"证据目录：{relative}",
                    )
                except WorkspaceIntegrityError:
                    os.close(child_fd)
                    raise
                directory_fds.append(child_fd)
            file_descriptor = os.open(parts[-1], _FILE_FLAGS, dir_fd=directory_fds[-1])
            opened = os.fstat(file_descriptor)
            named = os.stat(parts[-1], dir_fd=directory_fds[-1], follow_symlinks=False)
            if (
                not stat.S_ISREG(opened.st_mode)
                or not stat.S_ISREG(named.st_mode)
                or _identity(opened) != _identity(named)
            ):
                raise WorkspaceIntegrityError(f"证据不是普通文件：{relative}")
            if opened.st_nlink != 1 or named.st_nlink != 1:
                raise WorkspaceIntegrityError(f"证据文件不得具有硬链接：{relative}")
            with os.fdopen(file_descriptor, "rb") as handle:
                file_descriptor = None
                yield handle
        except WorkspaceIntegrityError:
            raise
        except OSError as error:
            raise WorkspaceIntegrityError(
                f"无法安全读取证据文件：{relative}"
            ) from error
        finally:
            if file_descriptor is not None:
                os.close(file_descriptor)
            for directory_fd in reversed(directory_fds):
                os.close(directory_fd)

    @staticmethod
    def _relative_parts_for_io(relative: str) -> tuple[str, ...]:
        if (
            not isinstance(relative, str)
            or not relative
            or DesktopWorkspace._contains_control(relative)
            or "\\" in relative
            or relative.startswith("/")
            or _WINDOWS_ABSOLUTE_RE.match(relative)
            or "://" in relative
        ):
            raise WorkspaceIntegrityError("证据文件路径无效")
        parts = tuple(relative.split("/"))
        if any(part in {"", ".", ".."} for part in parts):
            raise WorkspaceIntegrityError("证据文件路径无效")
        return parts

    def _read_relative_bytes(self, root: Path, relative: str) -> bytes:
        try:
            root_fd = _open_directory_path(root)
        except OSError as error:
            raise WorkspaceIntegrityError("无法安全打开证据目录") from error
        try:
            return self._read_relative_bytes_fd(root_fd, relative)
        finally:
            os.close(root_fd)

    def _read_relative_bytes_fd(self, root_fd: int, relative: str) -> bytes:
        with self._open_regular_relative_fd(root_fd, relative) as handle:
            before = os.fstat(handle.fileno())
            content = handle.read()
            after = os.fstat(handle.fileno())
        self._require_unchanged_file(before, after, relative)
        return content

    def _read_manifest(self, root: Path) -> tuple[dict[str, Any], bytes]:
        try:
            root_fd = _open_directory_path(root)
        except OSError as error:
            raise WorkspaceIntegrityError("无法安全打开 manifest 目录") from error
        try:
            return self._read_manifest_fd(root_fd)
        finally:
            os.close(root_fd)

    def _read_manifest_fd(self, root_fd: int) -> tuple[dict[str, Any], bytes]:
        manifest_bytes = self._read_relative_bytes_fd(root_fd, _MANIFEST_NAME)
        text = manifest_bytes.decode("utf-8")
        manifest = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_json_keys,
            parse_constant=_reject_json_constant,
            parse_float=_parse_json_float,
        )
        if not isinstance(manifest, dict):
            raise WorkspaceIntegrityError("snapshot manifest 必须是对象")
        self._ensure_finite_json_values(manifest)
        if manifest_bytes != self._canonical_json_bytes(manifest):
            raise WorkspaceIntegrityError("snapshot manifest 字节不是规范 JSON")
        return manifest, manifest_bytes

    def _sha256_relative_file(self, root: Path, relative: str) -> str:
        try:
            root_fd = _open_directory_path(root)
        except OSError as error:
            raise WorkspaceIntegrityError("无法安全打开证据目录") from error
        try:
            return self._sha256_relative_file_fd(root_fd, relative)
        finally:
            os.close(root_fd)

    def _sha256_relative_file_fd(self, root_fd: int, relative: str) -> str:
        digest = hashlib.sha256()
        with self._open_regular_relative_fd(root_fd, relative) as handle:
            before = os.fstat(handle.fileno())
            for block in iter(lambda: handle.read(65536), b""):
                digest.update(block)
            after = os.fstat(handle.fileno())
        self._require_unchanged_file(before, after, relative)
        return digest.hexdigest()

    def _copy_verified_file(
        self,
        source_root: Path,
        relative: str,
        destination: Path,
        *,
        expected_hash: str,
        source_root_fd: int | None = None,
        destination_parent_fd: int | None = None,
        destination_name: str | None = None,
    ) -> None:
        del source_root, destination
        if (
            source_root_fd is None
            or destination_parent_fd is None
            or destination_name is None
        ):
            raise WorkspaceIntegrityError("导出目标目录描述符不可用")
        self._require_same_directory_fd(destination_parent_fd, "temporary export")
        digest = hashlib.sha256()
        target_fd: int | None = None
        target_identity: tuple[int, int] | None = None
        completed = False
        try:
            with self._open_regular_relative_fd(source_root_fd, relative) as source:
                before = os.fstat(source.fileno())
                target_fd = os.open(
                    destination_name,
                    _WRITE_FILE_FLAGS,
                    0o600,
                    dir_fd=destination_parent_fd,
                )
                target_details = os.fstat(target_fd)
                if not stat.S_ISREG(target_details.st_mode):
                    raise WorkspaceIntegrityError("导出目标必须是普通文件")
                target_identity = _identity(target_details)
                with os.fdopen(target_fd, "wb") as target:
                    target_fd = None
                    for block in iter(lambda: source.read(65536), b""):
                        target.write(block)
                        digest.update(block)
                    target.flush()
                    os.fsync(target.fileno())
                after = os.fstat(source.fileno())
            self._require_unchanged_file(before, after, relative)
            if digest.hexdigest() != expected_hash:
                raise WorkspaceIntegrityError(f"导出文件哈希不匹配：{relative}")
            completed = True
        except FileExistsError as error:
            raise WorkspaceIntegrityError("导出目标文件已存在，不覆盖") from error
        except WorkspaceIntegrityError:
            raise
        except OSError as error:
            raise WorkspaceIntegrityError(
                f"无法安全复制导出文件：{relative}"
            ) from error
        finally:
            if target_fd is not None:
                os.close(target_fd)
            if not completed and target_identity is not None:
                self._best_effort_unlink_at_if_same(
                    destination_parent_fd, destination_name, target_identity
                )

    def _open_or_create_directory_path_at(
        self, parent_fd: int, parts: tuple[str, ...], label: str
    ) -> int:
        current_fd = os.dup(parent_fd)
        try:
            self._require_same_directory_fd(current_fd, label)
            for part in parts:
                if part in {"", ".", ".."} or "/" in part or "\\" in part:
                    raise WorkspaceIntegrityError(f"{label} 目录名称无效")
                try:
                    os.mkdir(part, 0o700, dir_fd=current_fd)
                except FileExistsError:
                    pass
                next_fd = self._open_directory_at(current_fd, part, label)
                try:
                    self._require_entry_matches_fd(current_fd, part, next_fd, label)
                except WorkspaceIntegrityError:
                    os.close(next_fd)
                    raise
                os.close(current_fd)
                current_fd = next_fd
            return current_fd
        except WorkspaceIntegrityError:
            os.close(current_fd)
            raise
        except OSError as error:
            os.close(current_fd)
            raise WorkspaceIntegrityError(f"{label} 目录不可安全创建") from error

    @staticmethod
    def _require_unchanged_file(
        before: os.stat_result, after: os.stat_result, label: str
    ) -> None:
        identity_before = (
            before.st_dev,
            before.st_ino,
            before.st_nlink,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        )
        identity_after = (
            after.st_dev,
            after.st_ino,
            after.st_nlink,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        )
        if identity_before != identity_after:
            raise WorkspaceIntegrityError(f"证据文件在读取期间发生变化：{label}")

    @staticmethod
    def _write_new_file_at(
        parent_fd: int, name: str, content: bytes
    ) -> tuple[int, int]:
        file_descriptor: int | None = None
        file_identity: tuple[int, int] | None = None
        completed = False
        try:
            file_descriptor = os.open(name, _WRITE_FILE_FLAGS, 0o600, dir_fd=parent_fd)
            details = os.fstat(file_descriptor)
            if not stat.S_ISREG(details.st_mode):
                raise WorkspaceIntegrityError("目标文件必须是普通文件")
            if details.st_nlink != 1:
                raise WorkspaceIntegrityError("目标文件不得具有硬链接")
            file_identity = _identity(details)
            with os.fdopen(file_descriptor, "wb") as handle:
                file_descriptor = None
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            named = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            if (
                not stat.S_ISREG(named.st_mode)
                or _identity(named) != file_identity
                or named.st_nlink != 1
            ):
                raise WorkspaceIntegrityError("目标文件在写入期间发生变化")
            completed = True
            return file_identity
        except FileExistsError as error:
            raise WorkspaceIntegrityError("目标文件已存在，不覆盖既有文件") from error
        except WorkspaceIntegrityError:
            raise
        except OSError as error:
            raise WorkspaceIntegrityError("无法安全创建目标文件") from error
        finally:
            if file_descriptor is not None:
                os.close(file_descriptor)
            if not completed and file_identity is not None:
                DesktopWorkspace._best_effort_unlink_at_if_same(
                    parent_fd, name, file_identity
                )

    @staticmethod
    def _atomic_write_json(
        path: Path,
        data: dict[str, object],
        *,
        parent_fd: int | None = None,
        name: str | None = None,
    ) -> tuple[int, int]:
        if parent_fd is None or name is None or path.name != name or "/" in name:
            raise WorkspaceIntegrityError("桌面 manifest 目录描述符不可用")
        content = DesktopWorkspace._canonical_json_bytes(data)
        try:
            if _path_exists_no_follow(path):
                raise WorkspaceIntegrityError("保留 manifest 文件已存在")
            return DesktopWorkspace._write_new_file_at(parent_fd, name, content)
        except WorkspaceIntegrityError as error:
            raise WorkspaceIntegrityError(
                "保留 manifest 文件已存在或无法安全写入"
            ) from error
        except OSError as error:
            raise WorkspaceIntegrityError("无法安全写入桌面 manifest") from error

    @staticmethod
    def _best_effort_unlink_at(parent_fd: int, name: str) -> None:
        try:
            details = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except OSError:
            return
        DesktopWorkspace._best_effort_unlink_at_if_same(
            parent_fd, name, _identity(details)
        )

    @staticmethod
    def _best_effort_unlink_at_if_same(
        parent_fd: int, name: str, expected_identity: tuple[int, int]
    ) -> None:
        try:
            details = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except OSError:
            return
        if _identity(details) != expected_identity:
            return
        try:
            os.unlink(name, dir_fd=parent_fd)
        except OSError:
            pass

    @classmethod
    def _best_effort_remove_entry_at(
        cls,
        parent_fd: int,
        name: str,
        *,
        expected_identity: tuple[int, int] | None = None,
    ) -> None:
        try:
            details = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except OSError:
            return
        entry_identity = _identity(details)
        if expected_identity is not None and entry_identity != expected_identity:
            return
        if not stat.S_ISDIR(details.st_mode) or stat.S_ISLNK(details.st_mode):
            cls._best_effort_unlink_at_if_same(parent_fd, name, entry_identity)
            return

        child_fd: int | None = None
        try:
            child_fd = os.open(name, _DIRECTORY_FLAGS, dir_fd=parent_fd)
            opened = os.fstat(child_fd)
            if _identity(opened) != entry_identity:
                return
            os.fchmod(
                child_fd,
                stat.S_IMODE(opened.st_mode)
                | stat.S_IRUSR
                | stat.S_IWUSR
                | stat.S_IXUSR,
            )
            for child_name in os.listdir(child_fd):
                cls._best_effort_remove_entry_at(child_fd, child_name)
        except OSError:
            return
        finally:
            if child_fd is not None:
                os.close(child_fd)

        try:
            current = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            if (
                not stat.S_ISDIR(current.st_mode)
                or _identity(current) != entry_identity
            ):
                return
            os.rmdir(name, dir_fd=parent_fd)
        except OSError:
            pass
