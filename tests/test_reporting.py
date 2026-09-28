"""Chart and report presentation tests."""

from pathlib import Path

from repobrief.adapters.rendering.charts import generate_charts
from repobrief.adapters.rendering.markdown import (
    markdown_escape,
    relative_markdown_link,
    scalar_metric_text,
)


def chart_metrics(
    *, commit_status: str = "complete", issue_status: str = "complete"
) -> dict:
    """Build the small metrics subset consumed by chart generation."""

    commit_values = (
        []
        if commit_status == "unavailable"
        else [
            {"month": "2025-01", "count": 0},
            {
                "month": "2025-02",
                "count": None if commit_status == "partial" else 3,
            },
        ]
    )
    issue_values = (
        []
        if issue_status == "unavailable"
        else [
            {"bucket": "0–29 days", "count": 2},
            {"bucket": "30–89 days", "count": 0},
        ]
    )
    return {
        "commits": {
            "monthly": {
                "value": commit_values,
                "status": commit_status,
                "note": "分页达到上限" if commit_status != "complete" else None,
            }
        },
        "issues": {
            "open_age_distribution": {
                "value": issue_values,
                "status": issue_status,
                "note": "Open Issue 不可用" if issue_status == "unavailable" else None,
            }
        },
    }


def test_charts_are_pngs_generated_from_metric_values(tmp_path: Path) -> None:
    artifacts = generate_charts(chart_metrics(), tmp_path)

    assert artifacts["commits_by_month"]["generated"] is True
    assert artifacts["open_issue_age_distribution"]["generated"] is True
    for filename in (
        "commits_by_month.png",
        "open_issue_age_distribution.png",
    ):
        assert (tmp_path / filename).read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def test_partial_chart_does_not_turn_unknown_month_into_zero(tmp_path: Path) -> None:
    artifacts = generate_charts(chart_metrics(commit_status="partial"), tmp_path)

    assert artifacts["commits_by_month"]["status"] == "partial"
    assert artifacts["commits_by_month"]["generated"] is True


def test_unavailable_dataset_does_not_create_false_empty_chart(tmp_path: Path) -> None:
    artifacts = generate_charts(
        chart_metrics(commit_status="unavailable", issue_status="unavailable"),
        tmp_path,
    )

    assert artifacts["commits_by_month"]["generated"] is False
    assert artifacts["open_issue_age_distribution"]["generated"] is False
    assert not (tmp_path / "commits_by_month.png").exists()
    assert not (tmp_path / "open_issue_age_distribution.png").exists()


def test_metric_text_keeps_four_states_distinct() -> None:
    assert scalar_metric_text({"value": 0, "status": "complete"}) == "0"
    assert (
        scalar_metric_text({"value": 2, "status": "partial", "note": "只取得一页"})
        == "2（部分数据：只取得一页）"
    )
    assert (
        scalar_metric_text({"value": None, "status": "unavailable", "note": "请求失败"})
        == "不可用（请求失败）"
    )
    assert scalar_metric_text({"value": None, "status": "not_applicable"}) == "不适用"


def test_report_links_are_relative(tmp_path: Path) -> None:
    report_dir = tmp_path / "output/repo/snapshot/analysis"
    target = tmp_path / "data/processed/repo/snapshot/analysis/metrics.json"

    link = relative_markdown_link(target, report_dir)

    assert link == "../../../../data/processed/repo/snapshot/analysis/metrics.json"
    assert not link.startswith("/")


def test_dynamic_report_text_cannot_create_markdown_links() -> None:
    value = "[click](https://untrusted.example) | `code`"

    assert markdown_escape(value) == (
        r"\[click\]\(https://untrusted.example\) \| \`code\`"
    )
