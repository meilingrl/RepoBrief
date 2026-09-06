"""Terminal adapter. Business decisions belong to the application service."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from repobrief import runtime
from repobrief.application.models import ProgressEvent, ReportRequest
from repobrief.application.report import ReportService
from repobrief.cli.collect import build_parser
from repobrief.domain.errors import (
    AnalysisInputError,
    FatalCollectionError,
    InputError,
    LocalDataError,
)
from repobrief.domain.schemas import STATUS_LABELS


def progress(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def show_progress(event: ProgressEvent) -> None:
    if event.phase == "collecting":
        progress(f"[1/3] 采集或复用完整缓存：{event.repository}")
    elif event.phase == "collected":
        progress(f"本次快照选择文件：{event.selection_path}")
    elif event.phase == "analyzing":
        progress("[2/3] 校验原始数据，离线生成 CSV、指标、图表和报告")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    parser.description = "一条命令采集公开 GitHub 仓库并生成 RepoBrief 事实报告。"
    parser.add_argument(
        "--processed-dir", type=Path, help="处理后数据目录（默认 <data-dir>/processed）"
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output"),
        help="报告目录（默认 output）",
    )
    args = parser.parse_args(argv)
    try:
        request = ReportRequest.from_input(
            args.repository,
            from_date=args.from_date,
            to_date=args.to_date,
            branch=args.branch,
            max_pages=args.max_pages,
            refresh=args.refresh,
            data_dir=args.data_dir,
            processed_dir=args.processed_dir,
            output_dir=args.output_dir,
        )
    except InputError as error:
        parser.error(str(error))
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        progress("提示：未设置 GITHUB_TOKEN，使用 GitHub 未认证请求限额。")
    try:
        result = ReportService(runtime.local_backend(token)).run(
            request, on_progress=show_progress
        )
        progress(f"[3/3] 报告已生成；整体状态：{STATUS_LABELS[result.status]}")
        progress(f"数据来源：{result.data_source}；原始采集时间：{result.collected_at}")
        for dataset in result.datasets:
            progress(f"  {dataset.name}: {STATUS_LABELS[dataset.status]}")
        progress(f"处理后数据：{result.processed_dir}")
        progress(f"图表和报告：{result.report_path.parent}")
    except InputError as error:
        parser.error(str(error))
    except FatalCollectionError as error:
        progress(f"采集前置检查失败：{error}")
        return 3
    except (LocalDataError, AnalysisInputError, OSError) as error:
        progress(f"本地数据错误：{error}")
        return 4
    except KeyboardInterrupt:
        progress("已中断；尚未完成的采集或报告不作为成功产物。")
        return 130
    print(result.report_path)
    return 0
