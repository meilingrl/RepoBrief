"""Collect public GitHub repository data for RepoBrief.

This file intentionally contains only collection concerns.  It does not import
pandas, calculate report metrics, or generate charts.
"""

from __future__ import annotations

import argparse
import calendar
import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import requests

API_BASE_URL = "https://api.github.com"
GITHUB_API_VERSION = "2026-03-10"
COLLECTOR_VERSION = "0.1.0"
MANIFEST_SCHEMA_VERSION = 1
SELECTION_SCHEMA_VERSION = 1
DEFAULT_MAX_PAGES = 100
REQUEST_TIMEOUT = (10, 30)
MAX_RETRIES = 3
RETRY_DELAYS = (1, 2, 4)
MAX_RATE_LIMIT_WAIT = 60

REPOSITORY_PART_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
NEXT_LINK_RE = re.compile(r'<([^>]+)>\s*;\s*rel="([^"]+)"')
EMPTY_REPOSITORY_TEXT = "git repository is empty"
REQUIRED_CACHE_DATASETS = {
    "repository",
    "latest_commit",
    "commits",
    "open_issues",
    "closed_issues",
    "releases",
}
SAVED_RESPONSE_HEADERS = {
    "link",
    "retry-after",
    "x-ratelimit-limit",
    "x-ratelimit-remaining",
    "x-ratelimit-reset",
    "x-ratelimit-used",
    "x-ratelimit-resource",
    "x-github-request-id",
    "deprecation",
    "sunset",
}


class RepoBriefError(Exception):
    """Base class for expected, safely printable errors."""


class InputError(RepoBriefError):
    """The user supplied an invalid repository, date, or option."""


class FatalCollectionError(RepoBriefError):
    """A fatal repository or branch precondition failed."""


class LocalDataError(RepoBriefError):
    """A local cache or file could not be used safely."""


class RequestFailure(RepoBriefError):
    """One logical HTTP request failed after applying the retry policy."""

    def __init__(
        self,
        category: str,
        message: str,
        *,
        status_code: int | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.message = message
        self.status_code = status_code
        self.headers = headers or {}

    def as_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "message": self.message,
            "status_code": self.status_code,
            "response_headers": self.headers,
        }


def utc_now() -> datetime:
    """Return the current aware UTC time."""

    return datetime.now(timezone.utc)


def format_utc(value: datetime) -> str:
    """Format an aware datetime as a second-precision UTC ISO string."""

    if value.tzinfo is None:
        raise ValueError("Cannot format a timezone-naive datetime")
    return (
        value.astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def parse_github_time(value: Any) -> datetime | None:
    """Parse a GitHub ISO timestamp; return None for missing or invalid values."""

    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def parse_repository(value: str) -> str:
    """Validate a repository input and return its owner/repo form."""

    candidate = value.strip()
    if not candidate:
        raise InputError("仓库输入不能为空")

    if "://" in candidate:
        parsed = urlparse(candidate)
        try:
            port = parsed.port
        except ValueError as error:
            raise InputError("GitHub URL 端口无效") from error

        if parsed.scheme != "https" or parsed.hostname != "github.com":
            raise InputError("只接受 https://github.com/owner/repo 仓库 URL")
        if parsed.username or parsed.password or port not in (None, 443):
            raise InputError("GitHub URL 不得包含认证信息或非标准端口")
        if parsed.query or parsed.fragment or parsed.params:
            raise InputError("GitHub 仓库 URL 不得包含查询参数或片段")

        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) != 2:
            raise InputError("GitHub URL 必须指向仓库主页，不能指向子页面")
        owner, repository = parts
        repository = repository.removesuffix(".git")
    else:
        parts = candidate.split("/")
        if len(parts) != 2:
            raise InputError("仓库必须使用 owner/repo 或标准 GitHub URL")
        owner, repository = parts

    for label, part in (("owner", owner), ("repo", repository)):
        if part in {"", ".", ".."} or not REPOSITORY_PART_RE.fullmatch(part):
            raise InputError(f"仓库 {label} 包含不支持的字符")

    return f"{owner}/{repository}"


def parse_date(value: str, label: str) -> date:
    """Parse one YYYY-MM-DD value with a user-facing error."""

    try:
        parsed = date.fromisoformat(value)
    except ValueError as error:
        raise InputError(f"{label}必须使用 YYYY-MM-DD 格式") from error
    if parsed.year < 1970 or parsed.year > 2099:
        raise InputError(f"{label}年份必须在 1970 至 2099 之间")
    return parsed


