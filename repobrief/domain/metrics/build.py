"""domain.metrics.build: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

from typing import Any

import pandas as pd

from repobrief.domain.analysis_rules import format_utc
from repobrief.domain.metrics.commits import (
    build_commit_metrics,
    build_latest_commit_metric,
)
from repobrief.domain.metrics.issues import build_issue_metrics
from repobrief.domain.metrics.releases import build_release_metrics
from repobrief.domain.schemas import ANALYSIS_SCHEMA_VERSION


def build_metrics(
    frames: dict[str, pd.DataFrame],
    qualities: dict[str, dict[str, Any]],
    latest_commit: pd.Timestamp | None,
    context: dict[str, Any],
) -> dict[str, Any]:
    """Build the single metrics object used by charts and reports."""

    return {
        "metrics_schema_version": ANALYSIS_SCHEMA_VERSION,
        "repository": context["repository"],
        "branch": context["branch"],
        "requested_from": format_utc(context["requested_from"]),
        "requested_to_exclusive": format_utc(context["requested_to_exclusive"]),
        "collected_at": format_utc(context["collected_at"]),
        "data_source": context["selection"]["data_source"],
        "commits": build_commit_metrics(
            frames["commits"], qualities["commits"], context
        ),
        "latest_commit": build_latest_commit_metric(
            latest_commit, qualities["latest_commit"]
        ),
        "issues": build_issue_metrics(
            frames["open_issues"],
            frames["closed_issues"],
            qualities["open_issues"],
            qualities["closed_issues"],
        ),
        "releases": build_release_metrics(frames["releases"], qualities["releases"]),
    }
