"""cli.collect: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from repobrief.adapters.github.client import GitHubClient
from repobrief.adapters.github.collection import collect_repository
from repobrief.adapters.github.config import DEFAULT_MAX_PAGES
from repobrief.domain.collection_rules import parse_repository, resolve_date_range
from repobrief.domain.errors import FatalCollectionError, InputError, LocalDataError


def build_parser() -> argparse.ArgumentParser:
    """Build the collection command-line parser."""

    parser = argparse.ArgumentParser(
        description="采集公开 GitHub 仓库的 Commit、Issue 和 Release 原始数据。"
    )
    parser.add_argument("repository", help="owner/repo 或标准 GitHub 仓库 URL")
    parser.add_argument("--from", dest="from_date", help="开始日期 YYYY-MM-DD")
    parser.add_argument("--to", dest="to_date", help="结束日期 YYYY-MM-DD（含当日）")
    parser.add_argument("--branch", help="要分析的分支；默认使用仓库默认分支")
    parser.add_argument(
        "--max-pages",
        type=positive_integer,
        default=DEFAULT_MAX_PAGES,
        help=f"每类数据最多页数（默认 {DEFAULT_MAX_PAGES}）",
    )
    parser.add_argument(
        "--refresh", action="store_true", help="忽略完整缓存并重新请求 GitHub"
    )
    parser.add_argument(
        "--data-dir", type=Path, default=Path("data"), help="数据根目录（默认 data）"
    )
    return parser


def positive_integer(value: str) -> int:
    """argparse type for positive integers."""

    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("必须是正整数") from error
    if number <= 0:
        raise argparse.ArgumentTypeError("必须是正整数")
    return number


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""

    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        requested_from, requested_to_exclusive = resolve_date_range(
            args.from_date, args.to_date
        )
        repository = parse_repository(args.repository)
    except InputError as error:
        parser.error(str(error))

    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print(
            "提示：未设置 GITHUB_TOKEN，将使用 GitHub 未认证请求限额。",
            file=sys.stderr,
        )
    client = GitHubClient(token)

    try:
        selection_path = collect_repository(
            repository,
            requested_from=requested_from,
            requested_to_exclusive=requested_to_exclusive,
            branch_option=args.branch,
            max_pages=args.max_pages,
            refresh=args.refresh,
            data_dir=args.data_dir,
            client=client,
        )
    except InputError as error:
        parser.error(str(error))
    except FatalCollectionError as error:
        print(f"采集前置检查失败：{error}", file=sys.stderr)
        return 3
    except LocalDataError as error:
        print(f"本地数据错误：{error}", file=sys.stderr)
        return 4

    print(selection_path)
    return 0
