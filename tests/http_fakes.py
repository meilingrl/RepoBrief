"""Fixed HTTP helpers shared by RepoBrief tests."""

from __future__ import annotations

from typing import Any


class FakeResponse:
    """Small requests.Response substitute with an explicit JSON payload."""

    def __init__(
        self,
        status_code: int,
        payload: Any,
        *,
        headers: dict[str, str] | None = None,
        url: str = "https://api.github.com/example",
    ) -> None:
        self.status_code = status_code
        self.payload = payload
        self.headers = headers or {}
        self.url = url

    def json(self) -> Any:
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class QueueSession:
    """Return queued responses or raise queued exceptions."""

    def __init__(self, outcomes: list[Any]) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []

    def get(
        self,
        url: str,
        *,
        params: dict[str, Any] | None,
        headers: dict[str, str],
        timeout: tuple[int, int],
    ) -> FakeResponse:
        self.calls.append(
            {
                "url": url,
                "params": params,
                "headers": headers,
                "timeout": timeout,
            }
        )
        if not self.outcomes:
            raise AssertionError(f"Unexpected HTTP call: {url}")
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class QueueClient:
    """Return queued request_json results or RequestFailure objects."""

    def __init__(self, outcomes: list[Any]) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[str, dict[str, Any] | None]] = []

    def request_json(
        self, url: str, *, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self.calls.append((url, params))
        if not self.outcomes:
            raise AssertionError(f"Unexpected request_json call: {url}")
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def api_result(
    payload: Any,
    *,
    url: str = "https://api.github.com/example",
    headers: dict[str, str] | None = None,
    status_code: int = 200,
) -> dict[str, Any]:
    """Build a successful GitHubClient.request_json result."""

    return {
        "data": payload,
        "status_code": status_code,
        "headers": {key.lower(): value for key, value in (headers or {}).items()},
        "url": url,
    }
