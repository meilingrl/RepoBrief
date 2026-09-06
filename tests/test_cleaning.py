"""Tests for frozen cleaning and classification rules."""

from datetime import datetime, timezone

import pandas as pd
import pytest

from repobrief.domain.analysis_rules import (
    bot_classification,
    classify_work_type,
    contributor_key,
)
from repobrief.domain.cleaning.commits import clean_commits, clean_latest_commit
from repobrief.domain.cleaning.issues import clean_issues, issue_age_bucket
from repobrief.domain.cleaning.releases import clean_releases


def context() -> dict[str, object]:
    return {
        "repository": "example/project",
        "branch": "main",
        "requested_from": datetime(2025, 1, 1, tzinfo=timezone.utc),
        "requested_to_exclusive": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "collected_at": datetime(2026, 1, 1, 12, tzinfo=timezone.utc),
    }


def dataset(status: str = "complete") -> dict[str, object]:
    return {"completeness": status, "limitation_note": ""}


def raw_commit(
    sha: str = "abc",
    *,
    message: object = "fix: correct parser",
    author_date: object = "2025-06-01T00:00:00Z",
    committer_date: object = "2025-06-02T00:00:00Z",
    parents: object = None,
    author: object = None,
    committer: object = None,
) -> dict[str, object]:
    return {
        "sha": sha,
        "commit": {
            "message": message,
            "author": {
                "name": " Alice  Example ",
                "email": " Alice@Example.COM ",
                "date": author_date,
            },
            "committer": {"date": committer_date},
        },
        "author": author,
        "committer": committer,
        "parents": [] if parents is None else parents,
    }


@pytest.mark.parametrize(
    ("subject", "expected"),
    [
        ("revert: previous change", "revert"),
        ("deps: bump urllib3", "dependency"),
        ("fix: docs typo", "fix"),
        ("feat(parser)!: add mode", "feature"),
        ("docs: fix readme", "docs"),
        ("test: add coverage", "test"),
        ("refactor: cleanup parser", "refactor"),
        ("perf: optimize loop", "performance"),
        ("ci: update workflow", "build_ci"),
        ("chore: format source", "maintenance"),
        ("miscellaneous wording", "other"),
        (None, "other"),
        ("security: fix regression", "fix"),
    ],
)
def test_work_type_classification_is_single_label_and_ordered(
    subject: object, expected: str
) -> None:
    assert classify_work_type(subject) == expected


def test_bot_rule_only_uses_actor_type_or_login_suffix() -> None:
    by_type = {"author": {"login": "service", "type": "Bot"}}
    by_login = {"committer": {"login": "dependabot[bot]", "type": "User"}}
    ordinary = {"author": {"login": "robot-fan", "type": "User"}}

    assert bot_classification(by_type) == (True, "author.type")
    assert bot_classification(by_login) == (True, "committer.login")
    assert bot_classification(ordinary) == (False, None)


def test_contributor_identity_uses_login_then_email_then_name() -> None:
    with_login = raw_commit(author={"login": "Alice", "type": "User"})
    assert contributor_key(with_login) == "login:alice"

    no_login = raw_commit()
    assert contributor_key(no_login) == "email:alice@example.com"

    no_email = raw_commit()
    no_email["commit"]["author"]["email"] = None
    assert contributor_key(no_email) == "name:alice example"


def test_clean_commits_keeps_merge_and_bot_and_filters_range() -> None:
    merge_bot = raw_commit(
        parents=[{"sha": "1"}, {"sha": "2"}],
        author={"login": "automation[bot]", "type": "Bot"},
    )
    outside = raw_commit("outside", committer_date="2026-01-01T00:00:00Z")

    frame, quality = clean_commits([merge_bot, outside], context(), dataset())

    assert list(frame["sha"]) == ["abc"]
    assert bool(frame.loc[0, "is_merge"]) is True
    assert bool(frame.loc[0, "is_bot"]) is True
    assert frame.loc[0, "bot_reason"] == "author.type;author.login"
    assert frame.loc[0, "work_type"] == "fix"
    assert quality["excluded_counts"]["out_of_range"] == 1
    assert quality["effective_completeness"] == "complete"


