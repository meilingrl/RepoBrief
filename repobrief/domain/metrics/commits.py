"""domain.metrics.commits: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

from typing import Any

import pandas as pd

from repobrief.domain.analysis_rules import format_utc
from repobrief.domain.metrics.common import (
    adjusted_metric_status,
    metric,
    metric_status,
    month_keys,
    share_metric,
    status_note,
)
from repobrief.domain.schemas import WORK_TYPES


def build_commit_metrics(
    frame: pd.DataFrame,
    quality: dict[str, Any],
    context: dict[str, Any],
) -> dict[str, Any]:
    """Calculate all Commit metrics from the processed DataFrame."""

    status = metric_status(quality)
    note = status_note(quality)
    if status == "unavailable":
        unavailable = metric(None, "unavailable", note=note)
        return {
            "status": status,
            "total": unavailable,
            "monthly": metric([], "unavailable", note=note),
            "active_months": unavailable,
            "busiest_months": metric([], "unavailable", note=note),
            "latest_in_range": unavailable,
            "merge_count": unavailable,
            "merge_share": unavailable,
            "bot_count": unavailable,
            "bot_share": unavailable,
            "contributors": metric([], "unavailable", note=note),
            "work_types": metric([], "unavailable", note=note),
        }

    total = len(frame)
    observed_counts: dict[str, int] = {}
    if total:
        observed_counts = (
            frame.assign(month=frame["committer_date"].dt.strftime("%Y-%m"))
            .groupby("month")
            .size()
            .astype(int)
            .to_dict()
        )
    monthly = []
    for month in month_keys(
        context["requested_from"], context["requested_to_exclusive"]
    ):
        count: int | None
        if month in observed_counts:
            count = observed_counts[month]
        elif status == "complete":
            count = 0
        else:
            count = None
        monthly.append({"month": month, "count": count})

    active_months = sum(1 for count in observed_counts.values() if count > 0)
    maximum = max(observed_counts.values(), default=0)
    busiest = (
        sorted(month for month, count in observed_counts.items() if count == maximum)
        if maximum > 0
        else []
    )
    latest = format_utc(frame["committer_date"].max()) if total else None
    latest_status = status
    if total == 0 and status == "complete":
        latest_status = "not_applicable"

    merge_unknown = int(frame["is_merge"].isna().sum()) if total else 0
    merge_status = adjusted_metric_status(status, merge_unknown)
    merge_count = int(frame["is_merge"].fillna(False).sum()) if total else 0
    merge_note = note
    if merge_unknown:
        detail = f"{merge_unknown} 条提交缺少 parents，未计入 Merge 数量"
        merge_note = f"{note}; {detail}" if note else detail

    bot_count = int(frame["is_bot"].fillna(False).sum()) if total else 0
    contributor_series = (
        frame["contributor_key"].astype("string").fillna("身份不可用")
        if total
        else pd.Series([], dtype="string")
    )
    contributor_counts = contributor_series.value_counts().to_dict()
    contributors = [
        {
            "contributor_key": key,
            "count": int(count),
            "share": round(int(count) / total, 6) if total else None,
        }
        for key, count in sorted(
            contributor_counts.items(), key=lambda item: (-item[1], item[0])
        )
    ]
    work_counts = frame["work_type"].value_counts().to_dict() if total else {}
    work_types = [
        {
            "work_type": work_type,
            "count": int(work_counts.get(work_type, 0)),
            "share": (
                round(int(work_counts.get(work_type, 0)) / total, 6) if total else None
            ),
        }
        for work_type in WORK_TYPES
    ]

    return {
        "status": status,
        "total": metric(total, status, unit="records", note=note),
        "monthly": metric(monthly, status, note=note),
        "active_months": metric(active_months, status, unit="months", note=note),
        "busiest_months": metric(busiest, status, note=note),
        "latest_in_range": metric(latest, latest_status, unit="datetime", note=note),
        "merge_count": metric(
            merge_count, merge_status, unit="records", note=merge_note
        ),
        "merge_share": share_metric(merge_count, total, merge_status, merge_note),
        "bot_count": metric(bot_count, status, unit="records", note=note),
        "bot_share": share_metric(bot_count, total, status, note),
        "contributors": metric(contributors, status, note=note),
        "work_types": metric(work_types, status, note=note),
    }


def build_latest_commit_metric(
    latest: pd.Timestamp | None, quality: dict[str, Any]
) -> dict[str, Any]:
    """Build the independent selected-branch latest Commit metric."""

    status = metric_status(quality)
    note = status_note(quality)
    if latest is not None:
        return metric(format_utc(latest), status, unit="datetime", note=note)
    if status == "complete":
        return metric(None, "not_applicable", unit="datetime", note=note)
    return metric(None, status, unit="datetime", note=note)
