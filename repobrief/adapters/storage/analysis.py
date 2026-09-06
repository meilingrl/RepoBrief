"""adapters.storage.analysis: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from repobrief.domain.analysis_rules import parse_required_time
from repobrief.domain.errors import AnalysisInputError
from repobrief.domain.schemas import (
    EXPECTED_MANIFEST_SCHEMA_VERSION,
    EXPECTED_SELECTION_SCHEMA_VERSION,
    REPOSITORY_RE,
    VALID_COMPLETENESS,
)


def read_json(path: Path) -> Any:
    """Read UTF-8 JSON with a stable local-input error."""

    try:
        with path.open(encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError) as error:
        raise AnalysisInputError(f"无法读取有效 JSON：{path}") from error


def atomic_write_json(path: Path, data: Any) -> None:
    """Atomically write deterministic UTF-8 JSON."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{secrets.token_hex(4)}")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(temporary, path)
    except OSError as error:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise AnalysisInputError(f"无法安全写入：{path}") from error


def sha256_file(path: Path) -> str:
    """Return a file SHA-256 or raise a stable local-input error."""

    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(65536), b""):
                digest.update(block)
    except OSError as error:
        raise AnalysisInputError(f"无法读取文件以校验哈希：{path}") from error
    return digest.hexdigest()


def resolve_safe_path(root: Path, relative_value: Any, label: str) -> Path:
    """Resolve a manifest path and reject absolute or escaping paths."""

    if not isinstance(relative_value, str) or not relative_value:
        raise AnalysisInputError(f"{label}缺少相对路径")
    candidate_value = Path(relative_value)
    if candidate_value.is_absolute():
        raise AnalysisInputError(f"{label}不得使用绝对路径")
    candidate = (root / candidate_value).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError as error:
        raise AnalysisInputError(f"{label}路径逃逸允许目录") from error
    return candidate


def validate_file_hash(path: Path, expected: Any) -> None:
    """Verify one raw page against its manifest SHA-256."""

    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise AnalysisInputError(f"采集清单缺少有效 SHA-256：{path.name}")
    actual = sha256_file(path)
    if actual != expected:
        raise AnalysisInputError(f"原始文件哈希不匹配：{path}")


def dataset_completeness(manifest: dict[str, Any], name: str) -> str:
    """Return and validate one collection completeness value."""

    datasets = manifest.get("datasets")
    if not isinstance(datasets, dict) or not isinstance(datasets.get(name), dict):
        raise AnalysisInputError(f"采集清单缺少数据集：{name}")
    status = datasets[name].get("completeness")
    if status not in VALID_COMPLETENESS:
        raise AnalysisInputError(f"数据集完整性状态无效：{name}")
    return status


def load_dataset_items(
    manifest: dict[str, Any], snapshot_dir: Path, name: str
) -> list[Any]:
    """Verify and concatenate raw JSON files for one list-valued dataset."""

    status = dataset_completeness(manifest, name)
    dataset = manifest["datasets"][name]
    files = dataset.get("files", [])
    if not isinstance(files, list):
        raise AnalysisInputError(f"数据集 files 不是数组：{name}")
    if status == "unavailable" and not files:
        return []

    items: list[Any] = []
    seen_paths: set[Path] = set()
    seen_pages: set[int] = set()
    for entry in files:
        if not isinstance(entry, dict):
            raise AnalysisInputError(f"数据集文件条目无效：{name}")
        page = entry.get("page")
        if not isinstance(page, int) or page <= 0:
            raise AnalysisInputError(f"数据集页码无效：{name}")
        if page in seen_pages:
            raise AnalysisInputError(f"数据集页码重复：{name}")
        seen_pages.add(page)
    sorted_files = sorted(files, key=lambda entry: entry["page"])
    for entry in sorted_files:
        path = resolve_safe_path(snapshot_dir, entry.get("path"), f"{name} 文件")
        relative = path.relative_to(snapshot_dir.resolve())
        if name == "latest_commit":
            valid_location = relative.as_posix() == "latest_commit.json"
        else:
            valid_location = len(relative.parts) >= 2 and relative.parts[0] == name
        if not valid_location:
            raise AnalysisInputError(f"数据文件不在声明的数据集目录：{name}")
        if path in seen_paths:
            raise AnalysisInputError(f"采集清单重复引用文件：{path}")
        seen_paths.add(path)
        validate_file_hash(path, entry.get("sha256"))
        payload = read_json(path)
        if not isinstance(payload, list):
            raise AnalysisInputError(f"原始数据文件不是 JSON 数组：{path}")
        items.extend(payload)

    expected_records = dataset.get("records")
    if status != "unavailable":
        if (
            isinstance(expected_records, bool)
            or not isinstance(expected_records, int)
            or expected_records < 0
        ):
            raise AnalysisInputError(f"数据集缺少有效 records：{name}")
        if len(items) != expected_records:
            raise AnalysisInputError(f"原始记录数与采集清单不一致：{name}")
    return items


