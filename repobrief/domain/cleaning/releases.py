"""domain.cleaning.releases: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

from typing import Any

import pandas as pd

from repobrief.domain.analysis_rules import (
    downgrade_for_quality,
    frame_with_columns,
    normalized_string,
    parse_optional_timestamp,
    quality_record,
    valid_integer,
)
from repobrief.domain.schemas import RELEASE_COLUMNS


def clean_releases(
    raw_items: list[Any], context: dict[str, Any], dataset: dict[str, Any]
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Clean published GitHub Releases, excluding Draft records."""

    quality = quality_record(
        dataset["completeness"], dataset.get("limitation_note"), len(raw_items)
    )
    if dataset["completeness"] == "unavailable":
        return frame_with_columns([], RELEASE_COLUMNS), quality

    rows: list[dict[str, Any]] = []
    missing: dict[str, int] = {}
    drafts = 0
    out_of_range = 0
    missing_core = 0
    requested_from = pd.Timestamp(context["requested_from"])
    requested_to = pd.Timestamp(context["requested_to_exclusive"])

    for item in raw_items:
        if not isinstance(item, dict):
            missing_core += 1
            missing["record"] = missing.get("record", 0) + 1
            continue
        release_id = valid_integer(item.get("id"), allow_zero=False)
        published_at = parse_optional_timestamp(item.get("published_at"))
        draft = item.get("draft")
        prerelease = item.get("prerelease")
        invalid = False
        for field, value in (
            ("id", release_id),
            ("published_at", None if pd.isna(published_at) else published_at),
            ("draft", draft if isinstance(draft, bool) else None),
            ("prerelease", prerelease if isinstance(prerelease, bool) else None),
        ):
            if value is None:
                missing[field] = missing.get(field, 0) + 1
                invalid = True
        if invalid:
            missing_core += 1
            continue
        if draft is True:
            drafts += 1
            continue
        if published_at < requested_from or published_at >= requested_to:
            out_of_range += 1
            continue

        rows.append(
            {
                "repository": context["repository"],
                "id": release_id,
                "tag_name": normalized_string(item.get("tag_name")),
                "name": normalized_string(item.get("name")),
                "published_at": published_at,
                "release_type": "prerelease" if prerelease else "stable",
                "html_url": normalized_string(item.get("html_url")),
            }
        )

    frame = frame_with_columns(rows, RELEASE_COLUMNS)
    if not frame.empty:
        frame["id"] = frame["id"].astype("Int64")
        frame["published_at"] = pd.to_datetime(frame["published_at"], utc=True)

    quality["output_records"] = len(frame)
    quality["excluded_counts"] = {
        "drafts": drafts,
        "out_of_range": out_of_range,
        "missing_core": missing_core,
    }
    quality["field_missing_counts"] = missing
    downgrade_for_quality(
        quality,
        reason=f"{missing_core} 条 Release 缺少范围或类型核心字段，已排除",
        affected_records=missing_core,
    )
    return frame, quality
