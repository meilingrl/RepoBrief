"""Controlled, immutable desktop evidence workspace."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from repobrief.application.desktop.models import SnapshotRecord
from repobrief.domain.analysis_rules import format_utc
from repobrief.domain.schemas import ANALYZER_VERSION, REPOSITORY_RE, VALID_COMPLETENESS

DESKTOP_MANIFEST_VERSION = 1
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
_SAFE_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_UNSAFE_TEXT_RE = re.compile(
    r"(?i)(authorization|bearer\s|access[_ -]?token|api[_ -]?key|cookie|[a-z][a-z0-9+.-]*://|/users?/|/home/|[a-z]:\\)"
)
_LIMIT_KEYS = {"name", "reason", "limit", "observed", "dataset"}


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


class DesktopWorkspace:
    """Own all desktop evidence paths below one caller-selected root."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).expanduser().resolve()
        self.staging_root = self.root / "staging"
        self.snapshots_root = self.root / "snapshots"
        self.exports_root = self.root / "exports"
        self.trash_root = self.root / "trash"
        for directory in (
            self.staging_root,
            self.snapshots_root,
            self.exports_root,
            self.trash_root,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def task_staging(self, task_id: str) -> Path:
        """Return the controlled staging directory for one opaque task ID."""

        task_id = self._validate_id(task_id, "task ID")
        path = self.staging_root / task_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def publish_snapshot(
        self, task_id: str, staging: Path, manifest: dict[str, object]
    ) -> SnapshotRecord:
        """Validate, seal, verify, and atomically publish one new snapshot."""

        task_id = self._validate_id(task_id, "task ID")
        staging = self._controlled_staging(task_id, staging)
        files = self._validate_manifest_paths_and_hashes(staging, manifest)
        snapshot_id = str(uuid4())
        final = self.snapshots_root / snapshot_id
        if final.exists():
            raise WorkspaceIntegrityError("生成的快照 ID 已存在")

        desktop_manifest = self._desktop_manifest(
            task_id=task_id,
            snapshot_id=snapshot_id,
            manifest=manifest,
            files=files,
        )
        self._atomic_write_json(staging / "snapshot-manifest.json", desktop_manifest)
        verification = self._verify_directory(
            staging, desktop_manifest, expected_snapshot_id=snapshot_id
        )
        if not verification.verified:
            raise WorkspaceIntegrityError("发布前快照校验失败")

        try:
            os.replace(staging, final)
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
        paths = self.snapshot_paths(snapshot_id)
        try:
            with paths.manifest.open(encoding="utf-8") as handle:
                manifest = json.load(handle)
        except (OSError, json.JSONDecodeError):
            return SnapshotVerification(
                snapshot_id, False, ("snapshot manifest unreadable",)
            )
        if not isinstance(manifest, dict):
            return SnapshotVerification(
                snapshot_id, False, ("snapshot manifest invalid",)
            )
        return self._verify_directory(
            paths.root, manifest, expected_snapshot_id=snapshot_id
        )

    def snapshot_paths(self, snapshot_id: str) -> SnapshotPaths:
        """Return paths derived only from a validated opaque snapshot ID."""

        snapshot_id = self._validate_id(snapshot_id, "snapshot ID")
        root = self.snapshots_root / snapshot_id
        return SnapshotPaths(snapshot_id, root, root / "snapshot-manifest.json")

    def export_snapshot(self, snapshot_id: str) -> Path:
        """Copy one verified snapshot into its controlled export directory."""

        snapshot_id = self._validate_id(snapshot_id, "snapshot ID")
        verification = self.verify_snapshot(snapshot_id)
        if not verification.verified:
            raise WorkspaceIntegrityError("不能导出未通过校验的快照")
        source = self.snapshot_paths(snapshot_id).root
        destination = self.exports_root / snapshot_id
        if destination.exists():
            raise WorkspaceIntegrityError("导出目录已存在，不覆盖既有导出")
        temporary = self.exports_root / f".{snapshot_id}.tmp-{uuid4().hex}"
        try:
            shutil.copytree(source, temporary, symlinks=False)
            os.replace(temporary, destination)
        except OSError as error:
            if temporary.exists():
                os.replace(temporary, self.trash_root / f"export-{uuid4()}")
            raise WorkspaceIntegrityError("无法创建快照导出") from error
        return destination

    def move_snapshot_to_trash(self, snapshot_id: str) -> Path:
        """Move a snapshot to recoverable trash without recursive deletion."""

        snapshot_id = self._validate_id(snapshot_id, "snapshot ID")
        source = self.snapshot_paths(snapshot_id).root
        destination = self.trash_root / snapshot_id
        if not source.exists():
            raise WorkspaceIntegrityError("快照不存在")
        if destination.exists():
            raise WorkspaceIntegrityError("回收站目标已存在，不覆盖既有快照")
        try:
            os.replace(source, destination)
        except OSError as error:
            raise WorkspaceIntegrityError("无法移动快照到回收站") from error
        return destination

    def _controlled_staging(self, task_id: str, staging: Path) -> Path:
        expected = self.task_staging(task_id).resolve()
        candidate = Path(staging).resolve()
        if candidate != expected or not candidate.is_dir():
            raise WorkspaceIntegrityError("staging 必须是该任务的受控目录")
        return candidate

    @staticmethod
    def _validate_id(value: str, label: str) -> str:
        if not isinstance(value, str) or not _ID_RE.fullmatch(value):
            raise WorkspaceIntegrityError(f"{label}无效")
        return value

    def _validate_manifest_paths_and_hashes(
        self, staging: Path, manifest: dict[str, object]
    ) -> list[dict[str, str]]:
        if not isinstance(manifest, dict):
            raise WorkspaceIntegrityError("manifest 必须是 JSON 对象")
        files_value = manifest.get("files")
        if not isinstance(files_value, list) or not files_value:
            raise WorkspaceIntegrityError("manifest 缺少 files")
        declared: dict[str, str] = {}
        for entry in files_value:
            if not isinstance(entry, dict):
                raise WorkspaceIntegrityError("manifest 文件条目无效")
            relative = self._safe_relative_path(entry.get("path"))
            if relative == "snapshot-manifest.json":
                raise WorkspaceIntegrityError("不得声明保留 manifest 文件")
            digest = entry.get("sha256")
            if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
                raise WorkspaceIntegrityError(f"文件缺少有效 SHA-256：{relative}")
            if relative in declared:
                raise WorkspaceIntegrityError(f"manifest 重复引用文件：{relative}")
            path = staging / relative
            if not path.is_file() or path.is_symlink():
                raise WorkspaceIntegrityError(
                    f"manifest 文件不存在或不是普通文件：{relative}"
                )
            if self._sha256_file(path) != digest:
                raise WorkspaceIntegrityError(f"文件哈希不匹配：{relative}")
            declared[relative] = digest

        actual_paths: dict[str, Path] = {}
        for path in staging.rglob("*"):
            if path.is_symlink():
                raise WorkspaceIntegrityError("staging 不得包含符号链接")
            if path.is_file():
                relative = path.relative_to(staging).as_posix()
                if relative == "snapshot-manifest.json":
                    raise WorkspaceIntegrityError(
                        "staging 不得预先包含保留 manifest 文件"
                    )
                actual_paths[relative] = path
        if set(actual_paths) != set(declared):
            raise WorkspaceIntegrityError("manifest 未完整声明 staging 中的证据文件")
        return [{"path": path, "sha256": declared[path]} for path in sorted(declared)]

    def _desktop_manifest(
        self,
        *,
        task_id: str,
        snapshot_id: str,
        manifest: dict[str, object],
        files: list[dict[str, str]],
    ) -> dict[str, object]:
        required = (
            "repository",
            "branch",
            "requested_from",
            "requested_to_exclusive",
            "collected_at",
            "dataset_completeness",
            "raw_hashes",
            "analyzer_version",
            "raw_manifest_schema_version",
            "app_version",
            "actual_budget",
            "triggered_limits",
        )
        missing = [key for key in required if key not in manifest]
        if missing:
            raise WorkspaceIntegrityError(
                f"manifest 缺少必需事实：{', '.join(missing)}"
            )
        repository = manifest["repository"]
        if not isinstance(repository, str) or not REPOSITORY_RE.fullmatch(repository):
            raise WorkspaceIntegrityError("repository 无效")
        branch = self._safe_text(manifest["branch"], "branch")
        requested_from = self._format_time(manifest["requested_from"], "requested_from")
        requested_to = self._format_time(
            manifest["requested_to_exclusive"], "requested_to_exclusive"
        )
        collected_at = self._format_time(manifest["collected_at"], "collected_at")
        if requested_from >= requested_to:
            raise WorkspaceIntegrityError("UTC 时间范围无效")
        completeness = manifest["dataset_completeness"]
        if not isinstance(completeness, dict) or not completeness:
            raise WorkspaceIntegrityError("dataset_completeness 无效")
        clean_completeness = {}
        for name, value in completeness.items():
            self._safe_key(name, "dataset")
            if value not in VALID_COMPLETENESS:
                raise WorkspaceIntegrityError(f"数据集完整性状态无效：{name}")
            clean_completeness[name] = value
        raw_hashes = manifest["raw_hashes"]
        if not isinstance(raw_hashes, dict):
            raise WorkspaceIntegrityError("raw_hashes 无效")
        clean_hashes: dict[str, list[str]] = {}
        for name, values in raw_hashes.items():
            self._safe_key(name, "raw hash dataset")
            if not isinstance(values, list) or not all(
                isinstance(value, str) and _SHA256_RE.fullmatch(value)
                for value in values
            ):
                raise WorkspaceIntegrityError(f"原始数据集哈希无效：{name}")
            clean_hashes[name] = list(values)
        analyzer_version = self._version(
            manifest["analyzer_version"], "analyzer_version"
        )
        if analyzer_version != ANALYZER_VERSION:
            raise WorkspaceIntegrityError("analyzer_version 与当前分析器不一致")
        raw_schema = manifest["raw_manifest_schema_version"]
        if (
            isinstance(raw_schema, bool)
            or not isinstance(raw_schema, int)
            or raw_schema <= 0
        ):
            raise WorkspaceIntegrityError("raw_manifest_schema_version 无效")
        app_version = self._version(manifest["app_version"], "app_version")
        budget = self._safe_json_object(manifest["actual_budget"], "actual_budget")
        limits = self._safe_limits(manifest["triggered_limits"])
        desktop_manifest: dict[str, object] = {
            "desktop_manifest_version": DESKTOP_MANIFEST_VERSION,
            "task_id": task_id,
            "snapshot_id": snapshot_id,
            "repository": repository,
            "branch": branch,
            "requested_from": requested_from,
            "requested_to_exclusive": requested_to,
            "collected_at": collected_at,
            "created_at": format_utc(datetime.now(timezone.utc)),
            "dataset_completeness": clean_completeness,
            "raw_hashes": clean_hashes,
            "analyzer_version": analyzer_version,
            "raw_manifest_schema_version": raw_schema,
            "app_version": app_version,
            "actual_budget": budget,
            "triggered_limits": limits,
            "files": files,
        }
        desktop_manifest["manifest_sha256"] = self._manifest_hash(desktop_manifest)
        return desktop_manifest

    def _verify_directory(
        self,
        root: Path,
        manifest: dict[str, Any],
        *,
        expected_snapshot_id: str,
    ) -> SnapshotVerification:
        snapshot_id = str(manifest.get("snapshot_id", expected_snapshot_id))
        errors: list[str] = []
        try:
            files = manifest["files"]
            if manifest["desktop_manifest_version"] != DESKTOP_MANIFEST_VERSION:
                errors.append("unsupported desktop manifest version")
            if manifest["snapshot_id"] != expected_snapshot_id:
                errors.append("snapshot ID does not match directory")
            expected_manifest_hash = manifest.get("manifest_sha256")
            manifest_body = dict(manifest)
            manifest_body.pop("manifest_sha256", None)
            if (
                not isinstance(expected_manifest_hash, str)
                or not _SHA256_RE.fullmatch(expected_manifest_hash)
                or self._manifest_hash(manifest_body) != expected_manifest_hash
            ):
                errors.append("snapshot manifest hash mismatch")
            if not isinstance(files, list) or not files:
                errors.append("manifest files invalid")
            else:
                declared: set[str] = set()
                for entry in files:
                    if not isinstance(entry, dict):
                        errors.append("manifest file entry invalid")
                        continue
                    try:
                        relative = self._safe_relative_path(entry.get("path"))
                    except WorkspaceIntegrityError as error:
                        errors.append(str(error))
                        continue
                    digest = entry.get("sha256")
                    if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
                        errors.append(f"invalid SHA-256: {relative}")
                        continue
                    if relative in declared:
                        errors.append(f"duplicate file: {relative}")
                    declared.add(relative)
                    path = root / relative
                    if not path.is_file() or path.is_symlink():
                        errors.append(f"missing evidence: {relative}")
                    else:
                        try:
                            actual_hash = self._sha256_file(path)
                        except OSError:
                            errors.append(f"unreadable evidence: {relative}")
                        else:
                            if actual_hash != digest:
                                errors.append(f"hash mismatch: {relative}")
                actual = {
                    path.relative_to(root).as_posix()
                    for path in root.rglob("*")
                    if path.is_file() and not path.is_symlink()
                }
                actual.discard("snapshot-manifest.json")
                if actual != declared:
                    errors.append("manifest does not cover snapshot files")
                if any(path.is_symlink() for path in root.rglob("*")):
                    errors.append("snapshot contains a symbolic link")
        except (KeyError, TypeError):
            errors.append("snapshot manifest missing required fields")
        return SnapshotVerification(snapshot_id, not errors, tuple(errors))

    @staticmethod
    def _safe_relative_path(value: Any) -> str:
        if not isinstance(value, str) or not value:
            raise WorkspaceIntegrityError("文件路径缺少相对路径")
        path = Path(value)
        if (
            path.is_absolute()
            or "\\" in value
            or any(part in {"", ".", ".."} for part in value.split("/"))
        ):
            raise WorkspaceIntegrityError("文件路径包含不安全路径片段")
        if _UNSAFE_TEXT_RE.search(value):
            raise WorkspaceIntegrityError("文件路径包含不安全文本")
        return path.as_posix()

    @staticmethod
    def _safe_text(value: Any, label: str) -> str:
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            raise WorkspaceIntegrityError(f"{label} 无效")
        if value.startswith(("/", "\\")) or _UNSAFE_TEXT_RE.search(value):
            raise WorkspaceIntegrityError(f"{label} 包含不安全文本")
        if any(part in {".", ".."} for part in Path(value).parts):
            raise WorkspaceIntegrityError(f"{label} 包含不安全路径片段")
        return value.strip()

    @classmethod
    def _format_time(cls, value: Any, label: str) -> str:
        if not isinstance(value, str):
            raise WorkspaceIntegrityError(f"{label} 必须是 UTC 时间")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as error:
            raise WorkspaceIntegrityError(f"{label} 无法解析") from error
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise WorkspaceIntegrityError(f"{label} 必须包含时区")
        return format_utc(parsed)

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
    def _safe_json_object(cls, value: Any, label: str) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise WorkspaceIntegrityError(f"{label} 必须是对象")
        clean: dict[str, Any] = {}
        for key, item in value.items():
            cls._safe_key(key, label)
            if _UNSAFE_TEXT_RE.search(key):
                raise WorkspaceIntegrityError(f"{label} 包含不安全文本")
            if isinstance(item, (bool, int, float, str)) or item is None:
                clean[key] = (
                    cls._safe_text(item, label) if isinstance(item, str) else item
                )
            else:
                raise WorkspaceIntegrityError(f"{label} 只能包含标量值")
        return clean

    @classmethod
    def _safe_limits(cls, value: Any) -> list[Any]:
        if not isinstance(value, list):
            raise WorkspaceIntegrityError("triggered_limits 必须是数组")
        clean: list[Any] = []
        for item in value:
            if isinstance(item, str):
                clean.append(cls._safe_text(item, "triggered limit"))
                continue
            if not isinstance(item, dict) or not set(item).issubset(_LIMIT_KEYS):
                raise WorkspaceIntegrityError("triggered_limits 条目无效")
            clean.append(cls._safe_json_object(item, "triggered limit"))
        return clean

    @staticmethod
    def _manifest_hash(manifest: dict[str, object]) -> str:
        encoded = json.dumps(
            manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(65536), b""):
                digest.update(block)
        return digest.hexdigest()

    @staticmethod
    def _atomic_write_json(path: Path, data: dict[str, object]) -> None:
        temporary = path.with_name(f".{path.name}.tmp-{secrets.token_hex(4)}")
        try:
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.write("\n")
            os.replace(temporary, path)
        except OSError as error:
            temporary.unlink(missing_ok=True)
            raise WorkspaceIntegrityError("无法安全写入桌面 manifest") from error