def verify_repository_payload(
    manifest: dict[str, Any], snapshot_dir: Path
) -> dict[str, Any] | None:
    """Verify the single raw repository metadata response."""

    status = dataset_completeness(manifest, "repository")
    dataset = manifest["datasets"]["repository"]
    files = dataset.get("files", [])
    if status == "unavailable" and not files:
        return None
    if not isinstance(files, list) or len(files) != 1:
        raise AnalysisInputError("repository 数据集必须引用一个原始文件")
    entry = files[0]
    if not isinstance(entry, dict):
        raise AnalysisInputError("repository 文件条目无效")
    path = resolve_safe_path(snapshot_dir, entry.get("path"), "repository 文件")
    if path.relative_to(snapshot_dir.resolve()).as_posix() != "repository.json":
        raise AnalysisInputError("repository 文件位置与清单约定不一致")
    validate_file_hash(path, entry.get("sha256"))
    payload = read_json(path)
    if not isinstance(payload, dict):
        raise AnalysisInputError("repository 原始数据必须是 JSON 对象")
    records = dataset.get("records")
    if status != "unavailable" and (isinstance(records, bool) or records != 1):
        raise AnalysisInputError("repository records 必须为 1")
    return payload


def load_analysis_input(selection_path: Path) -> dict[str, Any]:
    """Validate a selection, manifest, and all analysis raw inputs."""

    selection_path = selection_path.resolve()
    selection = read_json(selection_path)
    if not isinstance(selection, dict):
        raise AnalysisInputError("selection 必须是 JSON 对象")
    if selection.get("selection_schema_version") != EXPECTED_SELECTION_SCHEMA_VERSION:
        raise AnalysisInputError("selection schema version 不受支持")
    if selection.get("data_source") not in {"api", "cache"}:
        raise AnalysisInputError("selection data_source 无效")
    selected_at = parse_required_time(selection.get("selected_at"), "selected_at")

    raw_root = selection_path.parent
    manifest_path = resolve_safe_path(
        raw_root, selection.get("manifest"), "selection manifest"
    )
    manifest = read_json(manifest_path)
    if not isinstance(manifest, dict):
        raise AnalysisInputError("manifest 必须是 JSON 对象")
    if manifest.get("manifest_schema_version") != EXPECTED_MANIFEST_SCHEMA_VERSION:
        raise AnalysisInputError("manifest schema version 不受支持")
    if manifest.get("status") not in {"complete", "partial"}:
        raise AnalysisInputError("manifest 顶层状态无效")

    repository = manifest.get("repository")
    branch = manifest.get("branch")
    snapshot_id = manifest.get("snapshot_id")
    if not isinstance(repository, str) or not REPOSITORY_RE.fullmatch(repository):
        raise AnalysisInputError("manifest repository 无效")
    if any(part in {".", ".."} for part in repository.split("/")):
        raise AnalysisInputError("manifest repository 包含不安全路径片段")
    if not isinstance(branch, str) or not branch:
        raise AnalysisInputError("manifest branch 无效")
    if not isinstance(snapshot_id, str) or not re.fullmatch(
        r"[A-Za-z0-9-]+", snapshot_id
    ):
        raise AnalysisInputError("manifest snapshot_id 无效")

    requested_from = parse_required_time(
        manifest.get("requested_from"), "requested_from"
    )
    requested_to_exclusive = parse_required_time(
        manifest.get("requested_to_exclusive"), "requested_to_exclusive"
    )
    collected_at = parse_required_time(manifest.get("collected_at"), "collected_at")
    if requested_from >= requested_to_exclusive:
        raise AnalysisInputError("manifest 时间范围无效")

    snapshot_dir = manifest_path.parent
    if snapshot_dir.name != snapshot_id:
        raise AnalysisInputError("manifest snapshot_id 与目录不一致")
    repository_payload = verify_repository_payload(manifest, snapshot_dir)
    raw = {
        name: load_dataset_items(manifest, snapshot_dir, name)
        for name in [
            "latest_commit",
            "commits",
            "open_issues",
            "closed_issues",
            "releases",
        ]
    }

    return {
        "selection": selection,
        "selected_at": selected_at,
        "selection_path": selection_path,
        "selection_sha256": sha256_file(selection_path),
        "manifest": manifest,
        "manifest_path": manifest_path,
        "manifest_sha256": sha256_file(manifest_path),
        "snapshot_dir": snapshot_dir,
        "repository": repository,
        "branch": branch,
        "snapshot_id": snapshot_id,
        "requested_from": requested_from,
        "requested_to_exclusive": requested_to_exclusive,
        "collected_at": collected_at,
        "repository_payload": repository_payload,
        "raw": raw,
    }


def repository_directory(repository: str) -> str:
    """Mirror the collector's readable, collision-resistant directory name."""

    owner, name = repository.split("/", 1)
    suffix = hashlib.sha256(repository.lower().encode()).hexdigest()[:8]
    return f"{owner}__{name}--{suffix}"


def unique_analysis_id(parents: list[Path], started_at: datetime) -> str:
    """Choose one UTC analysis ID free in processed and report roots."""

    base = started_at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if not any((parent / base).exists() for parent in parents):
        return base
    while True:
        candidate = f"{base}-{secrets.token_hex(2)}"
        if not any((parent / candidate).exists() for parent in parents):
            return candidate


def write_dataframe(path: Path, frame: pd.DataFrame) -> None:
    """Atomically write a fixed-schema DataFrame as UTF-8 CSV."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{secrets.token_hex(4)}")
    try:
        frame.to_csv(
            temporary, index=False, encoding="utf-8", date_format="%Y-%m-%dT%H:%M:%SZ"
        )
        os.replace(temporary, path)
    except OSError as error:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise AnalysisInputError(f"无法安全写入 CSV：{path}") from error


def atomic_write_text(path: Path, value: str) -> None:
    """Atomically write a UTF-8 text artifact."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{secrets.token_hex(4)}")
    try:
        temporary.write_text(value, encoding="utf-8")
        os.replace(temporary, path)
    except OSError as error:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise AnalysisInputError(f"无法安全写入文件：{path}") from error