def subtract_calendar_months(value: date, months: int) -> date:
    """Move a date backward by calendar months, clamping to month end."""

    month_index = value.year * 12 + (value.month - 1) - months
    year, zero_based_month = divmod(month_index, 12)
    month = zero_based_month + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def resolve_date_range(
    from_value: str | None,
    to_value: str | None,
    *,
    today: date | None = None,
) -> tuple[datetime, datetime]:
    """Resolve CLI dates to the required half-open UTC interval."""

    current_date = today or utc_now().date()
    end_date = parse_date(to_value, "结束日期") if to_value else current_date
    start_date = (
        parse_date(from_value, "开始日期")
        if from_value
        else subtract_calendar_months(end_date, 12)
    )

    if start_date > end_date:
        raise InputError("开始日期不能晚于结束日期")
    if end_date == date(2099, 12, 31):
        raise InputError("结束日期必须早于 2099-12-31，以便构造结束边界")

    start = datetime.combine(start_date, datetime.min.time(), timezone.utc)
    end_exclusive = datetime.combine(
        end_date + timedelta(days=1), datetime.min.time(), timezone.utc
    )
    return start, end_exclusive


def positive_integer(value: str) -> int:
    """argparse type for positive integers."""

    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("必须是正整数") from error
    if number <= 0:
        raise argparse.ArgumentTypeError("必须是正整数")
    return number


def safe_headers(headers: Any) -> dict[str, str]:
    """Copy only response headers that are safe and useful for auditing."""

    result: dict[str, str] = {}
    for key, value in headers.items():
        if key.lower() in SAVED_RESPONSE_HEADERS:
            result[key.lower()] = str(value)
    return result


def header_value(headers: dict[str, str], name: str) -> str | None:
    """Read a case-normalized saved response header."""

    return headers.get(name.lower())


def safe_error_message(response: Any) -> str:
    """Extract a short GitHub error message without including request headers."""

    try:
        payload = response.json()
    except (ValueError, TypeError):
        return f"GitHub API returned HTTP {response.status_code}"
    if isinstance(payload, dict) and isinstance(payload.get("message"), str):
        return payload["message"][:300]
    return f"GitHub API returned HTTP {response.status_code}"


def is_rate_limited(status_code: int, headers: dict[str, str], message: str) -> bool:
    """Return whether a response is clearly a GitHub rate-limit response."""

    if status_code == 429:
        return True
    if status_code != 403:
        return False
    lowered = message.lower()
    return (
        header_value(headers, "retry-after") is not None
        or header_value(headers, "x-ratelimit-remaining") == "0"
        or "rate limit" in lowered
        or "secondary rate" in lowered
    )


def rate_limit_delay(headers: dict[str, str], *, now: datetime, fallback: int) -> float:
    """Choose Retry-After/reset delay, falling back to exponential backoff."""

    retry_after = header_value(headers, "retry-after")
    if retry_after is not None:
        try:
            return max(0.0, float(retry_after))
        except ValueError:
            pass

    remaining = header_value(headers, "x-ratelimit-remaining")
    reset = header_value(headers, "x-ratelimit-reset")
    if remaining == "0" and reset is not None:
        try:
            reset_time = float(reset)
        except ValueError:
            pass
        else:
            return max(0.0, reset_time - now.timestamp())

    return float(fallback)


def validate_next_url(url: str) -> str:
    """Reject pagination links that leave the GitHub API origin."""

    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError as error:
        raise RequestFailure("invalid_next_link", "分页链接端口无效") from error
    if (
        parsed.scheme != "https"
        or parsed.hostname != "api.github.com"
        or parsed.username
        or parsed.password
        or port not in (None, 443)
    ):
        raise RequestFailure("invalid_next_link", "分页链接离开 GitHub API 域名")
    return url


def extract_next_url(link_header: str | None) -> str | None:
    """Extract and validate the rel=next URL from a GitHub Link header."""

    if not link_header:
        return None
    for url, relation in NEXT_LINK_RE.findall(link_header):
        if relation == "next":
            return validate_next_url(url)
    return None


