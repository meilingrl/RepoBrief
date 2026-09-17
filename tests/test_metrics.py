"""Tests for factual metrics, zero values, and incomplete inputs."""

from datetime import datetime, timezone

import pandas as pd

from repobrief.domain.analysis_rules import frame_with_columns
from repobrief.domain.metrics.commits import (
    build_commit_metrics,
    build_latest_commit_metric,
)
from repobrief.domain.metrics.issues import build_issue_metrics
from repobrief.domain.metrics.releases import build_release_metrics
from repobrief.domain.schemas import (
    COMMIT_COLUMNS,
    ISSUE_COLUMNS,
    OPEN_ISSUE_COLUMNS,
    RELEASE_COLUMNS,
)


def context() -> dict[str, object]:
    return {
        "requested_from": datetime(2025, 1, 1, tzinfo=timezone.utc),
        "requested_to_exclusive": datetime(2025, 4, 1, tzinfo=timezone.utc),
    }


def quality(
    status: str = "complete", *, missing: dict[str, int] | None = None
) -> dict[str, object]:
    return {
        "effective_completeness": status,
        "limitation_notes": [] if status == "complete" else ["部分数据"],
        "field_missing_counts": missing or {},
    }


def commit_frame(rows: list[dict]) -> pd.DataFrame:
    frame = frame_with_columns(rows, COMMIT_COLUMNS)
    if not frame.empty:
        frame["committer_date"] = pd.to_datetime(frame["committer_date"], utc=True)
        frame["author_date"] = pd.to_datetime(frame["author_date"], utc=True)
        frame["is_merge"] = frame["is_merge"].astype("boolean")
        frame["is_bot"] = frame["is_bot"].astype("boolean")
    return frame


def commit_row(
    sha: str,
    timestamp: str,
    *,
    contributor: str | None,
    is_merge: object = False,
    is_bot: bool = False,
    work_type: str = "fix",
) -> dict:
    return {
        "repository": "example/project",
        "branch": "main",
        "sha": sha,
        "message_subject": "example",
        "author_name": "A",
        "author_email": "a@example.com",
        "author_login": "a",
        "author_date": timestamp,
        "committer_date": timestamp,
        "contributor_key": contributor,
        "is_merge": is_merge,
        "is_bot": is_bot,
        "bot_reason": "author.type" if is_bot else None,
        "work_type": work_type,
    }


def test_complete_zero_commits_fill_months_but_shares_are_not_applicable() -> None:
    metrics = build_commit_metrics(
        frame_with_columns([], COMMIT_COLUMNS), quality(), context()
    )

    assert metrics["total"] == {
        "value": 0,
        "status": "complete",
        "unit": "records",
    }
    assert metrics["monthly"]["value"] == [
        {"month": "2025-01", "count": 0},
        {"month": "2025-02", "count": 0},
        {"month": "2025-03", "count": 0},
    ]
    assert metrics["merge_share"]["status"] == "not_applicable"
    assert metrics["latest_in_range"]["status"] == "not_applicable"


def test_partial_zero_commits_do_not_invent_zero_months() -> None:
    metrics = build_commit_metrics(
        frame_with_columns([], COMMIT_COLUMNS), quality("partial"), context()
    )

    assert metrics["total"]["value"] == 0
    assert metrics["total"]["status"] == "partial"
    assert all(item["count"] is None for item in metrics["monthly"]["value"])
    assert metrics["merge_share"]["status"] == "partial"


