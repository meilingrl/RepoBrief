"""domain.errors: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

from typing import Any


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


class AnalysisError(Exception):
    """Base class for expected analysis errors."""


class AnalysisInputError(AnalysisError):
    """A selected local snapshot is missing, corrupt, or unsafe."""
