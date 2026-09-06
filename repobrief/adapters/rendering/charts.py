"""adapters.rendering.charts: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import matplotlib

from repobrief.adapters.storage.analysis import sha256_file
from repobrief.domain.errors import AnalysisInputError

matplotlib.use("Agg")

import matplotlib.pyplot as plt


def chart_style() -> None:
    """Configure neutral chart defaults with common Chinese font fallbacks."""

    plt.rcParams.update(
        {
            "font.sans-serif": [
                "PingFang SC",
                "Arial Unicode MS",
                "Microsoft YaHei",
                "Noto Sans CJK SC",
                "DejaVu Sans",
            ],
            "axes.unicode_minus": False,
            "figure.dpi": 120,
            "savefig.dpi": 160,
        }
    )


def save_bar_chart(
    path: Path,
    *,
    labels: list[str],
    values: list[int | None],
    title: str,
    x_label: str,
    y_label: str,
    partial: bool,
) -> None:
    """Save a simple bar chart, leaving unknown values visibly blank."""

    chart_style()
    figure, axes = plt.subplots(figsize=(10, 5.5))
    plot_values = [float("nan") if value is None else value for value in values]
    axes.bar(labels, plot_values, color="#4472C4", width=0.72)
    axes.set_title(f"{title}（部分数据）" if partial else title)
    axes.set_xlabel(x_label)
    axes.set_ylabel(y_label)
    axes.grid(axis="y", linestyle="--", alpha=0.3)
    rotation = 45 if len(labels) > 8 else 20 if len(labels) > 4 else 0
    axes.tick_params(axis="x", rotation=rotation)
    if rotation:
        axes.set_xlabel(x_label, labelpad=14)
        for tick_label in axes.get_xticklabels():
            tick_label.set_horizontalalignment("right")
            tick_label.set_rotation_mode("anchor")
    axes.set_ylim(bottom=0)
    known_values = [value for value in values if value is not None]
    if known_values and max(known_values) == 0:
        axes.set_ylim(0, 1)
        if not partial:
            axes.text(
                0.5,
                0.5,
                "该范围内记录数为 0",
                transform=axes.transAxes,
                ha="center",
                va="center",
                fontsize=11,
            )
    if partial and any(value is None for value in values):
        axes.text(
            0.99,
            0.97,
            "空白月份表示未确认，不代表 0",
            transform=axes.transAxes,
            ha="right",
            va="top",
            fontsize=9,
        )
    figure.tight_layout()
    try:
        figure.savefig(path, format="png")
    except OSError as error:
        raise AnalysisInputError(f"无法生成图表：{path}") from error
    finally:
        plt.close(figure)


def generate_charts(metrics: dict[str, Any], output_path: Path) -> dict[str, Any]:
    """Generate the two frozen MVP charts only from the shared metrics object."""

    output_path.mkdir(parents=True, exist_ok=True)
    artifacts: dict[str, Any] = {}
    chart_specs = [
        (
            "commits_by_month",
            "commits_by_month.png",
            metrics["commits"]["monthly"],
            "month",
            "count",
            "每月 Commit 记录数",
            "月份（UTC）",
            "Commit 记录数",
        ),
        (
            "open_issue_age_distribution",
            "open_issue_age_distribution.png",
            metrics["issues"]["open_age_distribution"],
            "bucket",
            "count",
            "当前 Open Issue 年龄分布",
            "年龄分组",
            "Open Issue 记录数",
        ),
    ]
    for (
        name,
        filename,
        metric_value,
        label_key,
        value_key,
        title,
        x_label,
        y_label,
    ) in chart_specs:
        status = metric_value["status"]
        path = output_path / filename
        if status == "unavailable":
            artifacts[name] = {
                "path": None,
                "generated": False,
                "status": status,
                "note": metric_value.get("note") or "必需数据不可用",
            }
            continue
        points = metric_value["value"]
        save_bar_chart(
            path,
            labels=[str(point[label_key]) for point in points],
            values=[point[value_key] for point in points],
            title=title,
            x_label=x_label,
            y_label=y_label,
            partial=status == "partial",
        )
        artifacts[name] = {
            "path": filename,
            "generated": True,
            "status": status,
            "sha256": sha256_file(path),
        }
    return artifacts