def test_commit_counts_distributions_and_tied_busiest_months() -> None:
    frame = commit_frame(
        [
            commit_row(
                "a",
                "2025-01-01T00:00:00Z",
                contributor="login:alice",
                is_merge=True,
                is_bot=True,
                work_type="fix",
            ),
            commit_row(
                "b",
                "2025-03-01T00:00:00Z",
                contributor="login:alice",
                work_type="docs",
            ),
            commit_row(
                "c",
                "2025-03-02T00:00:00Z",
                contributor=None,
                work_type="fix",
            ),
        ]
    )

    metrics = build_commit_metrics(frame, quality(), context())

    assert metrics["active_months"]["value"] == 2
    assert metrics["busiest_months"]["value"] == ["2025-03"]
    assert metrics["merge_count"]["value"] == 1
    assert metrics["merge_share"]["value"] == 0.333333
    assert metrics["bot_count"]["value"] == 1
    assert metrics["contributors"]["value"][:2] == [
        {"contributor_key": "login:alice", "count": 2, "share": 0.666667},
        {"contributor_key": "身份不可用", "count": 1, "share": 0.333333},
    ]
    fix = next(
        item for item in metrics["work_types"]["value"] if item["work_type"] == "fix"
    )
    assert fix == {"work_type": "fix", "count": 2, "share": 0.666667}


def test_missing_parents_downgrades_only_merge_metrics() -> None:
    frame = commit_frame(
        [
            commit_row(
                "a",
                "2025-01-01T00:00:00Z",
                contributor="login:alice",
                is_merge=pd.NA,
            )
        ]
    )

    metrics = build_commit_metrics(frame, quality(), context())

    assert metrics["total"]["status"] == "complete"
    assert metrics["merge_count"]["status"] == "partial"
    assert metrics["merge_count"]["value"] == 0


def test_issue_metrics_distinguish_unknown_comments_and_median() -> None:
    open_frame = frame_with_columns(
        [
            {
                "number": 1,
                "comments": 0,
                "age_days": 10,
                "age_bucket": "0–29 days",
            },
            {
                "number": 2,
                "comments": pd.NA,
                "age_days": 30,
                "age_bucket": "30–89 days",
            },
        ],
        OPEN_ISSUE_COLUMNS,
    )
    open_frame["comments"] = open_frame["comments"].astype("Int64")
    open_frame["age_days"] = open_frame["age_days"].astype("Int64")
    closed_frame = frame_with_columns([], ISSUE_COLUMNS)

    metrics = build_issue_metrics(open_frame, closed_frame, quality(), quality())

    assert metrics["open_total"]["value"] == 2
    assert metrics["closed_total"]["value"] == 0
    assert metrics["open_age_median"]["value"] == 20.0
    assert metrics["open_no_comments"]["value"] == 1
    assert metrics["open_no_comments"]["status"] == "partial"
    assert metrics["open_unknown_comments"]["value"] == 1


def test_release_intervals_and_types() -> None:
    frame = frame_with_columns(
        [
            {
                "published_at": "2025-01-01T00:00:00Z",
                "release_type": "stable",
            },
            {
                "published_at": "2025-01-11T00:00:00Z",
                "release_type": "prerelease",
            },
            {
                "published_at": "2025-01-31T00:00:00Z",
                "release_type": "stable",
            },
        ],
        RELEASE_COLUMNS,
    )
    frame["published_at"] = pd.to_datetime(frame["published_at"], utc=True)

    metrics = build_release_metrics(frame, quality())

    assert metrics["total"]["value"] == 3
    assert metrics["stable_count"]["value"] == 2
    assert metrics["prerelease_count"]["value"] == 1
    assert metrics["intervals"]["value"] == [10.0, 20.0]
    assert metrics["interval_median"]["value"] == 15.0


def test_single_or_zero_release_interval_is_not_zero_days() -> None:
    empty = frame_with_columns([], RELEASE_COLUMNS)
    metrics = build_release_metrics(empty, quality())

    assert metrics["total"]["value"] == 0
    assert metrics["intervals"]["value"] == []
    assert metrics["interval_median"]["status"] == "not_applicable"
    assert metrics["interval_median"]["value"] is None


def test_latest_commit_complete_zero_differs_from_unavailable() -> None:
    zero = build_latest_commit_metric(None, quality())
    unavailable = build_latest_commit_metric(None, quality("unavailable"))

    assert zero["status"] == "not_applicable"
    assert unavailable["status"] == "unavailable"
