"""adapters.github.config: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

import re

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
