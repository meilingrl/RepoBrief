"""domain.schemas: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

import re

ANALYZER_VERSION = "0.1.0"


ANALYSIS_SCHEMA_VERSION = 1


EXPECTED_MANIFEST_SCHEMA_VERSION = 1


EXPECTED_SELECTION_SCHEMA_VERSION = 1


VALID_COMPLETENESS = {"complete", "partial", "unavailable"}


REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


COMMIT_COLUMNS = [
    "repository",
    "branch",
    "sha",
    "message_subject",
    "author_name",
    "author_email",
    "author_login",
    "author_date",
    "committer_date",
    "contributor_key",
    "is_merge",
    "is_bot",
    "bot_reason",
    "work_type",
]


ISSUE_COLUMNS = [
    "repository",
    "number",
    "title",
    "state",
    "created_at",
    "closed_at",
    "comments",
    "author_login",
    "html_url",
]


OPEN_ISSUE_COLUMNS = [*ISSUE_COLUMNS, "age_days", "age_bucket"]


RELEASE_COLUMNS = [
    "repository",
    "id",
    "tag_name",
    "name",
    "published_at",
    "release_type",
    "html_url",
]


WORK_TYPE_RULES = [
    ("revert", {"revert"}, {"revert", "rollback"}),
    (
        "dependency",
        {"deps"},
        {"dependabot", "dependency", "dependencies", "bump"},
    ),
    (
        "fix",
        {"fix", "bugfix", "hotfix"},
        {"fix", "fixed", "bug", "hotfix", "regression"},
    ),
    (
        "feature",
        {"feat", "feature"},
        {"add", "implement", "introduce", "feature"},
    ),
    ("docs", {"docs", "doc"}, {"docs", "documentation", "readme"}),
    ("test", {"test", "tests"}, {"test", "tests", "spec", "coverage"}),
    (
        "refactor",
        {"refactor"},
        {"refactor", "cleanup", "restructure"},
    ),
    (
        "performance",
        {"perf", "performance"},
        {"performance", "optimize", "optimization"},
    ),
    ("build_ci", {"build", "ci", "cd"}, {"build", "workflow", "pipeline"}),
    (
        "maintenance",
        {"chore", "style"},
        {"chore", "maintenance", "style", "format", "lint"},
    ),
]


WORK_TYPES = [rule[0] for rule in WORK_TYPE_RULES] + ["other"]


CONVENTIONAL_COMMIT_RE = re.compile(r"^([a-z]+)(?:\([^\r\n)]+\))?!?:")


AGE_BUCKETS = [
    "0–29 days",
    "30–89 days",
    "90–179 days",
    "180–364 days",
    "365+ days",
    "unknown",
]


STATUS_LABELS = {
    "complete": "完整",
    "partial": "部分数据",
    "unavailable": "不可用",
    "not_applicable": "不适用",
}