class GitHubClient:
    """Small synchronous GitHub REST client with explicit retry behavior."""

    def __init__(
        self,
        token: str | None = None,
        *,
        session: Any | None = None,
        sleep_func: Callable[[float], None] = time.sleep,
        now_func: Callable[[], datetime] = utc_now,
    ) -> None:
        self.session = session or requests.Session()
        self.sleep_func = sleep_func
        self.now_func = now_func
        self.headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "User-Agent": f"RepoBrief/{COLLECTOR_VERSION}",
        }
        if token:
            self.headers["Authorization"] = f"Bearer {token}"

    def request_json(
        self, url: str, *, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """GET JSON from GitHub, retrying only approved transient failures."""

        validate_next_url(url)
        for attempt in range(MAX_RETRIES + 1):
            try:
                response = self.session.get(
                    url,
                    params=params,
                    headers=self.headers,
                    timeout=REQUEST_TIMEOUT,
                )
            except requests.RequestException as error:
                if attempt == MAX_RETRIES:
                    raise RequestFailure(
                        "network_error",
                        f"网络请求在 {MAX_RETRIES} 次重试后失败",
                    ) from error
                self.sleep_func(float(RETRY_DELAYS[attempt]))
                continue

            saved_headers = safe_headers(response.headers)
            status_code = int(response.status_code)
            if 200 <= status_code < 300:
                try:
                    payload = response.json()
                except (ValueError, TypeError) as error:
                    raise RequestFailure(
                        "invalid_json",
                        "GitHub API 返回了无法解析的 JSON",
                        status_code=status_code,
                        headers=saved_headers,
                    ) from error
                return {
                    "data": payload,
                    "status_code": status_code,
                    "headers": saved_headers,
                    "url": str(getattr(response, "url", url)),
                }

            message = safe_error_message(response)
            rate_limited = is_rate_limited(status_code, saved_headers, message)
            retryable = rate_limited or status_code == 429 or status_code >= 500
            if not retryable or attempt == MAX_RETRIES:
                category = "rate_limited" if rate_limited else "http_error"
                raise RequestFailure(
                    category,
                    message,
                    status_code=status_code,
                    headers=saved_headers,
                )

            delay = (
                rate_limit_delay(
                    saved_headers,
                    now=self.now_func(),
                    fallback=RETRY_DELAYS[attempt],
                )
                if rate_limited
                else float(RETRY_DELAYS[attempt])
            )
            if delay > MAX_RATE_LIMIT_WAIT:
                raise RequestFailure(
                    "rate_limit_wait_too_long",
                    f"GitHub API 限流需要等待 {delay:.0f} 秒，超过 60 秒上限",
                    status_code=status_code,
                    headers=saved_headers,
                )
            self.sleep_func(delay)

        raise AssertionError("request retry loop ended unexpectedly")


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


def api_repository_url(repository: str, suffix: str = "") -> str:
    """Build a GitHub API repository URL with encoded path components."""

    owner, name = repository.split("/", 1)
    base = f"{API_BASE_URL}/repos/{quote(owner, safe='')}/{quote(name, safe='')}"
    return f"{base}{suffix}"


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


def nested_value(item: Any, keys: tuple[str, ...]) -> Any:
    """Safely read a nested dictionary value."""

    current = item
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def update_bounds(
    earliest: datetime | None,
    latest: datetime | None,
    items: list[Any],
    timestamp_path: tuple[str, ...],
) -> tuple[datetime | None, datetime | None]:
    """Update observed timestamp bounds from one page of raw records."""

    for item in items:
        parsed = parse_github_time(nested_value(item, timestamp_path))
        if parsed is None:
            continue
        earliest = parsed if earliest is None or parsed < earliest else earliest
        latest = parsed if latest is None or parsed > latest else latest
    return earliest, latest


def dataset_base(
    *,
    repository: str,
    branch: str | None,
    requested_from: datetime,
    requested_to_exclusive: datetime,
) -> dict[str, Any]:
    """Create fields shared by every dataset manifest entry."""

    return {
        "repository": repository,
        "branch": branch,
        "requested_from": format_utc(requested_from),
        "requested_to_exclusive": format_utc(requested_to_exclusive),
        "actual_from": None,
        "actual_to": None,
        "pages_fetched": 0,
        "completeness": "unavailable",
        "limitation_note": "",
        "files": [],
        "errors": [],
        "excluded_counts": {},
    }


def fetch_pages(
    client: GitHubClient,
    *,
    url: str,
    params: dict[str, Any],
    dataset_name: str,
    snapshot_dir: Path,
    context: dict[str, Any],
    max_pages: int,
    timestamp_path: tuple[str, ...],
    now_func: Callable[[], datetime] = utc_now,
) -> dict[str, Any]:
    """Fetch, immediately save, and describe one paginated dataset."""

    dataset = dataset_base(**context)
    dataset["endpoint"] = url
    dataset["initial_params"] = params
    dataset["stop_reason"] = "request_failed"

    dataset_dir = snapshot_dir / dataset_name
    next_url: str | None = url
    next_params: dict[str, Any] | None = params
    earliest: datetime | None = None
    latest: datetime | None = None
    record_count = 0

    for page_number in range(1, max_pages + 1):
        if next_url is None:
            break
        try:
            response = client.request_json(next_url, params=next_params)
        except RequestFailure as error:
            if (
                dataset_name == "commits"
                and error.status_code == 409
                and EMPTY_REPOSITORY_TEXT in error.message.lower()
            ):
                dataset["completeness"] = "complete"
                dataset["stop_reason"] = "empty_repository"
                dataset["records"] = 0
                dataset["errors"].append(error.as_dict())
                return dataset
            dataset["errors"].append(error.as_dict())
            dataset["completeness"] = (
                "unavailable" if dataset["pages_fetched"] == 0 else "partial"
            )
            dataset["limitation_note"] = error.message
            dataset["stop_reason"] = "request_failed"
            if dataset["pages_fetched"]:
                dataset["records"] = record_count
                dataset["actual_from"] = format_utc(earliest) if earliest else None
                dataset["actual_to"] = format_utc(latest) if latest else None
            return dataset

        payload = response["data"]
        if not isinstance(payload, list):
            error = RequestFailure(
                "invalid_response",
                f"{dataset_name} 端点没有返回 JSON 数组",
                status_code=response["status_code"],
                headers=response["headers"],
            )
            dataset["errors"].append(error.as_dict())
            dataset["completeness"] = (
                "unavailable" if dataset["pages_fetched"] == 0 else "partial"
            )
            dataset["limitation_note"] = error.message
            dataset["stop_reason"] = "invalid_response"
            if dataset["pages_fetched"]:
                dataset["records"] = record_count
                dataset["actual_from"] = format_utc(earliest) if earliest else None
                dataset["actual_to"] = format_utc(latest) if latest else None
            return dataset

        page_path = dataset_dir / f"page-{page_number:04d}.json"
        atomic_write_json(page_path, payload)
        fetched_at = now_func()
        dataset["files"].append(
            response_file_entry(
                page_path,
                snapshot_dir=snapshot_dir,
                page=page_number,
                response=response,
                fetched_at=fetched_at,
            )
        )
        dataset["pages_fetched"] = page_number
        record_count += len(payload)
        earliest, latest = update_bounds(earliest, latest, payload, timestamp_path)

        try:
            next_url = extract_next_url(header_value(response["headers"], "link"))
        except RequestFailure as error:
            dataset["errors"].append(error.as_dict())
            dataset["completeness"] = "partial"
            dataset["limitation_note"] = error.message
            dataset["stop_reason"] = "invalid_response"
            dataset["records"] = record_count
            break
        next_params = None

        if next_url is None:
            dataset["completeness"] = "complete"
            dataset["stop_reason"] = "no_next_link"
            dataset["records"] = record_count
            break
        if page_number == max_pages:
            dataset["completeness"] = "partial"
            dataset["limitation_note"] = (
                f"达到分页上限 {max_pages}，GitHub API 仍有下一页"
            )
            dataset["stop_reason"] = "max_pages_reached"
            dataset["records"] = record_count

    dataset["actual_from"] = format_utc(earliest) if earliest else None
    dataset["actual_to"] = format_utc(latest) if latest else None
    return dataset


def single_response_dataset(
    *,
    response: dict[str, Any],
    payload: Any,
    path: Path,
    snapshot_dir: Path,
    context: dict[str, Any],
    timestamp_path: tuple[str, ...] | None,
    now_func: Callable[[], datetime],
) -> dict[str, Any]:
    """Save and describe a successful non-paginated response."""

    atomic_write_json(path, payload)
    dataset = dataset_base(**context)
    records = len(payload) if isinstance(payload, list) else 1
    dataset.update(
        {
            "records": records,
            "pages_fetched": 1,
            "completeness": "complete",
            "stop_reason": "single_response",
            "files": [
                response_file_entry(
                    path,
                    snapshot_dir=snapshot_dir,
                    page=1,
                    response=response,
                    fetched_at=now_func(),
                )
            ],
        }
    )
    if timestamp_path is not None:
        items = payload if isinstance(payload, list) else [payload]
        earliest, latest = update_bounds(None, None, items, timestamp_path)
        dataset["actual_from"] = format_utc(earliest) if earliest else None
        dataset["actual_to"] = format_utc(latest) if latest else None
    return dataset


def unavailable_dataset(
    *,
    context: dict[str, Any],
    endpoint: str,
    error: RequestFailure,
) -> dict[str, Any]:
    """Build an unavailable dataset entry for a non-paginated request."""

    dataset = dataset_base(**context)
    dataset.update(
        {
            "endpoint": endpoint,
            "stop_reason": "request_failed",
            "limitation_note": error.message,
            "errors": [error.as_dict()],
        }
    )
    return dataset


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


def manifest_status(datasets: dict[str, dict[str, Any]]) -> str:
    """Reduce dataset completeness into the top-level snapshot status."""

    return (
        "complete"
        if all(
            datasets.get(name, {}).get("completeness") == "complete"
            for name in REQUIRED_CACHE_DATASETS
        )
        else "partial"
    )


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


def validate_repository_metadata(
    payload: Any, requested_repository: str
) -> tuple[str, str]:
    """Enforce the public-repository scope and required metadata fields."""

    if not isinstance(payload, dict):
        raise FatalCollectionError("GitHub 仓库元数据不是 JSON 对象")
    if payload.get("private") is not False:
        raise FatalCollectionError("MVP 只允许公开仓库，已拒绝私有或未知可见性仓库")
    full_name = payload.get("full_name")
    default_branch = payload.get("default_branch")
    if not isinstance(full_name, str) or not isinstance(default_branch, str):
        raise FatalCollectionError("仓库元数据缺少 full_name 或 default_branch")
    try:
        canonical_repository = parse_repository(full_name)
    except InputError as error:
        raise FatalCollectionError("GitHub 返回了无法使用的规范仓库名") from error
    if not default_branch.strip():
        raise FatalCollectionError(
            f"仓库 {requested_repository} 没有可用的默认分支名称"
        )
    return canonical_repository, default_branch


def repository_request(
    client: GitHubClient, requested_repository: str
) -> dict[str, Any]:
    """Fetch repository metadata or raise a fatal, user-facing error."""

    url = api_repository_url(requested_repository)
    try:
        return client.request_json(url)
    except RequestFailure as error:
        if error.status_code == 404:
            raise FatalCollectionError(
                "公开仓库不存在或当前无法访问；GitHub 对未授权私有仓库也可能返回 404"
            ) from error
        raise FatalCollectionError(f"无法获取仓库元数据：{error.message}") from error


def collect_repository(
    repository_input: str,
    *,
    requested_from: datetime,
    requested_to_exclusive: datetime,
    branch_option: str | None,
    max_pages: int,
    refresh: bool,
    data_dir: Path,
    client: GitHubClient,
    now_func: Callable[[], datetime] = utc_now,
    independent_selection: bool = False,
) -> Path:
    """Collect one public repository and return its selected snapshot file."""

    requested_repository = parse_repository(repository_input)
    raw_dir = data_dir / "raw"

    repository_response = repository_request(client, requested_repository)
    canonical_repository, default_branch = validate_repository_metadata(
        repository_response["data"], requested_repository
    )
    branch_selector = branch_option if branch_option is not None else "@default"
    branch = branch_option or default_branch
    if not branch.strip():
        raise InputError("分支名称不能为空")

    key_data = request_key_data(
        repository=canonical_repository,
        branch_selector=branch_selector,
        branch=branch,
        requested_from=requested_from,
        requested_to_exclusive=requested_to_exclusive,
        max_pages=max_pages,
    )
    request_key = canonical_hash(key_data)
    if not refresh:
        cached_manifest = find_complete_cache(raw_dir, request_key, key_data)
        if cached_manifest is not None:
            return write_selection(
                raw_dir,
                cached_manifest,
                data_source="cache",
                selected_at=now_func(),
                independent=independent_selection,
            )

    commits_url = api_repository_url(canonical_repository, "/commits")
    latest_error: RequestFailure | None = None
    latest_response: dict[str, Any] | None = None
    latest_payload: list[Any] | None = None
    try:
        latest_response = client.request_json(
            commits_url, params={"sha": branch, "per_page": 1}
        )
        if not isinstance(latest_response["data"], list):
            raise RequestFailure(
                "invalid_response",
                "latest_commit 端点没有返回 JSON 数组",
                status_code=latest_response["status_code"],
                headers=latest_response["headers"],
            )
        latest_payload = latest_response["data"][:1]
    except RequestFailure as error:
        if error.status_code == 404 and branch_option is not None:
            raise FatalCollectionError(f"显式分支不存在：{branch}") from error
        if error.status_code == 404:
            raise FatalCollectionError(f"默认分支无法访问：{branch}") from error
        if error.status_code == 409 and EMPTY_REPOSITORY_TEXT in error.message.lower():
            latest_payload = []
        else:
            latest_error = error

    request_parent = raw_dir / repository_directory(canonical_repository) / request_key
    staging_dir = request_parent / f".in-progress-{secrets.token_hex(6)}"
    try:
        staging_dir.mkdir(parents=True, exist_ok=False)
    except OSError as error:
        raise LocalDataError(f"无法创建采集快照目录：{staging_dir}") from error

    started_at = now_func()
    context = {
        "repository": canonical_repository,
        "branch": None,
        "requested_from": requested_from,
        "requested_to_exclusive": requested_to_exclusive,
    }
    manifest: dict[str, Any] = {
        "manifest_schema_version": MANIFEST_SCHEMA_VERSION,
        "collector_version": COLLECTOR_VERSION,
        "github_api_version": GITHUB_API_VERSION,
        "request_key": request_key,
        "request_key_data": key_data,
        "requested_repository": requested_repository,
        "repository": canonical_repository,
        "branch_selector": branch_selector,
        "branch": branch,
        "requested_from": format_utc(requested_from),
        "requested_to_exclusive": format_utc(requested_to_exclusive),
        "max_pages": max_pages,
        "started_at": format_utc(started_at),
        "collected_at": None,
        "status": "in_progress",
        "datasets": {},
    }
    manifest_path = staging_dir / "manifest.json"
    atomic_write_json(manifest_path, manifest)

    repository_path = staging_dir / "repository.json"
    repository_dataset = single_response_dataset(
        response=repository_response,
        payload=repository_response["data"],
        path=repository_path,
        snapshot_dir=staging_dir,
        context=context,
        timestamp_path=None,
        now_func=now_func,
    )
    repository_dataset["endpoint"] = api_repository_url(requested_repository)
    manifest["datasets"]["repository"] = repository_dataset
    atomic_write_json(manifest_path, manifest)

    commit_context = {**context, "branch": branch}
    latest_path = staging_dir / "latest_commit.json"
    if latest_payload is not None:
        if latest_response is None:
            synthetic_response = {
                "status_code": 409,
                "headers": {},
                "url": commits_url,
            }
            latest_response = synthetic_response
        latest_dataset = single_response_dataset(
            response=latest_response,
            payload=latest_payload,
            path=latest_path,
            snapshot_dir=staging_dir,
            context=commit_context,
            timestamp_path=("commit", "committer", "date"),
            now_func=now_func,
        )
        latest_dataset["endpoint"] = commits_url
    else:
        assert latest_error is not None
        latest_dataset = unavailable_dataset(
            context=commit_context,
            endpoint=commits_url,
            error=latest_error,
        )
    manifest["datasets"]["latest_commit"] = latest_dataset
    atomic_write_json(manifest_path, manifest)

    earliest_github_time = datetime(1970, 1, 1, tzinfo=timezone.utc)
    since_hint = max(requested_from - timedelta(seconds=1), earliest_github_time)
    commits_params = {
        "sha": branch,
        "since": format_utc(since_hint),
        "until": format_utc(requested_to_exclusive),
        "per_page": 100,
    }
    commits_dataset = fetch_pages(
        client,
        url=commits_url,
        params=commits_params,
        dataset_name="commits",
        snapshot_dir=staging_dir,
        context=commit_context,
        max_pages=max_pages,
        timestamp_path=("commit", "committer", "date"),
        now_func=now_func,
    )
    manifest["datasets"]["commits"] = commits_dataset
    atomic_write_json(manifest_path, manifest)

    issues_url = api_repository_url(canonical_repository, "/issues")
    open_dataset = fetch_pages(
        client,
        url=issues_url,
        params={
            "state": "open",
            "sort": "created",
            "direction": "desc",
            "per_page": 100,
        },
        dataset_name="open_issues",
        snapshot_dir=staging_dir,
        context=context,
        max_pages=max_pages,
        timestamp_path=("created_at",),
        now_func=now_func,
    )
    manifest["datasets"]["open_issues"] = open_dataset
    atomic_write_json(manifest_path, manifest)

    closed_dataset = fetch_pages(
        client,
        url=issues_url,
        params={
            "state": "closed",
            "sort": "updated",
            "direction": "desc",
            "since": format_utc(since_hint),
            "per_page": 100,
        },
        dataset_name="closed_issues",
        snapshot_dir=staging_dir,
        context=context,
        max_pages=max_pages,
        timestamp_path=("closed_at",),
        now_func=now_func,
    )
    manifest["datasets"]["closed_issues"] = closed_dataset
    atomic_write_json(manifest_path, manifest)

    releases_url = api_repository_url(canonical_repository, "/releases")
    releases_dataset = fetch_pages(
        client,
        url=releases_url,
        params={"per_page": 100},
        dataset_name="releases",
        snapshot_dir=staging_dir,
        context=context,
        max_pages=max_pages,
        timestamp_path=("published_at",),
        now_func=now_func,
    )
    manifest["datasets"]["releases"] = releases_dataset

    completed_at = now_func()
    manifest["collected_at"] = format_utc(completed_at)
    manifest["status"] = manifest_status(manifest["datasets"])
    snapshot_id = unique_snapshot_id(request_parent, completed_at)
    manifest["snapshot_id"] = snapshot_id
    atomic_write_json(manifest_path, manifest)

    final_dir = request_parent / snapshot_id
    try:
        os.replace(staging_dir, final_dir)
    except OSError as error:
        raise LocalDataError(f"无法完成采集快照：{final_dir}") from error

    final_manifest = final_dir / "manifest.json"
    return write_selection(
        raw_dir,
        final_manifest,
        data_source="api",
        selected_at=completed_at,
        independent=independent_selection,
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the collection command-line parser."""

    parser = argparse.ArgumentParser(
        description="采集公开 GitHub 仓库的 Commit、Issue 和 Release 原始数据。"
    )
    parser.add_argument("repository", help="owner/repo 或标准 GitHub 仓库 URL")
    parser.add_argument("--from", dest="from_date", help="开始日期 YYYY-MM-DD")
    parser.add_argument("--to", dest="to_date", help="结束日期 YYYY-MM-DD（含当日）")
    parser.add_argument("--branch", help="要分析的分支；默认使用仓库默认分支")
    parser.add_argument(
        "--max-pages",
        type=positive_integer,
        default=DEFAULT_MAX_PAGES,
        help=f"每类数据最多页数（默认 {DEFAULT_MAX_PAGES}）",
    )
    parser.add_argument(
        "--refresh", action="store_true", help="忽略完整缓存并重新请求 GitHub"
    )
    parser.add_argument(
        "--data-dir", type=Path, default=Path("data"), help="数据根目录（默认 data）"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""

    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        requested_from, requested_to_exclusive = resolve_date_range(
            args.from_date, args.to_date
        )
        repository = parse_repository(args.repository)
    except InputError as error:
        parser.error(str(error))

    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print(
            "提示：未设置 GITHUB_TOKEN，将使用 GitHub 未认证请求限额。",
            file=sys.stderr,
        )
    client = GitHubClient(token)

    try:
        selection_path = collect_repository(
            repository,
            requested_from=requested_from,
            requested_to_exclusive=requested_to_exclusive,
            branch_option=args.branch,
            max_pages=args.max_pages,
            refresh=args.refresh,
            data_dir=args.data_dir,
            client=client,
        )
    except InputError as error:
        parser.error(str(error))
    except FatalCollectionError as error:
        print(f"采集前置检查失败：{error}", file=sys.stderr)
        return 3
    except LocalDataError as error:
        print(f"本地数据错误：{error}", file=sys.stderr)
        return 4

    print(selection_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
