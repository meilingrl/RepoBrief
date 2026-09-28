"""adapters.rendering.markdown: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from repobrief.domain.schemas import STATUS_LABELS


def markdown_escape(value: Any) -> str:
    """Escape dynamic text used in Markdown table cells."""

    text = str(value).replace("\n", " ")
    return re.sub(r"([\\`*_[\]{}()<>#+!|\-])", r"\\\1", text)


def status_suffix(value: dict[str, Any]) -> str:
    """Render a metric status and its limitation next to affected values."""

    status = value["status"]
    if status == "complete":
        return ""
    label = STATUS_LABELS[status]
    note = value.get("note")
    return f"（{label}：{markdown_escape(note)}）" if note else f"（{label}）"


def scalar_metric_text(
    value: dict[str, Any], *, percent: bool = False, decimals: int = 1
) -> str:
    """Distinguish numeric zero, unavailable, partial, and not-applicable values."""

    status = value["status"]
    raw_value = value["value"]
    if status == "unavailable":
        note = value.get("note")
        return f"不可用（{markdown_escape(note)}）" if note else "不可用"
    if status == "not_applicable":
        return "不适用"
    if raw_value is None:
        if status == "partial":
            return f"已获取数据中无可用值{status_suffix(value)}"
        return "不适用"
    rendered = f"{raw_value * 100:.{decimals}f}%" if percent else str(raw_value)
    return f"{rendered}{status_suffix(value)}"


def relative_markdown_link(target: Path, report_dir: Path) -> str:
    """Return a portable relative Markdown link without exposing absolute paths."""

    return Path(os.path.relpath(target, start=report_dir)).as_posix()


def distribution_table(
    wrapper: dict[str, Any], *, key_name: str, label_heading: str
) -> list[str]:
    """Render a metrics distribution without recalculating any values."""

    if wrapper["status"] == "unavailable":
        return [scalar_metric_text(wrapper)]
    lines = [f"| {label_heading} | 数量 | 占比 |", "|---|---:|---:|"]
    for item in wrapper["value"]:
        share = item.get("share")
        share_text = "不适用" if share is None else f"{share * 100:.1f}%"
        lines.append(
            f"| {markdown_escape(item[key_name])} | {item['count']} | {share_text} |"
        )
    if wrapper["status"] == "partial":
        lines.append("")
        lines.append(f"> 本表为部分数据。{markdown_escape(wrapper.get('note') or '')}")
    return lines


def build_report(
    metrics: dict[str, Any],
    metadata: dict[str, Any],
    chart_artifacts: dict[str, Any],
    *,
    processed_final: Path,
    output_final: Path,
) -> str:
    """Render the fixed Chinese factual report from metrics and metadata."""

    commits = metrics["commits"]
    issues = metrics["issues"]
    releases = metrics["releases"]
    lines = [
        f"# RepoBrief 事实报告：{markdown_escape(metrics['repository'])}",
        "",
        "> Show the facts. Leave the judgment to you. / 呈现事实，把判断留给你。",
        "",
        "本报告整理 GitHub API 返回的客观记录，不提供项目评分、健康判断或采用建议。",
        "",
        "## 1. 分析范围",
        "",
        "| 项目 | 值 |",
        "|---|---|",
        f"| 仓库 | `{markdown_escape(metrics['repository'])}` |",
        f"| 分支 | `{markdown_escape(metrics['branch'])}` |",
        f"| UTC 请求范围 | `[{metrics['requested_from']}, {metrics['requested_to_exclusive']})` |",
        f"| 原始采集时间 | `{metrics['collected_at']}` |",
        f"| 数据来源 | `{markdown_escape(metrics['data_source'])}` |",
        f"| 分析时间 | `{metadata['created_at']}` |",
        "",
        "## 2. 数据完整性摘要",
        "",
        "| 数据集 | 状态 | 原始记录 | 输出记录 | 实际时间覆盖 | 原因或限制 |",
        "|---|---|---:|---:|---|---|",
    ]
    dataset_labels = {
        "repository": "仓库信息",
        "latest_commit": "分支最新 Commit",
        "commits": "范围内 Commit",
        "open_issues": "当前 Open Issue",
        "closed_issues": "范围内 Closed Issue",
        "releases": "范围内 GitHub Release",
    }
    for name, label in dataset_labels.items():
        quality = metadata["datasets"][name]
        coverage_from = quality.get("actual_from") or "—"
        coverage_to = quality.get("actual_to") or "—"
        coverage = f"`{coverage_from}` → `{coverage_to}`"
        notes = "; ".join(quality.get("limitation_notes", [])) or "—"
        lines.append(
            "| "
            f"{label} | {STATUS_LABELS[quality['effective_completeness']]} | "
            f"{quality['raw_records']} | {quality['output_records']} | {coverage} | "
            f"{markdown_escape(notes)} |"
        )

    busiest = commits["busiest_months"]
    if busiest["status"] == "unavailable":
        busiest_text = scalar_metric_text(busiest)
    elif busiest["value"]:
        busiest_text = "、".join(busiest["value"]) + status_suffix(busiest)
    else:
        busiest_text = "无（分析期内提交记录为 0）" + status_suffix(busiest)

    lines.extend(
        [
            "",
            "## 3. Commit 事实",
            "",
            f"- 分析范围内 Commit：{scalar_metric_text(commits['total'])}",
            f"- 有提交记录的月份：{scalar_metric_text(commits['active_months'])}",
            f"- 提交记录最多的月份：{busiest_text}",
            f"- 分析期内最近 Commit：{scalar_metric_text(commits['latest_in_range'])}",
            f"- 所选分支最新 Commit：{scalar_metric_text(metrics['latest_commit'])}",
            f"- Merge commit：{scalar_metric_text(commits['merge_count'])}；占比 {scalar_metric_text(commits['merge_share'], percent=True)}",
            f"- 按规则识别的机器人提交：{scalar_metric_text(commits['bot_count'])}；占比 {scalar_metric_text(commits['bot_share'], percent=True)}",
            "",
            "### 贡献者身份分布",
            "",
            *distribution_table(
                commits["contributors"],
                key_name="contributor_key",
                label_heading="贡献者身份键",
            ),
            "",
            "### 提交标题工作类型分布",
            "",
            *distribution_table(
                commits["work_types"], key_name="work_type", label_heading="工作类型"
            ),
            "",
            "工作类型来自提交标题启发式单标签分类，只描述分类结果，不代表工作量。",
            "",
            "## 4. Issue 事实",
            "",
            f"- 当前 Open Issue：{scalar_metric_text(issues['open_total'])}",
            f"- 请求范围内关闭的 Issue：{scalar_metric_text(issues['closed_total'])}",
            f"- 当前 Open Issue 年龄中位数：{scalar_metric_text(issues['open_age_median'])}",
            f"- 明确为 0 条评论的 Open Issue：{scalar_metric_text(issues['open_no_comments'])}",
            f"- 评论数量不可用的 Open Issue：{scalar_metric_text(issues['open_unknown_comments'])}",
            "",
            "Open Issue 年龄以采集时间减去 `created_at` 计算；分组只表示时间长度。",
            "",
            "## 5. GitHub Releases 事实",
            "",
            f"- 非草稿 GitHub Release：{scalar_metric_text(releases['total'])}",
            f"- Stable：{scalar_metric_text(releases['stable_count'])}",
            f"- Pre-release：{scalar_metric_text(releases['prerelease_count'])}",
            f"- 最近 GitHub Release：{scalar_metric_text(releases['latest'])}",
            f"- 相邻发布间隔中位数：{scalar_metric_text(releases['interval_median'])}",
            "",
            "GitHub Releases 不一定覆盖项目通过其他渠道完成的全部发布。",
            "",
            "## 6. 图表",
            "",
        ]
    )
    chart_labels = {
        "commits_by_month": ("每月 Commit 记录", "commits_by_month.png"),
        "open_issue_age_distribution": (
            "当前 Open Issue 年龄分布",
            "open_issue_age_distribution.png",
        ),
    }
    for name, (label, filename) in chart_labels.items():
        artifact = chart_artifacts[name]
        lines.append(f"### {label}")
        lines.append("")
        if artifact["generated"]:
            lines.append(f"![{label}]({filename})")
            if artifact["status"] == "partial":
                lines.append("")
                lines.append("> 图中只包含已获取的部分数据；空白不代表真实零值。")
        else:
            lines.append(f"未生成：不可用（{markdown_escape(artifact['note'])}）。")
        lines.append("")

    lines.extend(
        [
            "## 7. CSV 与指标追溯",
            "",
            "| 产物 | 记录数 | SHA-256 |",
            "|---|---:|---|",
        ]
    )
    for name in ("commits", "open_issues", "closed_issues", "releases"):
        item = metadata["csv_files"][name]
        target = processed_final / item["path"]
        link = relative_markdown_link(target, output_final)
        lines.append(
            f"| [{item['path']}]({link}) | {item['rows']} | `{item['sha256']}` |"
        )
    metrics_item = metadata["metrics"]
    metrics_link = relative_markdown_link(
        processed_final / metrics_item["path"], output_final
    )
    metadata_link = relative_markdown_link(
        processed_final / "analysis-metadata.json", output_final
    )
    lines.extend(
        [
            f"| [metrics.json]({metrics_link}) | — | `{metrics_item['sha256']}` |",
            f"| [analysis-metadata.json]({metadata_link}) | — | 见文件内输入与产物哈希 |",
            "",
            "## 8. 数据限制与解释边界",
            "",
            "- Commit 数量不等于工作量、代码质量或项目价值。",
            "- Issue 数量、年龄和评论数不等于维护质量或响应速度。",
            "- 机器人识别依赖 GitHub actor 类型和 `[bot]` 登录名，未知身份不会被猜测为机器人。",
            "- 贡献者身份键用于保守分组，不等于真实人数。",
            "- GitHub API、分页上限、限流、字段缺失和仓库工作流都可能影响可见记录。",
            "- “部分数据”与“不可用”都不等于 0；只有完整数据中的 0 才表示确认的零记录。",
            "",
        ]
    )
    return "\n".join(lines)
