"""Controlled, immutable desktop evidence workspace."""

from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import os
import re
import secrets
import shutil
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


def _require_export_descriptor_operations() -> None:
    if not (
        getattr(os, "O_NOFOLLOW", 0)
        and os.open in os.supports_dir_fd
        and os.mkdir in os.supports_dir_fd
        and os.unlink in os.supports_dir_fd
    ):
        raise WorkspaceIntegrityError("导出需要描述符相对的 no-follow 文件系统操作")


def _rename_no_replace(source: Path, destination: Path) -> None:
    """Atomically rename a directory while refusing an existing destination."""

    source_bytes = os.fsencode(source)
    destination_bytes = os.fsencode(destination)
    if sys.platform == "darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        renamex_np = libc.renamex_np
        renamex_np.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        renamex_np.restype = ctypes.c_int
        if renamex_np(source_bytes, destination_bytes, 0x00000004) != 0:
            error_number = ctypes.get_errno()
            raise OSError(error_number, os.strerror(error_number), destination)
        return
    if sys.platform.startswith("linux"):
        libc = ctypes.CDLL(None, use_errno=True)
        if not hasattr(libc, "renameat2"):
            raise OSError(errno.ENOTSUP, "atomic no-replace rename is unavailable")
        renameat2 = libc.renameat2
        renameat2.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        ]
        renameat2.restype = ctypes.c_int
        if renameat2(-100, source_bytes, -100, destination_bytes, 1) != 0:
            error_number = ctypes.get_errno()
            raise OSError(error_number, os.strerror(error_number), destination)
        return
    if os.name == "nt":
        os.rename(source, destination)
        return
    raise OSError(errno.ENOTSUP, "atomic no-replace rename is unavailable")


