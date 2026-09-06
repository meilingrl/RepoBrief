"""domain.collection_rules: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

from repobrief.domain.errors import FatalCollectionError, InputError

REPOSITORY_PART_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def utc_now() -> datetime:
    """Return the current aware UTC time."""

    return datetime.now(timezone.utc)


def format_utc(value: datetime) -> str:
    """Format an aware datetime as a second-precision UTC ISO string."""

    if value.tzinfo is None:
        raise ValueError("Cannot format a timezone-naive datetime")
    return (
        value.astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def parse_github_time(value: Any) -> datetime | None:
    """Parse a GitHub ISO timestamp; return None for missing or invalid values."""

    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def parse_repository(value: str) -> str:
    """Validate a repository input and return its owner/repo form."""

    candidate = value.strip()
    if not candidate:
        raise InputError("仓库输入不能为空")

    if "://" in candidate:
        parsed = urlparse(candidate)
        try:
            port = parsed.port
        except ValueError as error:
            raise InputError("GitHub URL 端口无效") from error

        if parsed.scheme != "https" or parsed.hostname != "github.com":
            raise InputError("只接受 https://github.com/owner/repo 仓库 URL")
        if parsed.username or parsed.password or port not in (None, 443):
            raise InputError("GitHub URL 不得包含认证信息或非标准端口")
        if parsed.query or parsed.fragment or parsed.params:
            raise InputError("GitHub 仓库 URL 不得包含查询参数或片段")

        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) != 2:
            raise InputError("GitHub URL 必须指向仓库主页，不能指向子页面")
        owner, repository = parts
        repository = repository.removesuffix(".git")
    else:
        parts = candidate.split("/")
        if len(parts) != 2:
            raise InputError("仓库必须使用 owner/repo 或标准 GitHub URL")
        owner, repository = parts

    for label, part in (("owner", owner), ("repo", repository)):
        if part in {"", ".", ".."} or not REPOSITORY_PART_RE.fullmatch(part):
            raise InputError(f"仓库 {label} 包含不支持的字符")

    return f"{owner}/{repository}"


def parse_date(value: str, label: str) -> date:
    """Parse one YYYY-MM-DD value with a user-facing error."""

    try:
        parsed = date.fromisoformat(value)
    except ValueError as error:
        raise InputError(f"{label}必须使用 YYYY-MM-DD 格式") from error
    if parsed.year < 1970 or parsed.year > 2099:
        raise InputError(f"{label}年份必须在 1970 至 2099 之间")
    return parsed


def subtract_calendar_months(value: date, months: int) -> date:
    """Move a date backward by calendar months, clamping to month end."""

    month_index = value.year * 12 + (value.month - 1) - months
    year, zero_based_month = divmod(month_index, 12)
    month = zero_based_month + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def resolve_date_range(
    from_value: str | None,
    to_value: str | None,
    *,
    today: date | None = None,
) -> tuple[datetime, datetime]:
    """Resolve CLI dates to the required half-open UTC interval."""

    current_date = today or utc_now().date()
    end_date = parse_date(to_value, "结束日期") if to_value else current_date
    start_date = (
        parse_date(from_value, "开始日期")
        if from_value
        else subtract_calendar_months(end_date, 12)
    )

    if start_date > end_date:
        raise InputError("开始日期不能晚于结束日期")
    if end_date == date(2099, 12, 31):
        raise InputError("结束日期必须早于 2099-12-31，以便构造结束边界")

    start = datetime.combine(start_date, datetime.min.time(), timezone.utc)
    end_exclusive = datetime.combine(
        end_date + timedelta(days=1), datetime.min.time(), timezone.utc
    )
    return start, end_exclusive


def validate_repository_metadata(
    payload: Any, requested_repository: str
) -> tuple[str, str]:
    """Enforce the public-repository scope and required metadata fields."""

    if not isinstance(payload, dict):
        raise FatalCollectionError("GitHub 仓库元数据不是 JSON 对象")
    if payload.get("private") is not False:
        raise FatalCollectionError("MVP 只允许公开仓库，已拒绝私有或未知可见性仓库")
    full_name = payload.get("full_name")
    default_branch = payload.get("default_branch")
    if not isinstance(full_name, str) or not isinstance(default_branch, str):
        raise FatalCollectionError("仓库元数据缺少 full_name 或 default_branch")
    try:
        canonical_repository = parse_repository(full_name)
    except InputError as error:
        raise FatalCollectionError("GitHub 返回了无法使用的规范仓库名") from error
    if not default_branch.strip():
        raise FatalCollectionError(
            f"仓库 {requested_repository} 没有可用的默认分支名称"
        )
    return canonical_repository, default_branch
