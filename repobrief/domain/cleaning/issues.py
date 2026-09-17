"""domain.cleaning.issues: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

from typing import Any

import pandas as pd

from repobrief.domain.analysis_rules import (
    downgrade_for_quality,
    frame_with_columns,
    nested_value,
    normalized_string,
    parse_optional_timestamp,
    quality_record,
    valid_integer,
)
from repobrief.domain.schemas import ISSUE_COLUMNS, OPEN_ISSUE_COLUMNS


def issue_age_bucket(age_days: int | None) -> str:
    """Map an optional non-negative age to the frozen bucket labels."""

    if age_days is None or age_days < 0:
        return "unknown"
    if age_days < 30:
        return "0–29 days"
    if age_days < 90:
        return "30–89 days"
    if age_days < 180:
        return "90–179 days"
    if age_days < 365:
        return "180–364 days"
    return "365+ days"


def clean_issues(
    raw_items: list[Any],
    state: str,
    context: dict[str, Any],
    dataset: dict[str, Any],
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Clean Open or Closed Issue records and exclude Pull Requests."""

    if state not in {"open", "closed"}:
        raise ValueError("state must be open or closed")
    columns = OPEN_ISSUE_COLUMNS if state == "open" else ISSUE_COLUMNS
    quality = quality_record(
        dataset["completeness"], dataset.get("limitation_note"), len(raw_items)
    )
    if dataset["completeness"] == "unavailable":
        return frame_with_columns([], columns), quality

    rows: list[dict[str, Any]] = []
    missing: dict[str, int] = {}
    pull_requests = 0
    state_mismatch = 0
    out_of_range = 0
    missing_core = 0
    requested_from = pd.Timestamp(context["requested_from"])
    requested_to = pd.Timestamp(context["requested_to_exclusive"])
    collected_at = pd.Timestamp(context["collected_at"])

    for item in raw_items:
        if not isinstance(item, dict):
            missing_core += 1
            missing["record"] = missing.get("record", 0) + 1
            continue
        if "pull_request" in item:
            pull_requests += 1
            continue

        number = valid_integer(item.get("number"), allow_zero=False)
        item_state = item.get("state")
        if number is None:
            missing["number"] = missing.get("number", 0) + 1
            missing_core += 1
            continue
        if item_state != state:
            state_mismatch += 1
            continue

        created_at = parse_optional_timestamp(item.get("created_at"))
        closed_at = parse_optional_timestamp(item.get("closed_at"))
        if pd.isna(created_at):
            missing["created_at"] = missing.get("created_at", 0) + 1
            if state == "open":
                missing_core += 1
        if state == "closed" and pd.isna(closed_at):
            missing["closed_at"] = missing.get("closed_at", 0) + 1
            missing_core += 1
            continue
        if state == "closed" and (
            closed_at < requested_from or closed_at >= requested_to
        ):
            out_of_range += 1
            continue

        comments = valid_integer(item.get("comments"))
        if comments is None:
            missing["comments"] = missing.get("comments", 0) + 1

        row: dict[str, Any] = {
            "repository": context["repository"],
            "number": number,
            "title": normalized_string(item.get("title")),
            "state": state,
            "created_at": created_at,
            "closed_at": closed_at,
            "comments": comments if comments is not None else pd.NA,
            "author_login": normalized_string(nested_value(item, ("user", "login"))),
            "html_url": normalized_string(item.get("html_url")),
        }
        if state == "open":
            age_days: int | None = None
            if not pd.isna(created_at) and created_at <= collected_at:
                age_days = int((collected_at - created_at).total_seconds() // 86400)
            elif not pd.isna(created_at):
                missing["future_created_at"] = missing.get("future_created_at", 0) + 1
                missing_core += 1
            row["age_days"] = age_days if age_days is not None else pd.NA
            row["age_bucket"] = issue_age_bucket(age_days)
        rows.append(row)

    frame = frame_with_columns(rows, columns)
    if not frame.empty:
        frame["number"] = frame["number"].astype("Int64")
        frame["comments"] = frame["comments"].astype("Int64")
        frame["created_at"] = pd.to_datetime(frame["created_at"], utc=True)
        frame["closed_at"] = pd.to_datetime(frame["closed_at"], utc=True)
        if state == "open":
            frame["age_days"] = frame["age_days"].astype("Int64")

    quality["output_records"] = len(frame)
    quality["excluded_counts"] = {
        "pull_requests": pull_requests,
        "state_mismatch": state_mismatch,
        "out_of_range": out_of_range,
        "missing_core": missing_core,
    }
    quality["field_missing_counts"] = missing
    downgrade_for_quality(
        quality,
        reason=(
            f"{missing_core} 条 {state} Issue 存在核心字段缺失或异常，"
            "相关范围或年龄不可完整确认"
        ),
        affected_records=missing_core,
    )
    downgrade_for_quality(
        quality,
        reason=f"{state_mismatch} 条记录的 state 与请求集合不一致，已排除",
        affected_records=state_mismatch,
    )
    return frame, quality
