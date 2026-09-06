"""domain.cleaning.commits: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

from typing import Any

import pandas as pd

from repobrief.domain.analysis_rules import (
    bot_classification,
    classify_work_type,
    contributor_key,
    downgrade_for_quality,
    frame_with_columns,
    message_subject,
    nested_value,
    normalized_string,
    parse_optional_timestamp,
    quality_record,
)
from repobrief.domain.schemas import COMMIT_COLUMNS


def clean_commits(
    raw_items: list[Any], context: dict[str, Any], dataset: dict[str, Any]
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Clean range Commit records according to the frozen field rules."""

    quality = quality_record(
        dataset["completeness"], dataset.get("limitation_note"), len(raw_items)
    )
    if dataset["completeness"] == "unavailable":
        return frame_with_columns([], COMMIT_COLUMNS), quality

    rows: list[dict[str, Any]] = []
    missing: dict[str, int] = {}
    out_of_range = 0
    missing_core = 0
    requested_from = pd.Timestamp(context["requested_from"])
    requested_to = pd.Timestamp(context["requested_to_exclusive"])

    for item in raw_items:
        sha = normalized_string(item.get("sha")) if isinstance(item, dict) else None
        committer_date = parse_optional_timestamp(
            nested_value(item, ("commit", "committer", "date"))
        )
        if sha is None:
            missing["sha"] = missing.get("sha", 0) + 1
        if pd.isna(committer_date):
            missing["committer_date"] = missing.get("committer_date", 0) + 1
        if sha is None or pd.isna(committer_date):
            missing_core += 1
            continue
        if committer_date < requested_from or committer_date >= requested_to:
            out_of_range += 1
            continue

        author_date = parse_optional_timestamp(
            nested_value(item, ("commit", "author", "date"))
        )
        if pd.isna(author_date):
            missing["author_date"] = missing.get("author_date", 0) + 1

        parents = item.get("parents") if isinstance(item, dict) else None
        is_merge: Any
        if isinstance(parents, list):
            is_merge = len(parents) > 1
        else:
            is_merge = pd.NA
            missing["parents"] = missing.get("parents", 0) + 1

        subject = message_subject(nested_value(item, ("commit", "message")))
        if subject is None:
            missing["message_subject"] = missing.get("message_subject", 0) + 1
        identity = contributor_key(item)
        if identity is None:
            missing["contributor_key"] = missing.get("contributor_key", 0) + 1
        is_bot, bot_reason = bot_classification(item)

        rows.append(
            {
                "repository": context["repository"],
                "branch": context["branch"],
                "sha": sha,
                "message_subject": subject,
                "author_name": normalized_string(
                    nested_value(item, ("commit", "author", "name"))
                ),
                "author_email": normalized_string(
                    nested_value(item, ("commit", "author", "email"))
                ),
                "author_login": normalized_string(
                    nested_value(item, ("author", "login"))
                ),
                "author_date": author_date,
                "committer_date": committer_date,
                "contributor_key": identity,
                "is_merge": is_merge,
                "is_bot": is_bot,
                "bot_reason": bot_reason,
                "work_type": classify_work_type(subject),
            }
        )

    frame = frame_with_columns(rows, COMMIT_COLUMNS)
    if not frame.empty:
        frame["author_date"] = pd.to_datetime(frame["author_date"], utc=True)
        frame["committer_date"] = pd.to_datetime(frame["committer_date"], utc=True)
        frame["is_merge"] = frame["is_merge"].astype("boolean")
        frame["is_bot"] = frame["is_bot"].astype("boolean")

    quality["output_records"] = len(frame)
    quality["excluded_counts"] = {
        "out_of_range": out_of_range,
        "missing_core": missing_core,
    }
    quality["field_missing_counts"] = missing
    downgrade_for_quality(
        quality,
        reason=f"{missing_core} 条 Commit 缺少 sha 或 committer_date，未进入范围统计",
        affected_records=missing_core,
    )
    return frame, quality


def clean_latest_commit(
    raw_items: list[Any], dataset: dict[str, Any]
) -> tuple[pd.Timestamp | None, dict[str, Any]]:
    """Extract the independent selected-branch latest Commit timestamp."""

    quality = quality_record(
        dataset["completeness"], dataset.get("limitation_note"), len(raw_items)
    )
    if dataset["completeness"] == "unavailable":
        return None, quality
    if not raw_items:
        quality["output_records"] = 0
        return None, quality

    value = parse_optional_timestamp(
        nested_value(raw_items[0], ("commit", "committer", "date"))
    )
    if pd.isna(value):
        quality["field_missing_counts"] = {"committer_date": 1}
        downgrade_for_quality(
            quality,
            reason="分支最新 Commit 缺少可解析的 committer_date",
            affected_records=1,
        )
        return None, quality
    quality["output_records"] = 1
    return value, quality
