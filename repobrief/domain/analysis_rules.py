"""domain.analysis_rules: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

import pandas as pd

from repobrief.domain.errors import AnalysisInputError
from repobrief.domain.schemas import CONVENTIONAL_COMMIT_RE, WORK_TYPE_RULES


def utc_now() -> datetime:
    """Return an aware UTC datetime."""

    return datetime.now(timezone.utc)


def format_utc(value: datetime | pd.Timestamp) -> str:
    """Format an aware datetime-like value as UTC ISO 8601."""

    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    if value.tzinfo is None:
        raise ValueError("Cannot format a timezone-naive datetime")
    return (
        value.astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def parse_required_time(value: Any, field: str) -> datetime:
    """Parse an aware ISO time required by a manifest."""

    if not isinstance(value, str):
        raise AnalysisInputError(f"采集清单缺少有效字段：{field}")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise AnalysisInputError(f"采集清单时间无法解析：{field}") from error
    if parsed.tzinfo is None:
        raise AnalysisInputError(f"采集清单时间没有时区：{field}")
    return parsed.astimezone(timezone.utc)


def parse_optional_timestamp(value: Any) -> pd.Timestamp | pd.NaT:
    """Parse one GitHub timestamp without treating numbers as nanoseconds."""

    if not isinstance(value, str) or not value.strip():
        return pd.NaT
    try:
        parsed = pd.to_datetime(value.strip(), utc=True, errors="raise")
    except (TypeError, ValueError, OverflowError):
        return pd.NaT
    if not isinstance(parsed, pd.Timestamp):
        return pd.NaT
    return parsed


def nested_value(item: Any, keys: tuple[str, ...]) -> Any:
    """Safely read a nested dictionary value."""

    current = item
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def normalized_string(value: Any) -> str | None:
    """Trim a string; return None for other or empty values."""

    if not isinstance(value, str):
        return None
    result = value.strip()
    return result or None


def normalized_identity_string(value: Any) -> str | None:
    """Normalize contributor name/email whitespace and case."""

    result = normalized_string(value)
    if result is None:
        return None
    return " ".join(result.split()).lower()


def valid_integer(value: Any, *, allow_zero: bool = True) -> int | None:
    """Accept API integers but never bool or numeric-looking strings."""

    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0 or (value == 0 and not allow_zero):
        return None
    return value


def message_subject(value: Any) -> str | None:
    """Return the trimmed first line of a Commit message."""

    message = normalized_string(value)
    if message is None:
        return None
    first_line = message.splitlines()[0].strip()
    return first_line or None


def classify_work_type(subject: Any) -> str:
    """Apply the frozen, single-label Commit message classification."""

    if not isinstance(subject, str) or not subject.strip():
        return "other"
    lowered = subject.strip().lower()
    conventional_match = CONVENTIONAL_COMMIT_RE.match(lowered)
    if conventional_match:
        conventional_type = conventional_match.group(1)
        for label, conventional_types, _ in WORK_TYPE_RULES:
            if conventional_type in conventional_types:
                return label

    for label, _, keywords in WORK_TYPE_RULES:
        for keyword in keywords:
            if re.search(rf"(?<!\w){re.escape(keyword)}(?!\w)", lowered):
                return label
    return "other"


def bot_classification(item: Any) -> tuple[bool, str | None]:
    """Return the conservative bot flag and auditable reasons."""

    reasons: list[str] = []
    for role in ("author", "committer"):
        actor = item.get(role) if isinstance(item, dict) else None
        if not isinstance(actor, dict):
            continue
        if actor.get("type") == "Bot":
            reasons.append(f"{role}.type")
        login = actor.get("login")
        if isinstance(login, str) and login.lower().endswith("[bot]"):
            reasons.append(f"{role}.login")
    unique_reasons = list(dict.fromkeys(reasons))
    return bool(unique_reasons), ";".join(unique_reasons) or None


def contributor_key(item: Any) -> str | None:
    """Build the frozen conservative Commit author identity key."""

    login = normalized_identity_string(nested_value(item, ("author", "login")))
    if login:
        return f"login:{login}"
    email = normalized_identity_string(
        nested_value(item, ("commit", "author", "email"))
    )
    if email:
        return f"email:{email}"
    name = normalized_identity_string(nested_value(item, ("commit", "author", "name")))
    if name:
        return f"name:{name}"
    return None


def quality_record(
    collection_status: str,
    collection_note: Any,
    raw_records: int,
) -> dict[str, Any]:
    """Create common analysis quality fields."""

    notes = []
    if isinstance(collection_note, str) and collection_note:
        notes.append(collection_note)
    return {
        "collection_completeness": collection_status,
        "effective_completeness": collection_status,
        "raw_records": raw_records,
        "output_records": 0,
        "excluded_counts": {},
        "field_missing_counts": {},
        "limitation_notes": notes,
    }


def downgrade_for_quality(
    quality: dict[str, Any], *, reason: str, affected_records: int
) -> None:
    """Downgrade a complete dataset when required fields are not trustworthy."""

    if affected_records <= 0:
        return
    if quality["effective_completeness"] == "complete":
        quality["effective_completeness"] = "partial"
    quality["limitation_notes"].append(reason)


def frame_with_columns(rows: list[dict[str, Any]], columns: list[str]) -> pd.DataFrame:
    """Build a DataFrame that always has the declared column order."""

    return pd.DataFrame(rows, columns=columns)


def overall_status(qualities: dict[str, dict[str, Any]]) -> str:
    """Reduce all effective dataset statuses into one analysis status."""

    statuses = {quality["effective_completeness"] for quality in qualities.values()}
    if statuses == {"complete"}:
        return "complete"
    return "partial"
