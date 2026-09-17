"""Prepare clean frames, quality records, and metrics without side effects."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pandas as pd

from repobrief.domain.analysis_rules import (
    quality_record,
)
from repobrief.domain.cleaning.commits import clean_commits, clean_latest_commit
from repobrief.domain.cleaning.issues import clean_issues
from repobrief.domain.cleaning.releases import clean_releases
from repobrief.domain.metrics.build import build_metrics


@dataclass
class PreparedAnalysis:
    frames: dict[str, pd.DataFrame]
    qualities: dict[str, dict[str, Any]]
    metrics: dict[str, Any]


def prepare_analysis(context: dict[str, Any]) -> PreparedAnalysis:
    """Compute from verified in-memory inputs, without reading or writing files."""
    manifest = context["manifest"]
    raw = context["raw"]

    commits, commit_quality = clean_commits(
        raw["commits"], context, manifest["datasets"]["commits"]
    )
    open_issues, open_quality = clean_issues(
        raw["open_issues"],
        "open",
        context,
        manifest["datasets"]["open_issues"],
    )
    closed_issues, closed_quality = clean_issues(
        raw["closed_issues"],
        "closed",
        context,
        manifest["datasets"]["closed_issues"],
    )
    releases, release_quality = clean_releases(
        raw["releases"], context, manifest["datasets"]["releases"]
    )
    latest_commit, latest_quality = clean_latest_commit(
        raw["latest_commit"], manifest["datasets"]["latest_commit"]
    )
    repository_quality = quality_record(
        manifest["datasets"]["repository"]["completeness"],
        manifest["datasets"]["repository"].get("limitation_note"),
        int(manifest["datasets"]["repository"].get("records", 0)),
    )
    repository_quality["output_records"] = repository_quality["raw_records"]

    frames = {
        "commits": commits,
        "open_issues": open_issues,
        "closed_issues": closed_issues,
        "releases": releases,
    }
    qualities = {
        "repository": repository_quality,
        "latest_commit": latest_quality,
        "commits": commit_quality,
        "open_issues": open_quality,
        "closed_issues": closed_quality,
        "releases": release_quality,
    }
    for name, quality in qualities.items():
        dataset = manifest["datasets"][name]
        quality["pages_fetched"] = dataset.get("pages_fetched", 0)
        quality["actual_from"] = dataset.get("actual_from")
        quality["actual_to"] = dataset.get("actual_to")
    metrics = build_metrics(frames, qualities, latest_commit, context)

    return PreparedAnalysis(frames, qualities, metrics)