def test_missing_commit_core_field_is_excluded_and_downgrades() -> None:
    missing_date = raw_commit(committer_date=None)

    frame, quality = clean_commits([missing_date], context(), dataset())

    assert frame.empty
    assert quality["excluded_counts"]["missing_core"] == 1
    assert quality["effective_completeness"] == "partial"


@pytest.mark.parametrize(
    ("days", "expected"),
    [
        (0, "0–29 days"),
        (29, "0–29 days"),
        (30, "30–89 days"),
        (89, "30–89 days"),
        (90, "90–179 days"),
        (179, "90–179 days"),
        (180, "180–364 days"),
        (364, "180–364 days"),
        (365, "365+ days"),
        (None, "unknown"),
    ],
)
def test_issue_age_buckets(days: int | None, expected: str) -> None:
    assert issue_age_bucket(days) == expected


def test_clean_open_issues_excludes_pr_and_preserves_unknowns() -> None:
    issue = {
        "number": 1,
        "state": "open",
        "title": "Question",
        "created_at": "2025-12-02T12:00:00Z",
        "closed_at": None,
        "comments": 0,
        "user": {"login": "alice"},
        "html_url": "https://github.com/example/project/issues/1",
    }
    missing_created = {**issue, "number": 2, "created_at": None, "comments": None}
    pull_request = {**issue, "number": 3, "pull_request": {"url": "x"}}

    frame, quality = clean_issues(
        [issue, missing_created, pull_request],
        "open",
        context(),
        dataset(),
    )

    assert list(frame["number"]) == [1, 2]
    assert frame.loc[0, "age_days"] == 30
    assert frame.loc[0, "age_bucket"] == "30–89 days"
    assert pd.isna(frame.loc[1, "age_days"])
    assert frame.loc[1, "age_bucket"] == "unknown"
    assert pd.isna(frame.loc[1, "comments"])
    assert quality["excluded_counts"]["pull_requests"] == 1
    assert quality["effective_completeness"] == "partial"


def test_clean_closed_issues_uses_closed_at_range() -> None:
    inside = {
        "number": 1,
        "state": "closed",
        "created_at": "2024-01-01T00:00:00Z",
        "closed_at": "2025-03-01T00:00:00Z",
        "comments": 2,
    }
    outside = {**inside, "number": 2, "closed_at": "2024-12-31T23:59:59Z"}

    frame, quality = clean_issues([inside, outside], "closed", context(), dataset())

    assert list(frame["number"]) == [1]
    assert quality["excluded_counts"]["out_of_range"] == 1


def test_clean_releases_excludes_draft_and_range_and_marks_prerelease() -> None:
    stable = {
        "id": 1,
        "tag_name": "v1",
        "name": "One",
        "published_at": "2025-03-01T00:00:00Z",
        "draft": False,
        "prerelease": False,
    }
    prerelease = {**stable, "id": 2, "tag_name": "v2rc", "prerelease": True}
    draft = {**stable, "id": 3, "draft": True}
    outside = {**stable, "id": 4, "published_at": "2024-12-01T00:00:00Z"}

    frame, quality = clean_releases(
        [stable, prerelease, draft, outside], context(), dataset()
    )

    assert list(frame["release_type"]) == ["stable", "prerelease"]
    assert quality["excluded_counts"]["drafts"] == 1
    assert quality["excluded_counts"]["out_of_range"] == 1
    assert quality["effective_completeness"] == "complete"


def test_latest_commit_zero_and_missing_are_distinct() -> None:
    latest, complete_quality = clean_latest_commit([], dataset())
    missing, partial_quality = clean_latest_commit(
        [{"commit": {"committer": {"date": None}}}], dataset()
    )

    assert latest is None
    assert complete_quality["effective_completeness"] == "complete"
    assert missing is None
    assert partial_quality["effective_completeness"] == "partial"
