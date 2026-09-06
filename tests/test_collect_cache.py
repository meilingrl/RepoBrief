"""Offline integration tests for snapshots, manifests, and cache selection."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from repobrief.adapters.github.collection import collect_repository
from repobrief.adapters.storage.raw import read_json
from repobrief.domain.errors import FatalCollectionError, RequestFailure
from tests.http_fakes import QueueClient, api_result

START = datetime(2025, 8, 14, tzinfo=timezone.utc)
END_EXCLUSIVE = datetime(2026, 8, 15, tzinfo=timezone.utc)
REPOSITORY = "octocat/Hello-World"


class StepClock:
    """Return deterministic increasing UTC times."""

    def __init__(self) -> None:
        self.current = datetime(2026, 8, 14, 12, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        value = self.current
        self.current += timedelta(seconds=1)
        return value


def repository_payload(*, private: bool = False) -> dict[str, object]:
    return {
        "id": 1,
        "full_name": REPOSITORY,
        "private": private,
        "default_branch": "main",
    }


def commit(sha: str, timestamp: str) -> dict[str, object]:
    return {
        "sha": sha,
        "commit": {
            "author": {"date": timestamp},
            "committer": {"date": timestamp},
            "message": "fix: example",
        },
        "parents": [],
    }


def full_collection_client() -> QueueClient:
    """Return one response for every call in a complete collection."""

    return QueueClient(
        [
            api_result(repository_payload()),
            api_result([commit("latest", "2026-08-01T00:00:00Z")]),
            api_result([commit("in-range", "2026-07-01T00:00:00Z")]),
            api_result(
                [
                    {
                        "number": 1,
                        "state": "open",
                        "created_at": "2026-01-01T00:00:00Z",
                    }
                ]
            ),
            api_result(
                [
                    {
                        "number": 2,
                        "state": "closed",
                        "closed_at": "2026-02-01T00:00:00Z",
                    }
                ]
            ),
            api_result(
                [
                    {
                        "id": 3,
                        "published_at": "2026-03-01T00:00:00Z",
                        "draft": False,
                        "prerelease": False,
                    }
                ]
            ),
        ]
    )


def run_collection(
    tmp_path: Path,
    client: QueueClient,
    *,
    refresh: bool = False,
    branch: str | None = None,
) -> Path:
    return collect_repository(
        REPOSITORY,
        requested_from=START,
        requested_to_exclusive=END_EXCLUSIVE,
        branch_option=branch,
        max_pages=100,
        refresh=refresh,
        data_dir=tmp_path / "data",
        client=client,
        now_func=StepClock(),
    )


def manifest_from_selection(selection_path: Path) -> tuple[dict, Path]:
    selection = read_json(selection_path)
    manifest_path = selection_path.parent / selection["manifest"]
    return read_json(manifest_path), manifest_path


def test_complete_collection_writes_traceable_snapshot(tmp_path) -> None:
    client = full_collection_client()

    selection_path = run_collection(tmp_path, client)
    selection = read_json(selection_path)
    manifest, manifest_path = manifest_from_selection(selection_path)

    assert selection["data_source"] == "api"
    assert selection_path == tmp_path / "data/raw/latest.json"
    assert manifest["status"] == "complete"
    assert manifest["repository"] == REPOSITORY
    assert manifest["branch"] == "main"
    assert set(manifest["datasets"]) == {
        "repository",
        "latest_commit",
        "commits",
        "open_issues",
        "closed_issues",
        "releases",
    }
    assert all(
        dataset["completeness"] == "complete"
        for dataset in manifest["datasets"].values()
    )
    assert not manifest_path.parent.name.startswith(".in-progress")
    assert (
        json.loads((manifest_path.parent / "commits/page-0001.json").read_text())[0][
            "sha"
        ]
        == "in-range"
    )
    assert len(client.calls) == 6


def test_second_matching_run_selects_complete_cache(tmp_path) -> None:
    first_selection = run_collection(tmp_path, full_collection_client())
    first_manifest = read_json(first_selection)["manifest"]
    cache_client = QueueClient([api_result(repository_payload())])

    second_selection = run_collection(tmp_path, cache_client)
    selection = read_json(second_selection)

    assert selection["data_source"] == "cache"
    assert selection["manifest"] == first_manifest
    assert len(cache_client.calls) == 1


def test_refresh_bypasses_complete_cache(tmp_path) -> None:
    run_collection(tmp_path, full_collection_client())
    refresh_client = full_collection_client()

    selection_path = run_collection(tmp_path, refresh_client, refresh=True)
    selection = read_json(selection_path)

    assert selection["data_source"] == "api"
    assert len(refresh_client.calls) == 6


def test_dataset_failure_keeps_partial_manifest_and_selection(tmp_path) -> None:
    client = full_collection_client()
    client.outcomes[-1] = RequestFailure("network_error", "offline")

    selection_path = run_collection(tmp_path, client)
    manifest, _ = manifest_from_selection(selection_path)

    assert manifest["status"] == "partial"
    assert manifest["datasets"]["releases"]["completeness"] == "unavailable"
    assert manifest["datasets"]["commits"]["completeness"] == "complete"


def test_partial_snapshot_is_not_reused_as_default_cache(tmp_path) -> None:
    partial_client = full_collection_client()
    partial_client.outcomes[-1] = RequestFailure("network_error", "offline")
    run_collection(tmp_path, partial_client)
    complete_client = full_collection_client()

    selection_path = run_collection(tmp_path, complete_client)
    selection = read_json(selection_path)

    assert selection["data_source"] == "api"
    assert len(complete_client.calls) == 6


def test_private_repository_is_rejected_before_writing_raw_data(tmp_path) -> None:
    client = QueueClient([api_result(repository_payload(private=True))])

    with pytest.raises(FatalCollectionError):
        run_collection(tmp_path, client)

    assert not (tmp_path / "data/raw").exists()


def test_invalid_explicit_branch_is_fatal_before_snapshot(tmp_path) -> None:
    client = QueueClient(
        [
            api_result(repository_payload()),
            RequestFailure("http_error", "Not Found", status_code=404),
        ]
    )

    with pytest.raises(FatalCollectionError, match="分支不存在"):
        run_collection(tmp_path, client, branch="missing")

    raw_dir = tmp_path / "data/raw"
    assert not raw_dir.exists() or not list(raw_dir.rglob("manifest.json"))


def test_empty_repository_is_a_complete_zero_snapshot(tmp_path) -> None:
    empty_error = RequestFailure(
        "http_error", "Git Repository is empty.", status_code=409
    )
    client = QueueClient(
        [
            api_result(repository_payload()),
            empty_error,
            empty_error,
            api_result([]),
            api_result([]),
            api_result([]),
        ]
    )

    selection_path = run_collection(tmp_path, client)
    manifest, manifest_path = manifest_from_selection(selection_path)

    assert manifest["status"] == "complete"
    assert manifest["datasets"]["latest_commit"]["records"] == 0
    assert manifest["datasets"]["commits"]["records"] == 0
    assert json.loads((manifest_path.parent / "latest_commit.json").read_text()) == []
