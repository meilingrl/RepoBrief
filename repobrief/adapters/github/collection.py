"""adapters.github.collection: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

import os
import secrets
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from repobrief.adapters.github.client import (
    api_repository_url,
    repository_request,
)
from repobrief.adapters.github.config import (
    COLLECTOR_VERSION,
    EMPTY_REPOSITORY_TEXT,
    GITHUB_API_VERSION,
    MANIFEST_SCHEMA_VERSION,
)
from repobrief.adapters.github.pagination import (
    fetch_pages,
    manifest_status,
    single_response_dataset,
    unavailable_dataset,
)
from repobrief.adapters.github.ports import GitHubTransport
from repobrief.adapters.storage.raw import (
    atomic_write_json,
    canonical_hash,
    find_complete_cache,
    repository_directory,
    request_key_data,
    unique_snapshot_id,
    write_selection,
)
from repobrief.domain.collection_rules import (
    format_utc,
    parse_repository,
    utc_now,
    validate_repository_metadata,
)
from repobrief.domain.errors import (
    FatalCollectionError,
    InputError,
    LocalDataError,
    RequestFailure,
)


def collect_repository(
    repository_input: str,
    *,
    requested_from: datetime,
    requested_to_exclusive: datetime,
    branch_option: str | None,
    max_pages: int,
    refresh: bool,
    data_dir: Path,
    client: GitHubTransport,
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
