"""Durable application contracts for desktop task execution."""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID, uuid4

from repobrief.application.models import ReportRequest
from repobrief.domain.errors import InputError

TaskState = Literal[
    "validating",
    "running",
    "completed",
    "partial",
    "failed",
    "cancelled",
    "interrupted",
]
BudgetChoice = Literal["recommended", "reduced", "advanced"]
TaskPhase = Literal[
    "validating",
    "running",
    "collecting",
    "collected",
    "analyzing",
    "publishing",
    "completed",
    "partial",
    "failed",
    "cancelled",
    "interrupted",
]

TERMINAL_STATES = frozenset(
    {"completed", "partial", "failed", "cancelled", "interrupted"}
)
ALLOWED_TRANSITIONS = {
    "validating": {"running", "failed", "cancelled", "interrupted"},
    "running": {"completed", "partial", "failed", "cancelled", "interrupted"},
    "completed": set(),
    "partial": set(),
    "failed": set(),
    "cancelled": set(),
    "interrupted": set(),
}

MAX_PAGES = 100


class TaskTransitionError(Exception):
    """Raised when a task state transition is not allowed."""


def _utc(value: datetime, label: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise InputError(f"{label}必须包含时区")
    return value.astimezone(timezone.utc)


def _generated_id() -> str:
    return str(uuid4())


def _uuid4(value: str, label: str) -> str:
    if not isinstance(value, str):
        raise InputError(f"{label}必须是 canonical UUID4 字符串")
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError):
        raise InputError(f"{label}必须是 canonical UUID4 字符串") from None
    if parsed.version != 4 or str(parsed) != value:
        raise InputError(f"{label}必须是 canonical UUID4 字符串")
    return value


def add_calendar_months(value: datetime, months: int) -> datetime:
    """Move an aware datetime by calendar months, clamping only the day."""

    if value.tzinfo is None or value.utcoffset() is None:
        raise InputError("时间边界必须包含时区")
    month_index = value.year * 12 + value.month - 1 + months
    year, zero_based_month = divmod(month_index, 12)
    month = zero_based_month + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


@dataclass(frozen=True)
class TaskRequest:
    """Validated, path-independent input for one desktop task."""

    repository: str
    requested_from: datetime
    requested_to_exclusive: datetime
    budget_choice: BudgetChoice = "recommended"
    max_pages: int = MAX_PAGES
    branch: str | None = None

    def __post_init__(self) -> None:
        normalized_from = _utc(self.requested_from, "开始时间")
        normalized_to = _utc(self.requested_to_exclusive, "结束时间")
        report_request = ReportRequest(
            self.repository,
            normalized_from,
            normalized_to,
            branch=self.branch,
            max_pages=self.max_pages,
        )
        if self.budget_choice not in {"recommended", "reduced", "advanced"}:
            raise InputError("预算选项无效")
        if (
            isinstance(self.max_pages, bool)
            or not isinstance(self.max_pages, int)
            or self.max_pages <= 0
            or self.max_pages > MAX_PAGES
        ):
            raise InputError("分页上限必须是 1 至 100 的正整数")
        if normalized_to > add_calendar_months(normalized_from, 24):
            raise InputError("请求时间范围不能超过 24 个日历月")
        object.__setattr__(self, "repository", report_request.repository)
        object.__setattr__(self, "requested_from", normalized_from)
        object.__setattr__(self, "requested_to_exclusive", normalized_to)

    @classmethod
    def from_input(
        cls,
        repository: str,
        *,
        from_date: str | None = None,
        to_date: str | None = None,
        budget_choice: BudgetChoice = "recommended",
        max_pages: int = MAX_PAGES,
        branch: str | None = None,
    ) -> TaskRequest:
        report_request = ReportRequest.from_input(
            repository,
            from_date=from_date,
            to_date=to_date,
            branch=branch,
            max_pages=max_pages,
        )
        return cls(
            report_request.repository,
            report_request.requested_from,
            report_request.requested_to_exclusive,
            budget_choice=budget_choice,
            max_pages=report_request.max_pages,
            branch=report_request.branch,
        )


@dataclass(frozen=True)
class TaskRecord:
    request: TaskRequest
    state: TaskState = "validating"
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime | None = None
    id: str = field(default_factory=_generated_id)
    snapshot_id: str | None = None
    error: str | None = None

    def __post_init__(self) -> None:
        _uuid4(self.id, "任务 ID")
        if self.state not in ALLOWED_TRANSITIONS:
            raise InputError("任务状态无效")
        created_at = _utc(self.created_at, "创建时间")
        updated_at = _utc(self.updated_at or created_at, "更新时间")
        object.__setattr__(self, "created_at", created_at)
        object.__setattr__(self, "updated_at", updated_at)


@dataclass(frozen=True)
class TaskEvent:
    task_id: str
    phase: TaskPhase
    occurred_at: datetime
    id: str = field(default_factory=_generated_id)
    message: str | None = None
    cursor: int | None = None

    def __post_init__(self) -> None:
        if self.phase not in {
            "validating",
            "running",
            "collecting",
            "collected",
            "analyzing",
            "publishing",
            "completed",
            "partial",
            "failed",
            "cancelled",
            "interrupted",
        }:
            raise InputError("任务阶段无效")
        if self.cursor is not None and (
            isinstance(self.cursor, bool)
            or not isinstance(self.cursor, int)
            or self.cursor <= 0
        ):
            raise InputError("事件游标必须是正整数")
        object.__setattr__(self, "occurred_at", _utc(self.occurred_at, "事件时间"))


@dataclass(frozen=True)
class SnapshotRecord:
    task_id: str
    verified: bool
    created_at: datetime
    id: str = field(default_factory=_generated_id)

    def __post_init__(self) -> None:
        _uuid4(self.id, "快照 ID")
        object.__setattr__(self, "created_at", _utc(self.created_at, "快照创建时间"))


def transition_task(task: TaskRecord, target: TaskState, now: datetime) -> TaskRecord:
    """Return a new task record after an allowed state transition."""

    if target not in ALLOWED_TRANSITIONS:
        raise TaskTransitionError(f"未知任务状态: {target}")
    if target not in ALLOWED_TRANSITIONS[task.state]:
        raise TaskTransitionError(f"不允许从 {task.state} 转换到 {target}")
    return replace(task, state=target, updated_at=_utc(now, "状态更新时间"))
