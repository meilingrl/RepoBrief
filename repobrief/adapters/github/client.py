"""adapters.github.client: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlparse

import requests

from repobrief.adapters.github.config import (
    API_BASE_URL,
    COLLECTOR_VERSION,
    EMPTY_REPOSITORY_TEXT,
    GITHUB_API_VERSION,
    MAX_RATE_LIMIT_WAIT,
    MAX_RETRIES,
    NEXT_LINK_RE,
    REQUEST_TIMEOUT,
    RETRY_DELAYS,
    SAVED_RESPONSE_HEADERS,
)
from repobrief.adapters.github.ports import GitHubTransport
from repobrief.domain.collection_rules import utc_now
from repobrief.domain.errors import FatalCollectionError, RequestFailure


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


def _response_error_detail(response: Any) -> str:
    """Read an error detail only for in-process response classification."""

    try:
        payload = response.json()
    except (ValueError, TypeError):
        return ""
    if isinstance(payload, dict) and isinstance(payload.get("message"), str):
        return payload["message"]
    return ""


def safe_error_message(status_code: int, detail: str) -> str:
    """Return a fixed external-error summary safe for persisted evidence."""

    if EMPTY_REPOSITORY_TEXT in detail.lower():
        return "Git Repository is empty"
    return f"GitHub API returned HTTP {status_code}"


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

            detail = _response_error_detail(response)
            message = safe_error_message(status_code, detail)
            rate_limited = is_rate_limited(status_code, saved_headers, detail)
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


def api_repository_url(repository: str, suffix: str = "") -> str:
    """Build a GitHub API repository URL with encoded path components."""

    owner, name = repository.split("/", 1)
    base = f"{API_BASE_URL}/repos/{quote(owner, safe='')}/{quote(name, safe='')}"
    return f"{base}{suffix}"


def repository_request(
    client: GitHubTransport, requested_repository: str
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