class DesktopWorkspace:
    """Own all desktop evidence paths below one caller-selected root."""

    def __init__(self, root: Path) -> None:
        requested_root = Path(root).expanduser().absolute()
        if _path_exists_no_follow(requested_root):
            self._require_directory(requested_root, "workspace root")
        else:
            requested_root.mkdir(parents=True)
        self.root = requested_root.resolve(strict=True)
        self._require_directory(self.root, "workspace root")

        managed: dict[str, Path] = {}
        for name in _MANAGED_CHILDREN:
            directory = self.root / name
            if _path_exists_no_follow(directory):
                self._require_directory(directory, f"managed {name} root")
            else:
                directory.mkdir()
            managed[name] = directory
        self.staging_root = managed["staging"]
        self.snapshots_root = managed["snapshots"]
        self.exports_root = managed["exports"]
        self.trash_root = managed["trash"]
        self._assert_managed_roots()

    def task_staging(self, task_id: str) -> Path:
        """Return the controlled staging directory for one opaque task ID."""

        task_id = self._validate_id(task_id, "task ID")
        self._assert_managed_roots()
        path = self.staging_root / task_id
        if _path_exists_no_follow(path):
            self._require_controlled_directory(path, self.staging_root, "task staging")
        else:
            path.mkdir()
        self._require_controlled_directory(path, self.staging_root, "task staging")
        return path

    def publish_snapshot(
        self, task_id: str, staging: Path, manifest: dict[str, object]
    ) -> SnapshotRecord:
        """Validate, seal, verify, and atomically publish one new snapshot."""

        task_id = self._validate_id(task_id, "task ID")
        self._assert_managed_roots()
        staging = self._controlled_staging(task_id, staging)
        files = self._validate_staging_evidence(staging, manifest)
        snapshot_id = str(uuid4())
        final = self.snapshots_root / snapshot_id
        if _path_exists_no_follow(final):
            raise WorkspaceIntegrityError("生成的快照 ID 已存在")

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
        manifest_path = staging / _MANIFEST_NAME
        manifest_written = False
        try:
            self._atomic_write_json(manifest_path, desktop_manifest)
            manifest_written = True
            loaded, manifest_bytes = self._read_manifest(staging)
            verification = self._verify_directory(
                staging,
                loaded,
                expected_snapshot_id=snapshot_id,
                expected_task_id=task_id,
                manifest_bytes=manifest_bytes,
            )
            if not verification.verified:
                raise WorkspaceIntegrityError("发布前快照校验失败")
            self._assert_managed_roots()
            self._require_controlled_directory(
                staging, self.staging_root, "task staging"
            )
            if _path_exists_no_follow(final):
                raise WorkspaceIntegrityError("生成的快照 ID 已存在")
            _rename_no_replace(staging, final)
        except WorkspaceIntegrityError:
            if manifest_written and _path_exists_no_follow(staging):
                self._best_effort_unlink(manifest_path)
            raise
        except OSError as error:
            if manifest_written and _path_exists_no_follow(staging):
                self._best_effort_unlink(manifest_path)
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
            paths = self.snapshot_paths(snapshot_id)
            self._require_controlled_directory(
                paths.root, self.snapshots_root, "snapshot"
            )
            manifest, manifest_bytes = self._read_manifest(paths.root)
            return self._verify_directory(
                paths.root,
                manifest,
                expected_snapshot_id=snapshot_id,
                manifest_bytes=manifest_bytes,
            )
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
        _require_export_descriptor_operations()
        self._assert_managed_roots()
        verification = self.verify_snapshot(snapshot_id)
        if not verification.verified:
            raise WorkspaceIntegrityError("不能导出未通过校验的快照")

        self._assert_managed_roots()
        source = self.snapshot_paths(snapshot_id).root
        self._require_controlled_directory(source, self.snapshots_root, "snapshot")
        destination = self.exports_root / snapshot_id
        if _path_exists_no_follow(destination):
            raise WorkspaceIntegrityError("导出目录已存在，不覆盖既有导出")
        temporary = self.exports_root / f".{snapshot_id}.tmp-{uuid4().hex}"
        exports_fd: int | None = None
        temporary_fd: int | None = None
        try:
            exports_fd = os.open(self.exports_root, _DIRECTORY_FLAGS)
            os.mkdir(temporary.name, 0o700, dir_fd=exports_fd)
            temporary_fd = os.open(temporary.name, _DIRECTORY_FLAGS, dir_fd=exports_fd)
            manifest, manifest_bytes = self._read_manifest(source)
            validated = self._validate_desktop_manifest(
                manifest, expected_snapshot_id=snapshot_id
            )
            source_verification = self._verify_directory(
                source,
                manifest,
                expected_snapshot_id=snapshot_id,
                manifest_bytes=manifest_bytes,
            )
            if not source_verification.verified:
                raise WorkspaceIntegrityError("导出前快照校验失败")

            self._write_new_file_at(temporary_fd, _MANIFEST_NAME, manifest_bytes)
            for relative, expected_hash in validated.files:
                destination_file = temporary / relative
                parts = PurePosixPath(relative).parts
                destination_parent_fd = self._open_or_create_directory_at(
                    temporary_fd, parts[:-1], "temporary export"
                )
                try:
                    self._copy_verified_file(
                        source,
                        relative,
                        destination_file,
                        expected_hash=expected_hash,
                        destination_parent_fd=destination_parent_fd,
                        destination_name=parts[-1],
                    )
                finally:
                    os.close(destination_parent_fd)

            final_source_verification = self._verify_directory(
                source,
                manifest,
                expected_snapshot_id=snapshot_id,
                manifest_bytes=manifest_bytes,
            )
            if not final_source_verification.verified:
                raise WorkspaceIntegrityError("导出时快照内容发生变化")
            exported_manifest, exported_bytes = self._read_manifest(temporary)
            temporary_verification = self._verify_directory(
                temporary,
                exported_manifest,
                expected_snapshot_id=snapshot_id,
                manifest_bytes=exported_bytes,
            )
            if not temporary_verification.verified:
                raise WorkspaceIntegrityError("临时导出校验失败")

            self._assert_managed_roots()
            self._require_controlled_directory(
                temporary, self.exports_root, "temporary export"
            )
            if _path_exists_no_follow(destination):
                raise WorkspaceIntegrityError("导出目录已存在，不覆盖既有导出")
            _rename_no_replace(temporary, destination)
        except WorkspaceIntegrityError:
            self._best_effort_remove_tree(temporary)
            raise
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            self._best_effort_remove_tree(temporary)
            raise WorkspaceIntegrityError("无法创建快照导出") from error
        finally:
            if temporary_fd is not None:
                os.close(temporary_fd)
            if exports_fd is not None:
                os.close(exports_fd)
        return destination

    def move_snapshot_to_trash(self, snapshot_id: str) -> Path:
        """Move a snapshot to recoverable trash without recursive deletion."""

        snapshot_id = self._validate_id(snapshot_id, "snapshot ID")
        self._assert_managed_roots()
        source = self.snapshot_paths(snapshot_id).root
        destination = self.trash_root / snapshot_id
        self._require_controlled_directory(source, self.snapshots_root, "snapshot")
        if _path_exists_no_follow(destination):
            raise WorkspaceIntegrityError("回收站目标已存在，不覆盖既有快照")
        try:
            self._assert_managed_roots()
            self._require_controlled_directory(source, self.snapshots_root, "snapshot")
            _rename_no_replace(source, destination)
        except OSError as error:
            raise WorkspaceIntegrityError("无法移动快照到回收站") from error
        return destination

    def _assert_managed_roots(self) -> None:
        self._require_directory(self.root, "workspace root")
        if self.root.resolve(strict=True) != self.root:
            raise WorkspaceIntegrityError("workspace root 不是受控目录")
        for name in _MANAGED_CHILDREN:
            directory = self.root / name
            self._require_directory(directory, f"managed {name} root")
            if (
                directory.parent != self.root
                or directory.resolve(strict=True) != directory
            ):
                raise WorkspaceIntegrityError(f"managed {name} root 不是受控目录")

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
        self._require_controlled_directory(candidate, self.staging_root, "task staging")
        return candidate

    @staticmethod
    def _validate_id(value: Any, label: str) -> str:
        if not isinstance(value, str) or not _ID_RE.fullmatch(value):
            raise WorkspaceIntegrityError(f"{label}无效")
        return value

    def _validate_staging_evidence(
        self, staging: Path, manifest: dict[str, object]
    ) -> list[dict[str, str]]:
        if not isinstance(manifest, dict):
            raise WorkspaceIntegrityError("manifest 必须是 JSON 对象")
        files = self._validate_file_entries(manifest.get("files"))
        actual_files, actual_directories = self._inventory_tree(staging)
        if _MANIFEST_NAME in actual_files or _MANIFEST_NAME in actual_directories:
            raise WorkspaceIntegrityError("staging 不得预先包含保留 manifest 文件")
        declared = dict(files)
        if set(actual_files) != set(declared):
            raise WorkspaceIntegrityError("manifest 未完整声明 staging 中的证据文件")
        for relative, expected_hash in files:
            if self._sha256_relative_file(staging, relative) != expected_hash:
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
        if set(manifest) != _DESKTOP_MANIFEST_FIELDS:
            raise WorkspaceIntegrityError(
                "snapshot manifest 字段不完整或包含未声明字段"
            )
        if manifest["desktop_manifest_version"] != DESKTOP_MANIFEST_VERSION:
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
        errors: list[str] = []
        try:
            validated = self._validate_desktop_manifest(
                manifest,
                expected_snapshot_id=expected_snapshot_id,
                expected_task_id=expected_task_id,
            )
            actual_files, _ = self._inventory_tree(root)
            declared = {relative for relative, _ in validated.files}
            if set(actual_files) != declared | {_MANIFEST_NAME}:
                raise WorkspaceIntegrityError("manifest 未完整覆盖快照文件")
            for relative, expected_hash in validated.files:
                if self._sha256_relative_file(root, relative) != expected_hash:
                    raise WorkspaceIntegrityError(f"文件哈希不匹配：{relative}")
            if manifest_bytes is not None:
                current_bytes = self._read_relative_bytes(root, _MANIFEST_NAME)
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
        self._require_directory(root, "evidence directory")
        files: dict[str, Path] = {}
        directories: set[str] = set()

        def visit(directory: Path, prefix: PurePosixPath) -> None:
            try:
                with os.scandir(directory) as iterator:
                    entries = sorted(iterator, key=lambda item: item.name)
            except OSError as error:
                raise WorkspaceIntegrityError("无法读取证据目录") from error
            for entry in entries:
                relative_path = prefix / entry.name
                relative = relative_path.as_posix()
                try:
                    mode = entry.stat(follow_symlinks=False).st_mode
                except OSError as error:
                    raise WorkspaceIntegrityError(
                        f"无法读取文件系统条目：{relative}"
                    ) from error
                if stat.S_ISLNK(mode):
                    raise WorkspaceIntegrityError(
                        f"证据目录不得包含符号链接：{relative}"
                    )
                if stat.S_ISDIR(mode):
                    directories.add(relative)
                    visit(Path(entry.path), relative_path)
                    continue
                if stat.S_ISREG(mode):
                    files[relative] = Path(entry.path)
                    continue
                raise WorkspaceIntegrityError(
                    f"证据目录只允许普通文件和普通目录：{relative}"
                )

        visit(root, PurePosixPath())
        return files, directories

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

    @staticmethod
    def _manifest_hash(manifest: dict[str, object]) -> str:
        try:
            encoded = json.dumps(
                manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
        except (TypeError, ValueError) as error:
            raise WorkspaceIntegrityError("snapshot manifest 不是安全 JSON") from error
        return hashlib.sha256(encoded).hexdigest()

    @contextmanager
    def _open_regular_relative(self, root: Path, relative: str) -> Iterator[BinaryIO]:
        parts = PurePosixPath(relative).parts
        if not parts:
            raise WorkspaceIntegrityError("证据文件路径无效")
        directory_fds: list[int] = []
        file_descriptor: int | None = None
        try:
            if os.open in os.supports_dir_fd:
                directory_fds.append(os.open(root, _DIRECTORY_FLAGS))
                for part in parts[:-1]:
                    directory_fds.append(
                        os.open(part, _DIRECTORY_FLAGS, dir_fd=directory_fds[-1])
                    )
                file_descriptor = os.open(
                    parts[-1], _FILE_FLAGS, dir_fd=directory_fds[-1]
                )
            else:
                path = root.joinpath(*parts)
                mode = path.lstat().st_mode
                if not stat.S_ISREG(mode):
                    raise WorkspaceIntegrityError(f"证据不是普通文件：{relative}")
                file_descriptor = os.open(path, _FILE_FLAGS)
            file_stat = os.fstat(file_descriptor)
            if not stat.S_ISREG(file_stat.st_mode):
                raise WorkspaceIntegrityError(f"证据不是普通文件：{relative}")
            with os.fdopen(file_descriptor, "rb") as handle:
                file_descriptor = None
                yield handle
        except OSError as error:
            raise WorkspaceIntegrityError(
                f"无法安全读取证据文件：{relative}"
            ) from error
        finally:
            if file_descriptor is not None:
                os.close(file_descriptor)
            for directory_fd in reversed(directory_fds):
                os.close(directory_fd)

    def _read_relative_bytes(self, root: Path, relative: str) -> bytes:
        with self._open_regular_relative(root, relative) as handle:
            before = os.fstat(handle.fileno())
            content = handle.read()
            after = os.fstat(handle.fileno())
        self._require_unchanged_file(before, after, relative)
        return content

    def _read_manifest(self, root: Path) -> tuple[dict[str, Any], bytes]:
        manifest_bytes = self._read_relative_bytes(root, _MANIFEST_NAME)
        text = manifest_bytes.decode("utf-8")
        manifest = json.loads(text)
        if not isinstance(manifest, dict):
            raise WorkspaceIntegrityError("snapshot manifest 必须是对象")
        return manifest, manifest_bytes

    def _sha256_relative_file(self, root: Path, relative: str) -> str:
        digest = hashlib.sha256()
        with self._open_regular_relative(root, relative) as handle:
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
        destination_parent_fd: int,
        destination_name: str,
    ) -> None:
        digest = hashlib.sha256()
        target_fd: int | None = None
        try:
            with self._open_regular_relative(source_root, relative) as source:
                before = os.fstat(source.fileno())
                target_fd = os.open(
                    destination_name,
                    _WRITE_FILE_FLAGS,
                    0o600,
                    dir_fd=destination_parent_fd,
                )
                with os.fdopen(target_fd, "wb") as target:
                    target_fd = None
                    for block in iter(lambda: source.read(65536), b""):
                        target.write(block)
                        digest.update(block)
                after = os.fstat(source.fileno())
            self._require_unchanged_file(before, after, relative)
            if digest.hexdigest() != expected_hash:
                raise WorkspaceIntegrityError(f"导出文件哈希不匹配：{relative}")
        except Exception:
            if target_fd is not None:
                os.close(target_fd)
            self._best_effort_unlink_at(destination_parent_fd, destination_name)
            raise

    @staticmethod
    def _open_or_create_directory_at(
        parent_fd: int, parts: tuple[str, ...], label: str
    ) -> int:
        current_fd = os.dup(parent_fd)
        try:
            for part in parts:
                try:
                    os.mkdir(part, 0o700, dir_fd=current_fd)
                except FileExistsError:
                    pass
                next_fd = os.open(part, _DIRECTORY_FLAGS, dir_fd=current_fd)
                os.close(current_fd)
                current_fd = next_fd
            return current_fd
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
        )
        identity_after = (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
        )
        if identity_before != identity_after:
            raise WorkspaceIntegrityError(f"证据文件在读取期间发生变化：{label}")

    @staticmethod
    def _write_new_file_at(parent_fd: int, name: str, content: bytes) -> None:
        file_descriptor: int | None = None
        try:
            file_descriptor = os.open(name, _WRITE_FILE_FLAGS, 0o600, dir_fd=parent_fd)
            with os.fdopen(file_descriptor, "wb") as handle:
                file_descriptor = None
                handle.write(content)
        except FileExistsError as error:
            raise WorkspaceIntegrityError("目标文件已存在，不覆盖既有文件") from error
        except OSError as error:
            raise WorkspaceIntegrityError("无法安全创建目标文件") from error
        finally:
            if file_descriptor is not None:
                os.close(file_descriptor)

    @staticmethod
    def _best_effort_unlink_at(parent_fd: int, name: str) -> None:
        try:
            os.unlink(name, dir_fd=parent_fd)
        except OSError:
            pass

    @staticmethod
    def _atomic_write_json(path: Path, data: dict[str, object]) -> None:
        temporary = path.with_name(f".{path.name}.tmp-{secrets.token_hex(4)}")
        try:
            with temporary.open("x", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.write("\n")
            if _path_exists_no_follow(path):
                raise WorkspaceIntegrityError("保留 manifest 文件已存在")
            os.replace(temporary, path)
        except WorkspaceIntegrityError:
            DesktopWorkspace._best_effort_unlink(temporary)
            raise
        except OSError as error:
            DesktopWorkspace._best_effort_unlink(temporary)
            raise WorkspaceIntegrityError("无法安全写入桌面 manifest") from error

    @staticmethod
    def _best_effort_unlink(path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    @staticmethod
    def _best_effort_remove_tree(path: Path) -> None:
        try:
            mode = path.lstat().st_mode
        except OSError:
            return
        try:
            if stat.S_ISDIR(mode) and not stat.S_ISLNK(mode):
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
        except OSError:
            pass
