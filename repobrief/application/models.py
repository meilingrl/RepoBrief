"""Stable Python contracts for CLI, future HTTP, and desktop adapters.

Tokens never enter requests, results, or progress events; credentials belong
to the injected transport. These are application models, not HTTP schemas.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from repobrief.domain.collection_rules import parse_repository, resolve_date_range
from repobrief.domain.errors import InputError

Completeness = Literal["complete", "partial", "unavailable"]
Phase = Literal["collecting", "collected", "analyzing", "completed"]


@dataclass(frozen=True)
class ReportRequest:
    """Validated request; every caller gets the same precondition checks."""

    repository: str
    requested_from: datetime
    requested_to_exclusive: datetime
    data_dir: Path = Path("data")
    processed_dir: Path | None = None
    output_dir: Path = Path("output")
    branch: str | None = None
    max_pages: int = 100
    refresh: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "repository", parse_repository(self.repository))
        if self.branch is not None and not self.branch.strip():
            raise InputError("分支名称不能为空")
        if (
            isinstance(self.max_pages, bool)
            or not isinstance(self.max_pages, int)
            or self.max_pages <= 0
        ):
            raise InputError("分页上限必须是正整数")
        if any(
            value.tzinfo is None or value.utcoffset() is None
            for value in (self.requested_from, self.requested_to_exclusive)
        ):
            raise InputError("时间边界必须包含时区")
        if self.requested_from >= self.requested_to_exclusive:
            raise InputError("开始时间必须早于结束边界")
        data = self.data_dir.resolve()
        processed = (self.processed_dir or data / "processed").resolve()
        output = self.output_dir.resolve()
        if processed == output:
            raise InputError("处理后数据目录和报告目录必须不同")
        object.__setattr__(self, "data_dir", data)
        object.__setattr__(self, "processed_dir", processed)
        object.__setattr__(self, "output_dir", output)

    @classmethod
    def from_input(
        cls,
        repository: str,
        *,
        from_date: str | None = None,
        to_date: str | None = None,
        data_dir: Path = Path("data"),
        processed_dir: Path | None = None,
        output_dir: Path = Path("output"),
        branch: str | None = None,
        max_pages: int = 100,
        refresh: bool = False,
    ) -> ReportRequest:
        start, end = resolve_date_range(from_date, to_date)
        return cls(
            repository,
            start,
            end,
            data_dir=data_dir,
            processed_dir=processed_dir,
            output_dir=output_dir,
            branch=branch,
            max_pages=max_pages,
            refresh=refresh,
        )


@dataclass(frozen=True)
class DatasetSummary:
    name: str
    status: Completeness


@dataclass(frozen=True)
class ReportResult:
    report_path: Path
    processed_dir: Path
    selection_path: Path
    status: Completeness
    data_source: Literal["api", "cache"]
    collected_at: str
    datasets: tuple[DatasetSummary, ...]


@dataclass(frozen=True)
class ProgressEvent:
    """Structured stage notification, not a parsed terminal message."""

    phase: Phase
    repository: str
    selection_path: Path | None = None
