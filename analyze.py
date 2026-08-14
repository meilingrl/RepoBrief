"""Clean collected RepoBrief data and calculate traceable factual metrics.

This module deliberately has no network dependency.  It reads a collection
selection and manifest, verifies every raw page, builds pandas DataFrames, and
writes processed CSV, metrics, and analysis metadata.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import sys
from collections.abc import Callable
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

ANALYZER_VERSION = "0.1.0"
ANALYSIS_SCHEMA_VERSION = 1
EXPECTED_MANIFEST_SCHEMA_VERSION = 1
EXPECTED_SELECTION_SCHEMA_VERSION = 1
VALID_COMPLETENESS = {"complete", "partial", "unavailable"}
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

COMMIT_COLUMNS = [
    "repository",
    "branch",
    "sha",
    "message_subject",
    "author_name",
    "author_email",
    "author_login",
    "author_date",
    "committer_date",
    "contributor_key",
    "is_merge",
    "is_bot",
    "bot_reason",
    "work_type",
]
ISSUE_COLUMNS = [
    "repository",
    "number",
    "title",
    "state",
    "created_at",
    "closed_at",
    "comments",
    "author_login",
    "html_url",
]
OPEN_ISSUE_COLUMNS = [*ISSUE_COLUMNS, "age_days", "age_bucket"]
RELEASE_COLUMNS = [
    "repository",
    "id",
    "tag_name",
    "name",
    "published_at",
    "release_type",
    "html_url",
]

WORK_TYPE_RULES = [
    ("revert", {"revert"}, {"revert", "rollback"}),
    (
        "dependency",
        {"deps"},
        {"dependabot", "dependency", "dependencies", "bump"},
    ),
    (
        "fix",
        {"fix", "bugfix", "hotfix"},
        {"fix", "fixed", "bug", "hotfix", "regression"},
    ),
    (
        "feature",
        {"feat", "feature"},
        {"add", "implement", "introduce", "feature"},
    ),
    ("docs", {"docs", "doc"}, {"docs", "documentation", "readme"}),
    ("test", {"test", "tests"}, {"test", "tests", "spec", "coverage"}),
    (
        "refactor",
        {"refactor"},
        {"refactor", "cleanup", "restructure"},
    ),
    (
        "performance",
        {"perf", "performance"},
        {"performance", "optimize", "optimization"},
    ),
    ("build_ci", {"build", "ci", "cd"}, {"build", "workflow", "pipeline"}),
    (
        "maintenance",
        {"chore", "style"},
        {"chore", "maintenance", "style", "format", "lint"},
    ),
]
WORK_TYPES = [rule[0] for rule in WORK_TYPE_RULES] + ["other"]
CONVENTIONAL_COMMIT_RE = re.compile(r"^([a-z]+)(?:\([^\r\n)]+\))?!?:")
AGE_BUCKETS = [
    "0–29 days",
    "30–89 days",
    "90–179 days",
    "180–364 days",
    "365+ days",
    "unknown",
]


class AnalysisError(Exception):
    """Base class for expected analysis errors."""


class AnalysisInputError(AnalysisError):
    """A selected local snapshot is missing, corrupt, or unsafe."""


def utc_now() -> datetime:
    """Return an aware UTC datetime."""

    return datetime.now(timezone.utc)


def format_utc(value: datetime | pd.Timestamp) -> str:
    """Format an aware datetime-like value as UTC ISO 8601."""

    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    if value.tzinfo is None:
        raise ValueError("Cannot format a timezone-naive datetime")
    return (
        value.astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def parse_required_time(value: Any, field: str) -> datetime:
    """Parse an aware ISO time required by a manifest."""

    if not isinstance(value, str):
        raise AnalysisInputError(f"采集清单缺少有效字段：{field}")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise AnalysisInputError(f"采集清单时间无法解析：{field}") from error
    if parsed.tzinfo is None:
        raise AnalysisInputError(f"采集清单时间没有时区：{field}")
    return parsed.astimezone(timezone.utc)


def parse_optional_timestamp(value: Any) -> pd.Timestamp | pd.NaT:
    """Parse one GitHub timestamp without treating numbers as nanoseconds."""

    if not isinstance(value, str) or not value.strip():
        return pd.NaT
    try:
        parsed = pd.to_datetime(value.strip(), utc=True, errors="raise")
    except (TypeError, ValueError, OverflowError):
        return pd.NaT
    if not isinstance(parsed, pd.Timestamp):
        return pd.NaT
    return parsed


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


def nested_value(item: Any, keys: tuple[str, ...]) -> Any:
    """Safely read a nested dictionary value."""

    current = item
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def normalized_string(value: Any) -> str | None:
    """Trim a string; return None for other or empty values."""

    if not isinstance(value, str):
        return None
    result = value.strip()
    return result or None


def normalized_identity_string(value: Any) -> str | None:
    """Normalize contributor name/email whitespace and case."""

    result = normalized_string(value)
    if result is None:
        return None
    return " ".join(result.split()).lower()


def valid_integer(value: Any, *, allow_zero: bool = True) -> int | None:
    """Accept API integers but never bool or numeric-looking strings."""

    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0 or (value == 0 and not allow_zero):
        return None
    return value


def message_subject(value: Any) -> str | None:
    """Return the trimmed first line of a Commit message."""

    message = normalized_string(value)
    if message is None:
        return None
    first_line = message.splitlines()[0].strip()
    return first_line or None


def classify_work_type(subject: Any) -> str:
    """Apply the frozen, single-label Commit message classification."""

    if not isinstance(subject, str) or not subject.strip():
        return "other"
    lowered = subject.strip().lower()
    conventional_match = CONVENTIONAL_COMMIT_RE.match(lowered)
    if conventional_match:
        conventional_type = conventional_match.group(1)
        for label, conventional_types, _ in WORK_TYPE_RULES:
            if conventional_type in conventional_types:
                return label

    for label, _, keywords in WORK_TYPE_RULES:
        for keyword in keywords:
            if re.search(rf"(?<!\w){re.escape(keyword)}(?!\w)", lowered):
                return label
    return "other"


def bot_classification(item: Any) -> tuple[bool, str | None]:
    """Return the conservative bot flag and auditable reasons."""

    reasons: list[str] = []
    for role in ("author", "committer"):
        actor = item.get(role) if isinstance(item, dict) else None
        if not isinstance(actor, dict):
            continue
        if actor.get("type") == "Bot":
            reasons.append(f"{role}.type")
        login = actor.get("login")
        if isinstance(login, str) and login.lower().endswith("[bot]"):
            reasons.append(f"{role}.login")
    unique_reasons = list(dict.fromkeys(reasons))
    return bool(unique_reasons), ";".join(unique_reasons) or None


def contributor_key(item: Any) -> str | None:
    """Build the frozen conservative Commit author identity key."""

    login = normalized_identity_string(nested_value(item, ("author", "login")))
    if login:
        return f"login:{login}"
    email = normalized_identity_string(
        nested_value(item, ("commit", "author", "email"))
    )
    if email:
        return f"email:{email}"
    name = normalized_identity_string(nested_value(item, ("commit", "author", "name")))
    if name:
        return f"name:{name}"
    return None


def quality_record(
    collection_status: str,
    collection_note: Any,
    raw_records: int,
) -> dict[str, Any]:
    """Create common analysis quality fields."""

    notes = []
    if isinstance(collection_note, str) and collection_note:
        notes.append(collection_note)
    return {
        "collection_completeness": collection_status,
        "effective_completeness": collection_status,
        "raw_records": raw_records,
        "output_records": 0,
        "excluded_counts": {},
        "field_missing_counts": {},
        "limitation_notes": notes,
    }


def downgrade_for_quality(
    quality: dict[str, Any], *, reason: str, affected_records: int
) -> None:
    """Downgrade a complete dataset when required fields are not trustworthy."""

    if affected_records <= 0:
        return
    if quality["effective_completeness"] == "complete":
        quality["effective_completeness"] = "partial"
    quality["limitation_notes"].append(reason)


def frame_with_columns(rows: list[dict[str, Any]], columns: list[str]) -> pd.DataFrame:
    """Build a DataFrame that always has the declared column order."""

    return pd.DataFrame(rows, columns=columns)


def clean_commits(
    raw_items: list[Any], context: dict[str, Any], dataset: dict[str, Any]
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Clean range Commit records according to the frozen field rules."""

    quality = quality_record(
        dataset["completeness"], dataset.get("limitation_note"), len(raw_items)
    )
    if dataset["completeness"] == "unavailable":
        return frame_with_columns([], COMMIT_COLUMNS), quality

    rows: list[dict[str, Any]] = []
    missing: dict[str, int] = {}
    out_of_range = 0
    missing_core = 0
    requested_from = pd.Timestamp(context["requested_from"])
    requested_to = pd.Timestamp(context["requested_to_exclusive"])

    for item in raw_items:
        sha = normalized_string(item.get("sha")) if isinstance(item, dict) else None
        committer_date = parse_optional_timestamp(
            nested_value(item, ("commit", "committer", "date"))
        )
        if sha is None:
            missing["sha"] = missing.get("sha", 0) + 1
        if pd.isna(committer_date):
            missing["committer_date"] = missing.get("committer_date", 0) + 1
        if sha is None or pd.isna(committer_date):
            missing_core += 1
            continue
        if committer_date < requested_from or committer_date >= requested_to:
            out_of_range += 1
            continue

        author_date = parse_optional_timestamp(
            nested_value(item, ("commit", "author", "date"))
        )
        if pd.isna(author_date):
            missing["author_date"] = missing.get("author_date", 0) + 1

        parents = item.get("parents") if isinstance(item, dict) else None
        is_merge: Any
        if isinstance(parents, list):
            is_merge = len(parents) > 1
        else:
            is_merge = pd.NA
            missing["parents"] = missing.get("parents", 0) + 1

        subject = message_subject(nested_value(item, ("commit", "message")))
        if subject is None:
            missing["message_subject"] = missing.get("message_subject", 0) + 1
        identity = contributor_key(item)
        if identity is None:
            missing["contributor_key"] = missing.get("contributor_key", 0) + 1
        is_bot, bot_reason = bot_classification(item)

        rows.append(
            {
                "repository": context["repository"],
                "branch": context["branch"],
                "sha": sha,
                "message_subject": subject,
                "author_name": normalized_string(
                    nested_value(item, ("commit", "author", "name"))
                ),
                "author_email": normalized_string(
                    nested_value(item, ("commit", "author", "email"))
                ),
                "author_login": normalized_string(
                    nested_value(item, ("author", "login"))
                ),
                "author_date": author_date,
                "committer_date": committer_date,
                "contributor_key": identity,
                "is_merge": is_merge,
                "is_bot": is_bot,
                "bot_reason": bot_reason,
                "work_type": classify_work_type(subject),
            }
        )

    frame = frame_with_columns(rows, COMMIT_COLUMNS)
    if not frame.empty:
        frame["author_date"] = pd.to_datetime(frame["author_date"], utc=True)
        frame["committer_date"] = pd.to_datetime(frame["committer_date"], utc=True)
        frame["is_merge"] = frame["is_merge"].astype("boolean")
        frame["is_bot"] = frame["is_bot"].astype("boolean")

    quality["output_records"] = len(frame)
    quality["excluded_counts"] = {
        "out_of_range": out_of_range,
        "missing_core": missing_core,
    }
    quality["field_missing_counts"] = missing
    downgrade_for_quality(
        quality,
        reason=f"{missing_core} 条 Commit 缺少 sha 或 committer_date，未进入范围统计",
        affected_records=missing_core,
    )
    return frame, quality


