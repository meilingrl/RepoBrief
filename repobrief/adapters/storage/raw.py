"""adapters.storage.raw: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from repobrief.adapters.github.config import (
    COLLECTOR_VERSION,
    GITHUB_API_VERSION,
    MANIFEST_SCHEMA_VERSION,
    REQUIRED_CACHE_DATASETS,
    SELECTION_SCHEMA_VERSION,
)
from repobrief.domain.collection_rules import format_utc
from repobrief.domain.errors import LocalDataError


def atomic_write_json(path: Path, data: Any) -> None:
    """Write JSON through a same-directory temporary file and atomic replace."""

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
        raise LocalDataError(f"无法安全写入 {path}") from error


def read_json(path: Path) -> Any:
    """Read one UTF-8 JSON file with a stable local-data error."""

    try:
        with path.open(encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError) as error:
        raise LocalDataError(f"无法读取有效 JSON：{path}") from error


def sha256_file(path: Path) -> str:
    """Return the SHA-256 digest of a file."""

    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(65536), b""):
                digest.update(block)
    except OSError as error:
        raise LocalDataError(f"无法计算文件哈希：{path}") from error
    return digest.hexdigest()


def manifest_file_hashes(manifest: dict[str, Any]) -> dict[str, list[str]]:
    """Extract original raw file hashes without changing the raw manifest."""

    datasets = manifest.get("datasets")
    if not isinstance(datasets, dict):
        return {}
    result: dict[str, list[str]] = {}
    for name, dataset in datasets.items():
        if not isinstance(name, str) or not isinstance(dataset, dict):
            continue
        files = dataset.get("files")
        if not isinstance(files, list):
            continue
        hashes = [
            entry["sha256"]
            for entry in files
            if isinstance(entry, dict)
            and isinstance(entry.get("sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
        ]
        result[name] = hashes
    return result


def canonical_hash(data: dict[str, Any], length: int = 12) -> str:
    """Hash a dictionary using deterministic JSON serialization."""

    encoded = json.dumps(
        data, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:length]


def repository_directory(repository: str) -> str:
    """Build a readable, collision-resistant directory name."""

    owner, name = repository.split("/", 1)
    suffix = hashlib.sha256(repository.lower().encode("utf-8")).hexdigest()[:8]
    return f"{owner}__{name}--{suffix}"


def safe_relative_path(path: Path, root: Path) -> str:
    """Return a POSIX relative path, rejecting paths outside root."""

    try:
        relative = path.resolve().relative_to(root.resolve())
    except ValueError as error:
        raise LocalDataError(f"路径逃逸采集快照：{path}") from error
    return relative.as_posix()


def response_file_entry(
    path: Path,
    *,
    snapshot_dir: Path,
    page: int,
    response: dict[str, Any],
    fetched_at: datetime,
) -> dict[str, Any]:
    """Build the manifest entry for one saved API response."""

    return {
        "path": safe_relative_path(path, snapshot_dir),
        "page": page,
        "fetched_at": format_utc(fetched_at),
        "status_code": response["status_code"],
        "sha256": sha256_file(path),
        "response_headers": response["headers"],
        "url": response["url"],
    }


def request_key_data(
    *,
    repository: str,
    branch_selector: str,
    branch: str,
    requested_from: datetime,
    requested_to_exclusive: datetime,
    max_pages: int,
) -> dict[str, Any]:
    """Return the exact normalized values that define cache compatibility."""

    return {
        "repository": repository.lower(),
        "branch_selector": branch_selector,
        "branch": branch,
        "requested_from": format_utc(requested_from),
        "requested_to_exclusive": format_utc(requested_to_exclusive),
        "max_pages": max_pages,
        "collector_version": COLLECTOR_VERSION,
        "manifest_schema_version": MANIFEST_SCHEMA_VERSION,
        "github_api_version": GITHUB_API_VERSION,
    }


def find_complete_cache(
    raw_dir: Path, request_key: str, expected_key_data: dict[str, Any]
) -> Path | None:
    """Return the newest compatible complete manifest, if one exists."""

    candidates: list[tuple[str, Path]] = []
    for path in raw_dir.glob(f"*/{request_key}/*/manifest.json"):
        manifest = read_json(path)
        if not isinstance(manifest, dict):
            raise LocalDataError(f"采集清单不是 JSON 对象：{path}")
        if manifest.get("request_key") != request_key:
            continue
        if manifest.get("request_key_data") != expected_key_data:
            continue
        datasets = manifest.get("datasets")
        if manifest.get("status") != "complete" or not isinstance(datasets, dict):
            continue
        if not REQUIRED_CACHE_DATASETS.issubset(datasets):
            continue
        if any(
            datasets[name].get("completeness") != "complete"
            for name in REQUIRED_CACHE_DATASETS
        ):
            continue
        candidates.append((str(manifest.get("collected_at", "")), path))

    if not candidates:
        return None
    return max(candidates, key=lambda item: item[0])[1]


def unique_snapshot_id(parent: Path, completed_at: datetime) -> str:
    """Choose a UTC snapshot identifier that does not already exist."""

    base = completed_at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if not (parent / base).exists():
        return base
    while True:
        candidate = f"{base}-{secrets.token_hex(2)}"
        if not (parent / candidate).exists():
            return candidate


def write_selection(
    raw_dir: Path,
    manifest_path: Path,
    *,
    data_source: str,
    selected_at: datetime,
    independent: bool = False,
) -> Path:
    """Write a selection, optionally reserving a unique per-run filename."""

    selection_path = raw_dir / "latest.json"
    if independent:
        try:
            raw_dir.mkdir(parents=True, exist_ok=True)
            descriptor, filename = tempfile.mkstemp(
                prefix="selection-", suffix=".json", dir=raw_dir
            )
            os.close(descriptor)
            selection_path = Path(filename)
        except OSError as error:
            raise LocalDataError("无法创建独立快照选择文件") from error
    selection = {
        "selection_schema_version": SELECTION_SCHEMA_VERSION,
        "selected_at": format_utc(selected_at),
        "data_source": data_source,
        "manifest": safe_relative_path(manifest_path, raw_dir),
    }
    atomic_write_json(selection_path, selection)
    return selection_path
