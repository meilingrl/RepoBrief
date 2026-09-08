"""Offline tests for HTTP retries, pagination, and raw page persistence."""

from datetime import datetime, timezone

import pytest
import requests

from repobrief.adapters.github.client import GitHubClient, extract_next_url
from repobrief.adapters.github.pagination import fetch_pages
from repobrief.domain.errors import RequestFailure
from tests.http_fakes import FakeResponse, QueueClient, QueueSession, api_result

API_URL = "https://api.github.com/repos/octocat/Hello-World/issues"
FIXED_NOW = datetime(2026, 8, 14, 12, 0, tzinfo=timezone.utc)


def test_client_sends_version_and_token_but_does_not_return_token() -> None:
    token = "test-token-that-must-not-be-persisted"
    session = QueueSession([FakeResponse(200, {"ok": True}, url=API_URL)])
    client = GitHubClient(token, session=session)

    result = client.request_json(API_URL)

    assert session.calls[0]["headers"]["Authorization"] == f"Bearer {token}"
    assert session.calls[0]["headers"]["X-GitHub-Api-Version"] == "2026-03-10"
    assert token not in repr(result)
    assert session.calls[0]["timeout"] == (10, 30)


def test_network_error_retries_with_fixed_backoff() -> None:
    delays: list[float] = []
    session = QueueSession(
        [
            requests.Timeout("first"),
            requests.ConnectionError("second"),
            FakeResponse(200, []),
        ]
    )
    client = GitHubClient(session=session, sleep_func=delays.append)

    assert client.request_json(API_URL)["data"] == []
    assert delays == [1.0, 2.0]


def test_server_error_stops_after_three_retries() -> None:
    delays: list[float] = []
    responses = [FakeResponse(503, {"message": "temporary"}) for _ in range(4)]
    client = GitHubClient(session=QueueSession(responses), sleep_func=delays.append)

    with pytest.raises(RequestFailure) as caught:
        client.request_json(API_URL)

    assert caught.value.status_code == 503
    assert delays == [1.0, 2.0, 4.0]


def test_rate_limit_prefers_retry_after() -> None:
    delays: list[float] = []
    session = QueueSession(
        [
            FakeResponse(
                429,
                {"message": "rate limited"},
                headers={"Retry-After": "5"},
            ),
            FakeResponse(200, []),
        ]
    )
    client = GitHubClient(session=session, sleep_func=delays.append)

    client.request_json(API_URL)
    assert delays == [5.0]


def test_rate_limit_over_sixty_seconds_does_not_sleep() -> None:
    delays: list[float] = []
    session = QueueSession(
        [
            FakeResponse(
                403,
                {"message": "API rate limit exceeded"},
                headers={
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": str(int(FIXED_NOW.timestamp()) + 61),
                },
            )
        ]
    )
    client = GitHubClient(
        session=session,
        sleep_func=delays.append,
        now_func=lambda: FIXED_NOW,
    )

    with pytest.raises(RequestFailure) as caught:
        client.request_json(API_URL)

    assert caught.value.category == "rate_limit_wait_too_long"
    assert delays == []


def test_rate_limited_response_keeps_classification_without_persisting_ip_detail() -> (
    None
):
    delays: list[float] = []
    session = QueueSession(
        [
            FakeResponse(403, {"message": "API rate limit exceeded for 192.0.2.1"})
            for _ in range(4)
        ]
    )
    client = GitHubClient(session=session, sleep_func=delays.append)

    with pytest.raises(RequestFailure) as caught:
        client.request_json(API_URL)

    assert caught.value.category == "rate_limited"
    assert caught.value.message == "GitHub API returned HTTP 403"
    assert "192.0.2.1" not in caught.value.message
    assert delays == [1.0, 2.0, 4.0]


def test_plain_forbidden_response_is_not_retried() -> None:
    session = QueueSession([FakeResponse(403, {"message": "Forbidden"})])
    client = GitHubClient(session=session)

    with pytest.raises(RequestFailure) as caught:
        client.request_json(API_URL)

    assert caught.value.category == "http_error"
    assert len(session.calls) == 1


def test_invalid_json_is_explicit() -> None:
    session = QueueSession([FakeResponse(200, ValueError("bad json"))])
    client = GitHubClient(session=session)

    with pytest.raises(RequestFailure) as caught:
        client.request_json(API_URL)

    assert caught.value.category == "invalid_json"


def test_extract_next_url_only_accepts_github_api_origin() -> None:
    link = (
        '<https://api.github.com/repos/o/r/issues?page=2>; rel="next", '
        '<https://api.github.com/repos/o/r/issues?page=5>; rel="last"'
    )
    assert extract_next_url(link) == ("https://api.github.com/repos/o/r/issues?page=2")
    assert extract_next_url(None) is None

    with pytest.raises(RequestFailure):
        extract_next_url('<https://example.com/steal>; rel="next"')


