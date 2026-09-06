"""domain.metrics.releases: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

from typing import Any

import pandas as pd

from repobrief.domain.analysis_rules import format_utc
from repobrief.domain.metrics.common import metric, metric_status, status_note


def build_release_metrics(
    frame: pd.DataFrame, quality: dict[str, Any]
) -> dict[str, Any]:
    """Calculate GitHub Release counts, latest time, and adjacent intervals."""

    status = metric_status(quality)
    note = status_note(quality)
    if status == "unavailable":
        unavailable = metric(None, "unavailable", note=note)
        return {
            "status": status,
            "total": unavailable,
            "stable_count": unavailable,
            "prerelease_count": unavailable,
            "latest": unavailable,
            "intervals": metric([], "unavailable", note=note),
            "interval_median": unavailable,
        }

    total = len(frame)
    stable_count = int((frame["release_type"] == "stable").sum()) if total else 0
    prerelease_count = (
        int((frame["release_type"] == "prerelease").sum()) if total else 0
    )
    latest = format_utc(frame["published_at"].max()) if total else None
    latest_status = status if total or status != "complete" else "not_applicable"

    intervals: list[float] = []
    if total >= 2:
        ordered = frame["published_at"].sort_values()
        intervals = [
            round(delta.total_seconds() / 86400, 6) for delta in ordered.diff().dropna()
        ]
    if intervals:
        median = float(pd.Series(intervals).median())
        interval_status = status
    elif status == "complete":
        median = None
        interval_status = "not_applicable"
    else:
        median = None
        interval_status = status

    return {
        "status": status,
        "total": metric(total, status, unit="records", note=note),
        "stable_count": metric(stable_count, status, unit="records", note=note),
        "prerelease_count": metric(prerelease_count, status, unit="records", note=note),
        "latest": metric(latest, latest_status, unit="datetime", note=note),
        "intervals": metric(intervals, interval_status, unit="days", note=note),
        "interval_median": metric(median, interval_status, unit="days", note=note),
    }
