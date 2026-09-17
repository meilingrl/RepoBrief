"""adapters.github.pagination: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from repobrief.adapters.github.client import (
    extract_next_url,
    header_value,
)
from repobrief.adapters.github.config import (
    EMPTY_REPOSITORY_TEXT,
    REQUIRED_CACHE_DATASETS,
)
from repobrief.adapters.github.ports import GitHubTransport
from repobrief.adapters.storage.raw import atomic_write_json, response_file_entry
from repobrief.domain.collection_rules import format_utc, parse_github_time, utc_now
from repobrief.domain.errors import RequestFailure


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
    client: GitHubTransport,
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
