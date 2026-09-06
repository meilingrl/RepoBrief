"""domain.metrics.common: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import pandas as pd


def metric(
    value: Any,
    status: str,
    *,
    unit: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """Build one JSON-serializable metric value."""

    result = {"value": value, "status": status}
    if unit is not None:
        result["unit"] = unit
    if note:
        result["note"] = note
    return result


def status_note(quality: dict[str, Any]) -> str | None:
    """Join effective quality limitations for a metric note."""

    notes = list(quality.get("limitation_notes", []))
    if quality.get("effective_completeness") != "complete" and (
        "actual_from" in quality or "actual_to" in quality
    ):
        actual_from = quality.get("actual_from")
        actual_to = quality.get("actual_to")
        if actual_from or actual_to:
            notes.append(
                f"已获取记录的实际时间覆盖：{actual_from or '未知'} 至 {actual_to or '未知'}"
            )
        else:
            notes.append("未确认实际时间覆盖")
    return "; ".join(notes) if notes else None


def metric_status(quality: dict[str, Any]) -> str:
    """Return the dataset status used by its metrics."""

    return str(quality["effective_completeness"])


def adjusted_metric_status(base_status: str, affected_records: int) -> str:
    """Downgrade only a metric when a non-dataset field is missing."""

    if affected_records > 0 and base_status == "complete":
        return "partial"
    return base_status


def month_keys(start: datetime, end_exclusive: datetime) -> list[str]:
    """Return all UTC calendar month keys touched by a half-open date range."""

    cursor = date(start.year, start.month, 1)
    last_included = (end_exclusive - pd.Timedelta(microseconds=1)).date()
    last_month = date(last_included.year, last_included.month, 1)
    result: list[str] = []
    while cursor <= last_month:
        result.append(cursor.strftime("%Y-%m"))
        if cursor.month == 12:
            cursor = date(cursor.year + 1, 1, 1)
        else:
            cursor = date(cursor.year, cursor.month + 1, 1)
    return result


def share_metric(count: int, total: int, base_status: str, note: str | None) -> dict:
    """Build an honest share, distinguishing complete zero from partial zero."""

    if total == 0:
        status = "not_applicable" if base_status == "complete" else base_status
        return metric(None, status, unit="ratio", note=note)
    return metric(round(count / total, 6), base_status, unit="ratio", note=note)