def issue_age_bucket(age_days: int | None) -> str:
    """Map an optional non-negative age to the frozen bucket labels."""

    if age_days is None or age_days < 0:
        return "unknown"
    if age_days < 30:
        return "0–29 days"
    if age_days < 90:
        return "30–89 days"
    if age_days < 180:
        return "90–179 days"
    if age_days < 365:
        return "180–364 days"
    return "365+ days"


def clean_issues(
    raw_items: list[Any],
    state: str,
    context: dict[str, Any],
    dataset: dict[str, Any],
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Clean Open or Closed Issue records and exclude Pull Requests."""

    if state not in {"open", "closed"}:
        raise ValueError("state must be open or closed")
    columns = OPEN_ISSUE_COLUMNS if state == "open" else ISSUE_COLUMNS
    quality = quality_record(
        dataset["completeness"], dataset.get("limitation_note"), len(raw_items)
    )
    if dataset["completeness"] == "unavailable":
        return frame_with_columns([], columns), quality

    rows: list[dict[str, Any]] = []
    missing: dict[str, int] = {}
    pull_requests = 0
    state_mismatch = 0
    out_of_range = 0
    missing_core = 0
    requested_from = pd.Timestamp(context["requested_from"])
    requested_to = pd.Timestamp(context["requested_to_exclusive"])
    collected_at = pd.Timestamp(context["collected_at"])

    for item in raw_items:
        if not isinstance(item, dict):
            missing_core += 1
            missing["record"] = missing.get("record", 0) + 1
            continue
        if "pull_request" in item:
            pull_requests += 1
            continue

        number = valid_integer(item.get("number"), allow_zero=False)
        item_state = item.get("state")
        if number is None:
            missing["number"] = missing.get("number", 0) + 1
            missing_core += 1
            continue
        if item_state != state:
            state_mismatch += 1
            continue

        created_at = parse_optional_timestamp(item.get("created_at"))
        closed_at = parse_optional_timestamp(item.get("closed_at"))
        if pd.isna(created_at):
            missing["created_at"] = missing.get("created_at", 0) + 1
            if state == "open":
                missing_core += 1
        if state == "closed" and pd.isna(closed_at):
            missing["closed_at"] = missing.get("closed_at", 0) + 1
            missing_core += 1
            continue
        if state == "closed" and (
            closed_at < requested_from or closed_at >= requested_to
        ):
            out_of_range += 1
            continue

        comments = valid_integer(item.get("comments"))
        if comments is None:
            missing["comments"] = missing.get("comments", 0) + 1

        row: dict[str, Any] = {
            "repository": context["repository"],
            "number": number,
            "title": normalized_string(item.get("title")),
            "state": state,
            "created_at": created_at,
            "closed_at": closed_at,
            "comments": comments if comments is not None else pd.NA,
            "author_login": normalized_string(nested_value(item, ("user", "login"))),
            "html_url": normalized_string(item.get("html_url")),
        }
        if state == "open":
            age_days: int | None = None
            if not pd.isna(created_at) and created_at <= collected_at:
                age_days = int((collected_at - created_at).total_seconds() // 86400)
            elif not pd.isna(created_at):
                missing["future_created_at"] = missing.get("future_created_at", 0) + 1
                missing_core += 1
            row["age_days"] = age_days if age_days is not None else pd.NA
            row["age_bucket"] = issue_age_bucket(age_days)
        rows.append(row)

    frame = frame_with_columns(rows, columns)
    if not frame.empty:
        frame["number"] = frame["number"].astype("Int64")
        frame["comments"] = frame["comments"].astype("Int64")
        frame["created_at"] = pd.to_datetime(frame["created_at"], utc=True)
        frame["closed_at"] = pd.to_datetime(frame["closed_at"], utc=True)
        if state == "open":
            frame["age_days"] = frame["age_days"].astype("Int64")

    quality["output_records"] = len(frame)
    quality["excluded_counts"] = {
        "pull_requests": pull_requests,
        "state_mismatch": state_mismatch,
        "out_of_range": out_of_range,
        "missing_core": missing_core,
    }
    quality["field_missing_counts"] = missing
    downgrade_for_quality(
        quality,
        reason=(
            f"{missing_core} 条 {state} Issue 存在核心字段缺失或异常，"
            "相关范围或年龄不可完整确认"
        ),
        affected_records=missing_core,
    )
    downgrade_for_quality(
        quality,
        reason=f"{state_mismatch} 条记录的 state 与请求集合不一致，已排除",
        affected_records=state_mismatch,
    )
    return frame, quality


def clean_releases(
    raw_items: list[Any], context: dict[str, Any], dataset: dict[str, Any]
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Clean published GitHub Releases, excluding Draft records."""

    quality = quality_record(
        dataset["completeness"], dataset.get("limitation_note"), len(raw_items)
    )
    if dataset["completeness"] == "unavailable":
        return frame_with_columns([], RELEASE_COLUMNS), quality

    rows: list[dict[str, Any]] = []
    missing: dict[str, int] = {}
    drafts = 0
    out_of_range = 0
    missing_core = 0
    requested_from = pd.Timestamp(context["requested_from"])
    requested_to = pd.Timestamp(context["requested_to_exclusive"])

    for item in raw_items:
        if not isinstance(item, dict):
            missing_core += 1
            missing["record"] = missing.get("record", 0) + 1
            continue
        release_id = valid_integer(item.get("id"), allow_zero=False)
        published_at = parse_optional_timestamp(item.get("published_at"))
        draft = item.get("draft")
        prerelease = item.get("prerelease")
        invalid = False
        for field, value in (
            ("id", release_id),
            ("published_at", None if pd.isna(published_at) else published_at),
            ("draft", draft if isinstance(draft, bool) else None),
            ("prerelease", prerelease if isinstance(prerelease, bool) else None),
        ):
            if value is None:
                missing[field] = missing.get(field, 0) + 1
                invalid = True
        if invalid:
            missing_core += 1
            continue
        if draft is True:
            drafts += 1
            continue
        if published_at < requested_from or published_at >= requested_to:
            out_of_range += 1
            continue

        rows.append(
            {
                "repository": context["repository"],
                "id": release_id,
                "tag_name": normalized_string(item.get("tag_name")),
                "name": normalized_string(item.get("name")),
                "published_at": published_at,
                "release_type": "prerelease" if prerelease else "stable",
                "html_url": normalized_string(item.get("html_url")),
            }
        )

    frame = frame_with_columns(rows, RELEASE_COLUMNS)
    if not frame.empty:
        frame["id"] = frame["id"].astype("Int64")
        frame["published_at"] = pd.to_datetime(frame["published_at"], utc=True)

    quality["output_records"] = len(frame)
    quality["excluded_counts"] = {
        "drafts": drafts,
        "out_of_range": out_of_range,
        "missing_core": missing_core,
    }
    quality["field_missing_counts"] = missing
    downgrade_for_quality(
        quality,
        reason=f"{missing_core} 条 Release 缺少范围或类型核心字段，已排除",
        affected_records=missing_core,
    )
    return frame, quality


def clean_latest_commit(
    raw_items: list[Any], dataset: dict[str, Any]
) -> tuple[pd.Timestamp | None, dict[str, Any]]:
    """Extract the independent selected-branch latest Commit timestamp."""

    quality = quality_record(
        dataset["completeness"], dataset.get("limitation_note"), len(raw_items)
    )
    if dataset["completeness"] == "unavailable":
        return None, quality
    if not raw_items:
        quality["output_records"] = 0
        return None, quality

    value = parse_optional_timestamp(
        nested_value(raw_items[0], ("commit", "committer", "date"))
    )
    if pd.isna(value):
        quality["field_missing_counts"] = {"committer_date": 1}
        downgrade_for_quality(
            quality,
            reason="分支最新 Commit 缺少可解析的 committer_date",
            affected_records=1,
        )
        return None, quality
    quality["output_records"] = 1
    return value, quality


def metric(
    value: Any,
    status: str,
    *,
    unit: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """Build one JSON-serializable metric value."""

    result = {"value": value, "status": status}
    if unit is not None:
        result["unit"] = unit
    if note:
        result["note"] = note
    return result


def status_note(quality: dict[str, Any]) -> str | None:
    """Join effective quality limitations for a metric note."""

    notes = quality.get("limitation_notes", [])
    return "; ".join(notes) if notes else None


def metric_status(quality: dict[str, Any]) -> str:
    """Return the dataset status used by its metrics."""

    return str(quality["effective_completeness"])


def adjusted_metric_status(base_status: str, affected_records: int) -> str:
    """Downgrade only a metric when a non-dataset field is missing."""

    if affected_records > 0 and base_status == "complete":
        return "partial"
    return base_status


def month_keys(start: datetime, end_exclusive: datetime) -> list[str]:
    """Return all UTC calendar month keys touched by a half-open date range."""

    cursor = date(start.year, start.month, 1)
    last_included = (end_exclusive - pd.Timedelta(microseconds=1)).date()
    last_month = date(last_included.year, last_included.month, 1)
    result: list[str] = []
    while cursor <= last_month:
        result.append(cursor.strftime("%Y-%m"))
        if cursor.month == 12:
            cursor = date(cursor.year + 1, 1, 1)
        else:
            cursor = date(cursor.year, cursor.month + 1, 1)
    return result


def share_metric(count: int, total: int, base_status: str, note: str | None) -> dict:
    """Build an honest share, distinguishing complete zero from partial zero."""

    if total == 0:
        status = "not_applicable" if base_status == "complete" else base_status
        return metric(None, status, unit="ratio", note=note)
    return metric(round(count / total, 6), base_status, unit="ratio", note=note)


def build_commit_metrics(
    frame: pd.DataFrame,
    quality: dict[str, Any],
    context: dict[str, Any],
) -> dict[str, Any]:
    """Calculate all Commit metrics from the processed DataFrame."""

    status = metric_status(quality)
    note = status_note(quality)
    if status == "unavailable":
        unavailable = metric(None, "unavailable", note=note)
        return {
            "status": status,
            "total": unavailable,
            "monthly": metric([], "unavailable", note=note),
            "active_months": unavailable,
            "busiest_months": metric([], "unavailable", note=note),
            "latest_in_range": unavailable,
            "merge_count": unavailable,
            "merge_share": unavailable,
            "bot_count": unavailable,
            "bot_share": unavailable,
            "contributors": metric([], "unavailable", note=note),
            "work_types": metric([], "unavailable", note=note),
        }

    total = len(frame)
    observed_counts: dict[str, int] = {}
    if total:
        observed_counts = (
            frame.assign(month=frame["committer_date"].dt.strftime("%Y-%m"))
            .groupby("month")
            .size()
            .astype(int)
            .to_dict()
        )
    monthly = []
    for month in month_keys(
        context["requested_from"], context["requested_to_exclusive"]
    ):
        count: int | None
        if month in observed_counts:
            count = observed_counts[month]
        elif status == "complete":
            count = 0
        else:
            count = None
        monthly.append({"month": month, "count": count})

    active_months = sum(1 for count in observed_counts.values() if count > 0)
    maximum = max(observed_counts.values(), default=0)
    busiest = (
        sorted(month for month, count in observed_counts.items() if count == maximum)
        if maximum > 0
        else []
    )
    latest = format_utc(frame["committer_date"].max()) if total else None
    latest_status = status
    if total == 0 and status == "complete":
        latest_status = "not_applicable"

    merge_unknown = int(frame["is_merge"].isna().sum()) if total else 0
    merge_status = adjusted_metric_status(status, merge_unknown)
    merge_count = int(frame["is_merge"].fillna(False).sum()) if total else 0
    merge_note = note
    if merge_unknown:
        detail = f"{merge_unknown} 条提交缺少 parents，未计入 Merge 数量"
        merge_note = f"{note}; {detail}" if note else detail

    bot_count = int(frame["is_bot"].fillna(False).sum()) if total else 0
    contributor_series = (
        frame["contributor_key"].astype("string").fillna("身份不可用")
        if total
        else pd.Series([], dtype="string")
    )
    contributor_counts = contributor_series.value_counts().to_dict()
    contributors = [
        {
            "contributor_key": key,
            "count": int(count),
            "share": round(int(count) / total, 6) if total else None,
        }
        for key, count in sorted(
            contributor_counts.items(), key=lambda item: (-item[1], item[0])
        )
    ]
    work_counts = frame["work_type"].value_counts().to_dict() if total else {}
    work_types = [
        {
            "work_type": work_type,
            "count": int(work_counts.get(work_type, 0)),
            "share": (
                round(int(work_counts.get(work_type, 0)) / total, 6) if total else None
            ),
        }
        for work_type in WORK_TYPES
    ]

    return {
        "status": status,
        "total": metric(total, status, unit="records", note=note),
        "monthly": metric(monthly, status, note=note),
        "active_months": metric(active_months, status, unit="months", note=note),
        "busiest_months": metric(busiest, status, note=note),
        "latest_in_range": metric(latest, latest_status, unit="datetime", note=note),
        "merge_count": metric(
            merge_count, merge_status, unit="records", note=merge_note
        ),
        "merge_share": share_metric(merge_count, total, merge_status, merge_note),
        "bot_count": metric(bot_count, status, unit="records", note=note),
        "bot_share": share_metric(bot_count, total, status, note),
        "contributors": metric(contributors, status, note=note),
        "work_types": metric(work_types, status, note=note),
    }


def build_latest_commit_metric(
    latest: pd.Timestamp | None, quality: dict[str, Any]
) -> dict[str, Any]:
    """Build the independent selected-branch latest Commit metric."""

    status = metric_status(quality)
    note = status_note(quality)
    if latest is not None:
        return metric(format_utc(latest), status, unit="datetime", note=note)
    if status == "complete":
        return metric(None, "not_applicable", unit="datetime", note=note)
    return metric(None, status, unit="datetime", note=note)


def build_issue_metrics(
    open_frame: pd.DataFrame,
    closed_frame: pd.DataFrame,
    open_quality: dict[str, Any],
    closed_quality: dict[str, Any],
) -> dict[str, Any]:
    """Calculate Open/Closed Issue counts and Open Issue age/comment facts."""

    open_status = metric_status(open_quality)
    closed_status = metric_status(closed_quality)
    open_note = status_note(open_quality)
    closed_note = status_note(closed_quality)

    if open_status == "unavailable":
        open_total = metric(None, "unavailable", note=open_note)
        age_distribution = metric([], "unavailable", note=open_note)
        age_median = metric(None, "unavailable", unit="days", note=open_note)
        no_comments = metric(None, "unavailable", note=open_note)
        unknown_comments = metric(None, "unavailable", note=open_note)
    else:
        open_count = len(open_frame)
        open_total = metric(open_count, open_status, unit="records", note=open_note)
        bucket_counts = open_frame["age_bucket"].value_counts().to_dict()
        age_distribution_value = [
            {"bucket": bucket, "count": int(bucket_counts.get(bucket, 0))}
            for bucket in AGE_BUCKETS
            if bucket != "unknown" or int(bucket_counts.get(bucket, 0)) > 0
        ]
        age_distribution = metric(age_distribution_value, open_status, note=open_note)
        available_age = open_frame["age_days"].dropna()
        if len(available_age):
            median_value = float(available_age.median())
            age_median = metric(median_value, open_status, unit="days", note=open_note)
        elif open_count == 0 and open_status == "complete":
            age_median = metric(None, "not_applicable", unit="days")
        else:
            age_median = metric(
                None,
                "unavailable" if open_count else open_status,
                unit="days",
                note=open_note or "没有可用的 Issue 年龄",
            )

        unknown_comment_count = int(open_frame["comments"].isna().sum())
        no_comment_count = int((open_frame["comments"] == 0).fillna(False).sum())
        no_comment_status = adjusted_metric_status(open_status, unknown_comment_count)
        comment_note = open_note
        if unknown_comment_count:
            detail = f"{unknown_comment_count} 条 Open Issue 的 comments 不可用"
            comment_note = f"{open_note}; {detail}" if open_note else detail
        no_comments = metric(
            no_comment_count,
            no_comment_status,
            unit="records",
            note=comment_note,
        )
        unknown_comments = metric(
            unknown_comment_count, open_status, unit="records", note=open_note
        )

    closed_total = (
        metric(None, "unavailable", note=closed_note)
        if closed_status == "unavailable"
        else metric(len(closed_frame), closed_status, unit="records", note=closed_note)
    )
    return {
        "open_status": open_status,
        "closed_status": closed_status,
        "open_total": open_total,
        "closed_total": closed_total,
        "open_age_distribution": age_distribution,
        "open_age_median": age_median,
        "open_no_comments": no_comments,
        "open_unknown_comments": unknown_comments,
    }


def build_release_metrics(
    frame: pd.DataFrame, quality: dict[str, Any]
) -> dict[str, Any]:
    """Calculate GitHub Release counts, latest time, and adjacent intervals."""

    status = metric_status(quality)
    note = status_note(quality)
    if status == "unavailable":
        unavailable = metric(None, "unavailable", note=note)
        return {
            "status": status,
            "total": unavailable,
            "stable_count": unavailable,
            "prerelease_count": unavailable,
            "latest": unavailable,
            "intervals": metric([], "unavailable", note=note),
            "interval_median": unavailable,
        }

    total = len(frame)
    stable_count = int((frame["release_type"] == "stable").sum()) if total else 0
    prerelease_count = (
        int((frame["release_type"] == "prerelease").sum()) if total else 0
    )
    latest = format_utc(frame["published_at"].max()) if total else None
    latest_status = status if total or status != "complete" else "not_applicable"

    intervals: list[float] = []
    if total >= 2:
        ordered = frame["published_at"].sort_values()
        intervals = [
            round(delta.total_seconds() / 86400, 6) for delta in ordered.diff().dropna()
        ]
    if intervals:
        median = float(pd.Series(intervals).median())
        interval_status = status
    elif status == "complete":
        median = None
        interval_status = "not_applicable"
    else:
        median = None
        interval_status = status

    return {
        "status": status,
        "total": metric(total, status, unit="records", note=note),
        "stable_count": metric(stable_count, status, unit="records", note=note),
        "prerelease_count": metric(prerelease_count, status, unit="records", note=note),
        "latest": metric(latest, latest_status, unit="datetime", note=note),
        "intervals": metric(intervals, interval_status, unit="days", note=note),
        "interval_median": metric(median, interval_status, unit="days", note=note),
    }


def build_metrics(
    frames: dict[str, pd.DataFrame],
    qualities: dict[str, dict[str, Any]],
    latest_commit: pd.Timestamp | None,
    context: dict[str, Any],
) -> dict[str, Any]:
    """Build the single metrics object used by future charts and reports."""

    return {
        "metrics_schema_version": ANALYSIS_SCHEMA_VERSION,
        "repository": context["repository"],
        "branch": context["branch"],
        "requested_from": format_utc(context["requested_from"]),
        "requested_to_exclusive": format_utc(context["requested_to_exclusive"]),
        "collected_at": format_utc(context["collected_at"]),
        "data_source": context["selection"]["data_source"],
        "commits": build_commit_metrics(
            frames["commits"], qualities["commits"], context
        ),
        "latest_commit": build_latest_commit_metric(
            latest_commit, qualities["latest_commit"]
        ),
        "issues": build_issue_metrics(
            frames["open_issues"],
            frames["closed_issues"],
            qualities["open_issues"],
            qualities["closed_issues"],
        ),
        "releases": build_release_metrics(frames["releases"], qualities["releases"]),
    }


def repository_directory(repository: str) -> str:
    """Mirror the collector's readable, collision-resistant directory name."""

    owner, name = repository.split("/", 1)
    suffix = hashlib.sha256(repository.lower().encode()).hexdigest()[:8]
    return f"{owner}__{name}--{suffix}"


def unique_analysis_id(parent: Path, started_at: datetime) -> str:
    """Choose a UTC analysis ID that does not collide with existing output."""

    base = started_at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if not (parent / base).exists():
        return base
    while True:
        candidate = f"{base}-{secrets.token_hex(2)}"
        if not (parent / candidate).exists():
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


def overall_status(qualities: dict[str, dict[str, Any]]) -> str:
    """Reduce all effective dataset statuses into one analysis status."""

    statuses = {quality["effective_completeness"] for quality in qualities.values()}
    if statuses == {"complete"}:
        return "complete"
    return "partial"


def analyze_selection(
    selection_path: Path,
    *,
    processed_dir: Path,
    now_func: Callable[[], datetime] = utc_now,
) -> Path:
    """Run verified cleaning and metrics, returning the final processed directory."""

    context = load_analysis_input(selection_path)
    manifest = context["manifest"]
    raw = context["raw"]

    commits, commit_quality = clean_commits(
        raw["commits"], context, manifest["datasets"]["commits"]
    )
    open_issues, open_quality = clean_issues(
        raw["open_issues"],
        "open",
        context,
        manifest["datasets"]["open_issues"],
    )
    closed_issues, closed_quality = clean_issues(
        raw["closed_issues"],
        "closed",
        context,
        manifest["datasets"]["closed_issues"],
    )
    releases, release_quality = clean_releases(
        raw["releases"], context, manifest["datasets"]["releases"]
    )
    latest_commit, latest_quality = clean_latest_commit(
        raw["latest_commit"], manifest["datasets"]["latest_commit"]
    )
    repository_quality = quality_record(
        manifest["datasets"]["repository"]["completeness"],
        manifest["datasets"]["repository"].get("limitation_note"),
        int(manifest["datasets"]["repository"].get("records", 0)),
    )
    repository_quality["output_records"] = repository_quality["raw_records"]

    frames = {
        "commits": commits,
        "open_issues": open_issues,
        "closed_issues": closed_issues,
        "releases": releases,
    }
    qualities = {
        "repository": repository_quality,
        "latest_commit": latest_quality,
        "commits": commit_quality,
        "open_issues": open_quality,
        "closed_issues": closed_quality,
        "releases": release_quality,
    }
    metrics = build_metrics(frames, qualities, latest_commit, context)

    started_at = now_func()
    parent = (
        processed_dir
        / repository_directory(context["repository"])
        / context["snapshot_id"]
    )
    analysis_id = unique_analysis_id(parent, started_at)
    staging = parent / f".tmp-{analysis_id}-{secrets.token_hex(3)}"
    try:
        staging.mkdir(parents=True, exist_ok=False)
    except OSError as error:
        raise AnalysisInputError(f"无法创建分析目录：{staging}") from error

    csv_files: dict[str, Any] = {}
    for name, frame in frames.items():
        path = staging / f"{name}.csv"
        write_dataframe(path, frame)
        csv_files[name] = {
            "path": path.name,
            "rows": len(frame),
            "columns": list(frame.columns),
            "sha256": sha256_file(path),
        }

    metrics_path = staging / "metrics.json"
    atomic_write_json(metrics_path, metrics)
    metadata = {
        "analysis_schema_version": ANALYSIS_SCHEMA_VERSION,
        "analyzer_version": ANALYZER_VERSION,
        "analysis_id": analysis_id,
        "created_at": format_utc(started_at),
        "status": overall_status(qualities),
        "repository": context["repository"],
        "branch": context["branch"],
        "snapshot_id": context["snapshot_id"],
        "requested_from": format_utc(context["requested_from"]),
        "requested_to_exclusive": format_utc(context["requested_to_exclusive"]),
        "collected_at": format_utc(context["collected_at"]),
        "data_source": context["selection"]["data_source"],
        "input": {
            "manifest": context["selection"]["manifest"],
            "manifest_sha256": context["manifest_sha256"],
            "selection_sha256": context["selection_sha256"],
        },
        "datasets": qualities,
        "csv_files": csv_files,
        "metrics": {
            "path": metrics_path.name,
            "sha256": sha256_file(metrics_path),
        },
    }
    atomic_write_json(staging / "analysis-metadata.json", metadata)

    final_dir = parent / analysis_id
    try:
        os.replace(staging, final_dir)
    except OSError as error:
        raise AnalysisInputError(f"无法完成分析目录：{final_dir}") from error
    return final_dir


def build_parser() -> argparse.ArgumentParser:
    """Build the current cleaning-and-metrics CLI parser."""

    parser = argparse.ArgumentParser(
        description="验证 RepoBrief 原始快照，生成处理后 CSV 和事实指标。"
    )
    parser.add_argument(
        "--selection",
        type=Path,
        default=Path("data/raw/latest.json"),
        help="采集选择文件（默认 data/raw/latest.json）",
    )
    parser.add_argument(
        "--processed-dir",
        type=Path,
        default=Path("data/processed"),
        help="处理后数据根目录（默认 data/processed）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""

    args = build_parser().parse_args(argv)
    try:
        final_dir = analyze_selection(args.selection, processed_dir=args.processed_dir)
    except AnalysisInputError as error:
        print(f"分析输入错误：{error}", file=sys.stderr)
        return 4
    print(final_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
