"""domain.metrics.issues: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

from typing import Any

import pandas as pd

from repobrief.domain.metrics.common import (
    adjusted_metric_status,
    metric,
    metric_status,
    status_note,
)
from repobrief.domain.schemas import AGE_BUCKETS


def build_issue_metrics(
    open_frame: pd.DataFrame,
    closed_frame: pd.DataFrame,
    open_quality: dict[str, Any],
    closed_quality: dict[str, Any],
) -> dict[str, Any]:
    """Calculate Open/Closed Issue counts and Open Issue age/comment facts."""

    open_status = metric_status(open_quality)
    closed_status = metric_status(closed_quality)
    open_note = status_note(open_quality)
    closed_note = status_note(closed_quality)

    if open_status == "unavailable":
        open_total = metric(None, "unavailable", note=open_note)
        age_distribution = metric([], "unavailable", note=open_note)
        age_median = metric(None, "unavailable", unit="days", note=open_note)
        no_comments = metric(None, "unavailable", note=open_note)
        unknown_comments = metric(None, "unavailable", note=open_note)
    else:
        open_count = len(open_frame)
        open_total = metric(open_count, open_status, unit="records", note=open_note)
        bucket_counts = open_frame["age_bucket"].value_counts().to_dict()
        age_distribution_value = [
            {"bucket": bucket, "count": int(bucket_counts.get(bucket, 0))}
            for bucket in AGE_BUCKETS
            if bucket != "unknown" or int(bucket_counts.get(bucket, 0)) > 0
        ]
        age_distribution = metric(age_distribution_value, open_status, note=open_note)
        available_age = open_frame["age_days"].dropna()
        if len(available_age):
            median_value = float(available_age.median())
            age_median = metric(median_value, open_status, unit="days", note=open_note)
        elif open_count == 0 and open_status == "complete":
            age_median = metric(None, "not_applicable", unit="days")
        else:
            age_median = metric(
                None,
                "unavailable" if open_count else open_status,
                unit="days",
                note=open_note or "没有可用的 Issue 年龄",
            )

        unknown_comment_count = int(open_frame["comments"].isna().sum())
        no_comment_count = int((open_frame["comments"] == 0).fillna(False).sum())
        no_comment_status = adjusted_metric_status(open_status, unknown_comment_count)
        comment_note = open_note
        if unknown_comment_count:
            detail = f"{unknown_comment_count} 条 Open Issue 的 comments 不可用"
            comment_note = f"{open_note}; {detail}" if open_note else detail
        no_comments = metric(
            no_comment_count,
            no_comment_status,
            unit="records",
            note=comment_note,
        )
        unknown_comments = metric(
            unknown_comment_count, open_status, unit="records", note=open_note
        )

    closed_total = (
        metric(None, "unavailable", note=closed_note)
        if closed_status == "unavailable"
        else metric(len(closed_frame), closed_status, unit="records", note=closed_note)
    )
    return {
        "open_status": open_status,
        "closed_status": closed_status,
        "open_total": open_total,
        "closed_total": closed_total,
        "open_age_distribution": age_distribution,
        "open_age_median": age_median,
        "open_no_comments": no_comments,
        "open_unknown_comments": unknown_comments,
    }
