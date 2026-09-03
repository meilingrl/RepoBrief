"""Run the existing collection and offline analysis pipeline in one command."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import analyze
import collect


def progress(message: str) -> None:
    """Keep human-readable progress separate from the report-path stdout."""

    print(message, file=sys.stderr, flush=True)


def main(argv: list[str] | None = None) -> int:
    """Reuse existing input, collection, analysis, and status implementations."""

    parser = collect.build_parser()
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
        start, end = collect.resolve_date_range(args.from_date, args.to_date)
        repository = collect.parse_repository(args.repository)
        if args.branch is not None and not args.branch.strip():
            raise collect.InputError("分支名称不能为空")
        processed_dir = (args.processed_dir or args.data_dir / "processed").resolve()
        output_dir = args.output_dir.resolve()
        if processed_dir == output_dir:
            raise collect.InputError("处理后数据目录和报告目录必须不同")
    except collect.InputError as error:
        parser.error(str(error))

    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        progress("提示：未设置 GITHUB_TOKEN，使用 GitHub 未认证请求限额。")
    try:
        progress(f"[1/3] 采集或复用完整缓存：{repository}")
        selection = collect.collect_repository(
            repository,
            requested_from=start,
            requested_to_exclusive=end,
            branch_option=args.branch,
            max_pages=args.max_pages,
            refresh=args.refresh,
            data_dir=args.data_dir,
            client=collect.GitHubClient(token),
            independent_selection=True,
        )
        progress(f"本次快照选择文件：{selection}")
        progress("[2/3] 校验原始数据，离线生成 CSV、指标、图表和报告")
        report = analyze.analyze_selection(
            selection, processed_dir=processed_dir, output_dir=output_dir
        )
        processed = processed_dir / report.parent.relative_to(output_dir)
        metadata = analyze.read_json(processed / "analysis-metadata.json")
        progress(
            f"[3/3] 报告已生成；整体状态：{analyze.STATUS_LABELS[metadata['status']]}"
        )
        progress(
            f"数据来源：{metadata['data_source']}；原始采集时间：{metadata['collected_at']}"
        )
        for name, quality in metadata["datasets"].items():
            state = analyze.STATUS_LABELS[quality["effective_completeness"]]
            progress(f"  {name}: {state}")
        progress(f"处理后数据：{processed}")
        progress(f"图表和报告：{report.parent}")
    except collect.InputError as error:
        parser.error(str(error))
    except collect.FatalCollectionError as error:
        progress(f"采集前置检查失败：{error}")
        return 3
    except (collect.LocalDataError, analyze.AnalysisInputError, OSError) as error:
        progress(f"本地数据错误：{error}")
        return 4
    except KeyboardInterrupt:
        progress("已中断；尚未完成的采集或报告不作为成功产物。")
        return 130
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
