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
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO
from uuid import uuid4

from repobrief.application.desktop.models import SnapshotRecord
from repobrief.domain.analysis_rules import format_utc
from repobrief.domain.schemas import (
    ANALYZER_VERSION,
    EXPECTED_MANIFEST_SCHEMA_VERSION,
    REPOSITORY_RE,
    VALID_COMPLETENESS,
)

DESKTOP_MANIFEST_VERSION = 1
_MANIFEST_NAME = "snapshot-manifest.json"
_MANAGED_CHILDREN = ("staging", "snapshots", "exports", "trash")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
_SAFE_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_WINDOWS_ABSOLUTE_RE = re.compile(r"^[A-Za-z]:[\\/]")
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
        self._close_descriptors()

    def _close_descriptors(self) -> None:
        """Close owned descriptors without allowing cleanup to escape."""

        managed = getattr(self, "_managed_root_fds", {})
        for descriptor in list(managed.values()):
            try:
                os.close(descriptor)
            except OSError:
                pass
        managed.clear()
        root_fd = getattr(self, "_root_fd", None)
        if root_fd is not None:
            try:
                os.close(root_fd)
            except OSError:
                pass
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
                published = False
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
                        _rename_no_replace(
                            staging_path,
                            final,
                            source_parent_fd=staging_parent_fd,
                            destination_parent_fd=snapshots_fd,
                            source_name=task_id,
                            destination_name=snapshot_id,
                        )
                        try:
                            self._assert_managed_roots()
                            self._require_entry_matches_fd(
                                snapshots_fd,
                                snapshot_id,
                                staging_fd,
                                "published snapshot",
                            )
                            self._require_same_managed_root_fd(
                                "snapshots", snapshots_fd
                            )
                            self._require_same_managed_root_fd(
                                "staging", staging_parent_fd
                            )
                        except WorkspaceIntegrityError:
                            try:
                                _rename_no_replace_at(
                                    snapshots_fd,
                                    snapshot_id,
                                    staging_parent_fd,
                                    task_id,
                                    destination=staging_path,
                                )
                            except OSError as rollback_error:
                                raise WorkspaceIntegrityError(
                                    "发布后受控目录发生变化且无法回滚"
                                ) from rollback_error
                            raise
                    published = True
                except WorkspaceIntegrityError:
                    raise
                except OSError as error:
                    raise WorkspaceIntegrityError("无法原子发布桌面快照") from error
                finally:
                    if not published and manifest_identity is not None:
                        self._best_effort_unlink_at_if_same(
                            staging_fd, _MANIFEST_NAME, manifest_identity
                        )
                    os.close(staging_fd)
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

    def snapshot_paths(self, snapshot_id: str) -> SnapshotPaths:
        """Return paths derived only from a validated opaque snapshot ID."""

        snapshot_id = self._validate_id(snapshot_id, "snapshot ID")
        root = self.snapshots_root / snapshot_id
        return SnapshotPaths(snapshot_id, root, root / _MANIFEST_NAME)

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
                    _rename_no_replace(
                        temporary,
                        destination,
                        source_parent_fd=exports_fd,
                        destination_parent_fd=exports_fd,
                        source_name=temporary_name,
                        destination_name=snapshot_id,
                    )
                    try:
                        self._assert_managed_roots()
                        self._require_entry_matches_fd(
                            exports_fd,
                            snapshot_id,
                            temporary_fd,
                            "published export",
                        )
                        self._require_same_managed_root_fd("exports", exports_fd)
                        self._require_same_managed_root_fd("snapshots", snapshots_fd)
                        self._require_entry_matches_fd(
                            snapshots_fd, snapshot_id, source_fd, "snapshot"
                        )
                    except WorkspaceIntegrityError:
                        try:
                            _rename_no_replace_at(
                                exports_fd,
                                snapshot_id,
                                exports_fd,
                                temporary_name,
                                destination=temporary,
                            )
                        except OSError as rollback_error:
                            raise WorkspaceIntegrityError(
                                "导出后受控目录发生变化且无法回滚"
                            ) from rollback_error
                        raise
                    published = True
                finally:
                    if temporary_fd is not None:
                        os.close(temporary_fd)
                    if source_fd is not None:
                        os.close(source_fd)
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
                    _rename_no_replace(
                        source,
                        destination,
                        source_parent_fd=snapshots_fd,
                        destination_parent_fd=trash_fd,
                        source_name=snapshot_id,
                        destination_name=snapshot_id,
                    )
                    try:
                        self._assert_managed_roots()
                        self._require_entry_matches_fd(
                            trash_fd, snapshot_id, source_fd, "trashed snapshot"
                        )
                        self._require_same_managed_root_fd("trash", trash_fd)
                        self._require_same_managed_root_fd("snapshots", snapshots_fd)
                    except WorkspaceIntegrityError:
                        try:
                            _rename_no_replace_at(
                                trash_fd,
                                snapshot_id,
                                snapshots_fd,
                                snapshot_id,
                                destination=source,
                            )
                        except OSError as rollback_error:
                            raise WorkspaceIntegrityError(
                                "移动后受控目录发生变化且无法回滚"
                            ) from rollback_error
                        raise
                finally:
                    os.close(source_fd)
        except OSError as error:
            raise WorkspaceIntegrityError("无法移动快照到回收站") from error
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
            os.close(descriptor)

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

    def _controlled_staging(self, task_id: str, staging: Path) -> Path:
        expected = self.staging_root / task_id
        candidate = Path(staging).expanduser().absolute()
        if candidate != expected:
            raise WorkspaceIntegrityError("staging 必须是该任务的受控目录")
        self._assert_managed_roots()
        with self._managed_root_fd("staging") as staging_parent_fd:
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
        return candidate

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
        actual_files, actual_directories = self._inventory_tree_fd(root_fd)
        if _MANIFEST_NAME in actual_files or _MANIFEST_NAME in actual_directories:
            raise WorkspaceIntegrityError("staging 不得预先包含保留 manifest 文件")
        declared = dict(files)
        if set(actual_files) != set(declared):
            raise WorkspaceIntegrityError("manifest 未完整声明 staging 中的证据文件")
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
    ) -> SnapshotVerification:
        errors: list[str] = []
        try:
            validated = self._validate_desktop_manifest(
                manifest,
                expected_snapshot_id=expected_snapshot_id,
                expected_task_id=expected_task_id,
            )
            actual_files, _ = self._inventory_tree_fd(root_fd)
            declared = {relative for relative, _ in validated.files}
            if set(actual_files) != declared | {_MANIFEST_NAME}:
                raise WorkspaceIntegrityError("manifest 未完整覆盖快照文件")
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
            files, directories = self._inventory_tree_fd(root_fd)
        finally:
            os.close(root_fd)
        return {relative: root / relative for relative in files}, directories

    def _inventory_tree_fd(self, root_fd: int) -> tuple[set[str], set[str]]:
        self._require_same_directory_fd(root_fd, "evidence directory")
        files: dict[str, Path] = {}
        directories: set[str] = set()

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
                        visit(child_fd, relative_path)
                    finally:
                        os.close(child_fd)
                    continue
                if stat.S_ISREG(entry.st_mode):
                    files[relative] = Path()
                    continue
                raise WorkspaceIntegrityError(
                    f"证据目录只允许普通文件和普通目录：{relative}"
                )

        visit(root_fd, PurePosixPath())
        return set(files), directories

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
            or value.startswith(("/", "\\"))
            or _WINDOWS_ABSOLUTE_RE.match(value)
            or "://" in value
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
    def _contains_control(value: str) -> bool:
        return any(ord(character) < 32 or ord(character) == 127 for character in value)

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
    def _manifest_hash(manifest: dict[str, object]) -> str:
        try:
            encoded = json.dumps(
                manifest,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError) as error:
            raise WorkspaceIntegrityError("snapshot manifest 不是安全 JSON") from error
        return hashlib.sha256(encoded).hexdigest()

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
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        )
        identity_after = (
            after.st_dev,
            after.st_ino,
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
            file_identity = _identity(details)
            with os.fdopen(file_descriptor, "wb") as handle:
                file_descriptor = None
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            named = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            if not stat.S_ISREG(named.st_mode) or _identity(named) != file_identity:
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
        try:
            content = (
                json.dumps(
                    data,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                    allow_nan=False,
                )
                + "\n"
            ).encode("utf-8")
        except (TypeError, ValueError) as error:
            raise WorkspaceIntegrityError("桌面 manifest 不是安全 JSON") from error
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
