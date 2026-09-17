"""cli.analyze: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from repobrief.adapters.analysis import analyze_selection
from repobrief.domain.errors import AnalysisInputError


def build_parser() -> argparse.ArgumentParser:
    """Build the offline analysis and report CLI parser."""

    parser = argparse.ArgumentParser(
        description="验证 RepoBrief 原始快照，生成 CSV、指标、图表和事实报告。"
    )
    parser.add_argument(
        "--selection",
        type=Path,
        default=Path("data/raw/latest.json"),
        help="采集选择文件（默认 data/raw/latest.json）",
    )
    parser.add_argument(
        "--processed-dir",
        type=Path,
        default=Path("data/processed"),
        help="处理后数据根目录（默认 data/processed）",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output"),
        help="图表和报告根目录（默认 output）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""

    args = build_parser().parse_args(argv)
    try:
        report_path = analyze_selection(
            args.selection,
            processed_dir=args.processed_dir,
            output_dir=args.output_dir,
        )
    except AnalysisInputError as error:
        print(f"分析输入错误：{error}", file=sys.stderr)
        return 4
    print(report_path)
    return 0