def collection_context() -> dict[str, object]:
    return {
        "repository": "octocat/Hello-World",
        "branch": None,
        "requested_from": datetime(2025, 8, 14, tzinfo=timezone.utc),
        "requested_to_exclusive": datetime(2026, 8, 15, tzinfo=timezone.utc),
    }


def test_fetch_pages_follows_link_and_saves_exact_raw_json(tmp_path) -> None:
    second_url = f"{API_URL}?page=2"
    page_one = [{"number": 2, "created_at": "2026-01-02T00:00:00Z"}]
    page_two = [{"number": 1, "created_at": "2025-09-01T00:00:00Z"}]
    client = QueueClient(
        [
            api_result(
                page_one,
                url=API_URL,
                headers={"Link": f'<{second_url}>; rel="next"'},
            ),
            api_result(page_two, url=second_url),
        ]
    )

    dataset = fetch_pages(
        client,
        url=API_URL,
        params={"state": "open", "per_page": 100},
        dataset_name="open_issues",
        snapshot_dir=tmp_path,
        context=collection_context(),
        max_pages=100,
        timestamp_path=("created_at",),
        now_func=lambda: FIXED_NOW,
    )

    assert dataset["completeness"] == "complete"
    assert dataset["stop_reason"] == "no_next_link"
    assert dataset["records"] == 2
    assert dataset["pages_fetched"] == 2
    assert dataset["actual_from"] == "2025-09-01T00:00:00Z"
    assert dataset["actual_to"] == "2026-01-02T00:00:00Z"
    assert (tmp_path / "open_issues/page-0001.json").read_text().count(
        '"number": 2'
    ) == 1
    assert len(dataset["files"][0]["sha256"]) == 64
    assert client.calls[1] == (second_url, None)


def test_fetch_pages_marks_page_cap_as_partial(tmp_path) -> None:
    client = QueueClient(
        [
            api_result(
                [],
                headers={
                    "Link": f'<{API_URL}?page=2>; rel="next"',
                },
            )
        ]
    )

    dataset = fetch_pages(
        client,
        url=API_URL,
        params={"state": "open"},
        dataset_name="open_issues",
        snapshot_dir=tmp_path,
        context=collection_context(),
        max_pages=1,
        timestamp_path=("created_at",),
        now_func=lambda: FIXED_NOW,
    )

    assert dataset["completeness"] == "partial"
    assert dataset["stop_reason"] == "max_pages_reached"
    assert dataset["records"] == 0


def test_fetch_pages_preserves_bounds_after_midstream_failure(tmp_path) -> None:
    second_url = f"{API_URL}?page=2"
    client = QueueClient(
        [
            api_result(
                [{"created_at": "2026-01-02T00:00:00Z"}],
                headers={"Link": f'<{second_url}>; rel="next"'},
            ),
            RequestFailure("network_error", "offline"),
        ]
    )

    dataset = fetch_pages(
        client,
        url=API_URL,
        params={"state": "open"},
        dataset_name="open_issues",
        snapshot_dir=tmp_path,
        context=collection_context(),
        max_pages=100,
        timestamp_path=("created_at",),
        now_func=lambda: FIXED_NOW,
    )

    assert dataset["completeness"] == "partial"
    assert dataset["records"] == 1
    assert dataset["actual_from"] == "2026-01-02T00:00:00Z"


def test_fetch_pages_rejects_non_array_response(tmp_path) -> None:
    client = QueueClient([api_result({"items": []})])

    dataset = fetch_pages(
        client,
        url=API_URL,
        params={"state": "open"},
        dataset_name="open_issues",
        snapshot_dir=tmp_path,
        context=collection_context(),
        max_pages=100,
        timestamp_path=("created_at",),
        now_func=lambda: FIXED_NOW,
    )

    assert dataset["completeness"] == "unavailable"
    assert dataset["stop_reason"] == "invalid_response"
    assert "records" not in dataset


def test_empty_repository_409_is_complete_zero_commits(tmp_path) -> None:
    client = QueueClient(
        [
            RequestFailure(
                "http_error",
                "Git Repository is empty.",
                status_code=409,
            )
        ]
    )

    dataset = fetch_pages(
        client,
        url="https://api.github.com/repos/o/r/commits",
        params={"sha": "main"},
        dataset_name="commits",
        snapshot_dir=tmp_path,
        context={**collection_context(), "branch": "main"},
        max_pages=100,
        timestamp_path=("commit", "committer", "date"),
        now_func=lambda: FIXED_NOW,
    )

    assert dataset["completeness"] == "complete"
    assert dataset["records"] == 0
    assert dataset["stop_reason"] == "empty_repository"
