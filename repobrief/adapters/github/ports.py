"""Minimal transport contract used by collection and fixed-response tests."""

from typing import Any, Protocol


class GitHubTransport(Protocol):
    def request_json(
        self, url: str, *, params: dict[str, Any] | None = None
    ) -> dict[str, Any]: ...
