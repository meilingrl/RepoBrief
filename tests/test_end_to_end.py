"""Offline raw JSON → CSV → metrics traceability tests."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

from repobrief.adapters.analysis import analyze_selection
from repobrief.adapters.github.collection import collect_repository
from repobrief.adapters.storage.analysis import read_json
from repobrief.domain.errors import AnalysisInputError, RequestFailure
from tests.http_fakes import QueueClient, api_result

START = datetime(2025, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 1, 1, tzinfo=timezone.utc)


class StepClock:
    """Deterministic increasing UTC timestamps."""

    def __init__(self) -> None:
        self.current = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        value = self.current
        self.current += timedelta(seconds=1)
        return value


def commit(
    sha: str,
    timestamp: str,
    *,
    message: str,
    parents: int = 1,
    actor: dict | None = None,
) -> dict:
    return {
        "sha": sha,
        "commit": {
            "message": message,
            "author": {
                "name": "Alice",
                "email": "alice@example.com",
                "date": timestamp,
            },
            "committer": {"date": timestamp},
        },
        "author": actor or {"login": "alice", "type": "User"},
        "committer": None,
        "parents": [{"sha": str(index)} for index in range(parents)],
    }


def collection_client() -> QueueClient:
    repository = {
        "id": 1,
        "full_name": "example/project",
        "private": False,
        "default_branch": "main",
    }
    latest = commit("latest", "2026-02-01T00:00:00Z", message="docs: after range")
    commits = [
        commit(
            "merge",
            "2025-02-01T00:00:00Z",
            message="feat: add endpoint",
            parents=2,
        ),
        commit(
            "bot",
            "2025-03-01T00:00:00Z",
            message="deps: bump library",
            actor={"login": "dependabot[bot]", "type": "Bot"},
        ),
        commit(
            "outside",
            "2024-12-31T23:59:59Z",
            message="fix: outside",
        ),
    ]
    open_issue = {
        "number": 1,
        "state": "open",
        "title": "Open fact",
        "created_at": "2025-12-01T12:00:00Z",
        "closed_at": None,
        "comments": 0,
        "user": {"login": "alice"},
        "html_url": "https://github.com/example/project/issues/1",
    }
    pull_request = {**open_issue, "number": 2, "pull_request": {"url": "x"}}
    closed_inside = {
        **open_issue,
        "number": 3,
        "state": "closed",
        "closed_at": "2025-05-01T00:00:00Z",
        "comments": 2,
    }
    closed_outside = {
        **closed_inside,
        "number": 4,
        "closed_at": "2024-12-01T00:00:00Z",
    }
    releases = [
        {
            "id": 1,
            "tag_name": "v1",
            "name": "One",
            "published_at": "2025-04-01T00:00:00Z",
            "draft": False,
            "prerelease": False,
        },
        {
            "id": 2,
            "tag_name": "v2rc",
            "name": "Two RC",
            "published_at": "2025-04-11T00:00:00Z",
            "draft": False,
            "prerelease": True,
        },
        {
            "id": 3,
            "tag_name": "draft",
            "name": "Draft",
            "published_at": "2025-04-12T00:00:00Z",
            "draft": True,
            "prerelease": False,
        },
    ]
    return QueueClient(
        [
            api_result(repository),
            api_result([latest]),
            api_result(commits),
            api_result([open_issue, pull_request]),
            api_result([closed_inside, closed_outside]),
            api_result(releases),
        ]
    )


def sparse_collection_client(commits: list[dict] | None = None) -> QueueClient:
    """Build a complete repository response with empty optional datasets."""

    commit_items = commits or []
    repository = {
        "id": 2,
        "full_name": "example/sparse",
        "private": False,
        "default_branch": "main",
    }
    return QueueClient(
        [
            api_result(repository),
            api_result(commit_items[:1]),
            api_result(commit_items),
            api_result([]),
            api_result([]),
            api_result([]),
        ]
    )


def collect_fixture(tmp_path: Path) -> Path:
    return collect_repository(
        "example/project",
        requested_from=START,
        requested_to_exclusive=END,
        branch_option=None,
        max_pages=100,
        refresh=True,
        data_dir=tmp_path / "data",
        client=collection_client(),
        now_func=StepClock(),
    )


def test_raw_snapshot_to_csv_and_metrics_is_traceable(tmp_path) -> None:
    selection = collect_fixture(tmp_path)

    processed_root = tmp_path / "data/processed"
    output_root = tmp_path / "output"
    report = analyze_selection(
        selection,
        processed_dir=processed_root,
        output_dir=output_root,
        now_func=StepClock(),
    )
    processed = processed_root / report.parent.relative_to(output_root)

    commits = pd.read_csv(processed / "commits.csv")
    open_issues = pd.read_csv(processed / "open_issues.csv")
    closed_issues = pd.read_csv(processed / "closed_issues.csv")
    releases = pd.read_csv(processed / "releases.csv")
    metrics = read_json(processed / "metrics.json")
    metadata = read_json(processed / "analysis-metadata.json")
    report_text = report.read_text(encoding="utf-8")

    assert list(commits["sha"]) == ["merge", "bot"]
    assert len(open_issues) == 1
    assert len(closed_issues) == 1
    assert list(releases["release_type"]) == ["stable", "prerelease"]
    assert metrics["commits"]["total"]["value"] == len(commits) == 2
    assert metrics["commits"]["merge_count"]["value"] == 1
    assert metrics["commits"]["bot_count"]["value"] == 1
    assert metrics["issues"]["open_total"]["value"] == len(open_issues) == 1
    assert metrics["issues"]["closed_total"]["value"] == len(closed_issues) == 1
    assert metrics["releases"]["total"]["value"] == len(releases) == 2
    assert metrics["latest_commit"]["value"] == "2026-02-01T00:00:00Z"
    assert metadata["datasets"]["commits"]["excluded_counts"]["out_of_range"] == 1
    assert metadata["datasets"]["open_issues"]["excluded_counts"]["pull_requests"] == 1
    assert metadata["datasets"]["releases"]["excluded_counts"]["drafts"] == 1
    assert metadata["status"] == "complete"
    assert len(metadata["csv_files"]["commits"]["sha256"]) == 64
    assert (
        (report.parent / "commits_by_month.png")
        .read_bytes()
        .startswith(b"\x89PNG\r\n\x1a\n")
    )
    assert (
        (report.parent / "open_issue_age_distribution.png")
        .read_bytes()
        .startswith(b"\x89PNG\r\n\x1a\n")
    )
    assert "# RepoBrief 事实报告：example/project" in report_text
    assert "## 2. 数据完整性摘要" in report_text
    assert "分析范围内 Commit：2" in report_text
    assert "当前 Open Issue：1" in report_text
    assert "非草稿 GitHub Release：2" in report_text
    assert "../../../../data/processed/" in report_text
    assert str(tmp_path) not in report_text
    assert metadata["artifacts"]["commits_by_month"]["generated"] is True


def test_raw_page_hash_mismatch_stops_analysis(tmp_path) -> None:
    selection = collect_fixture(tmp_path)
    selection_data = json.loads(selection.read_text())
    manifest_path = selection.parent / selection_data["manifest"]
    manifest = json.loads(manifest_path.read_text())
    commits_path = (
        manifest_path.parent / manifest["datasets"]["commits"]["files"][0]["path"]
    )
    commits_path.write_text("[]\n", encoding="utf-8")

    with pytest.raises(AnalysisInputError, match="哈希不匹配"):
        analyze_selection(
            selection,
            processed_dir=tmp_path / "data/processed",
            output_dir=tmp_path / "output",
            now_func=StepClock(),
        )


def test_selection_manifest_path_escape_is_rejected(tmp_path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    selection = raw / "latest.json"
    selection.write_text(
        json.dumps(
            {
                "selection_schema_version": 1,
                "selected_at": "2026-01-01T00:00:00Z",
                "data_source": "api",
                "manifest": "../outside.json",
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(AnalysisInputError, match="路径逃逸"):
        analyze_selection(
            selection,
            processed_dir=tmp_path / "processed",
            output_dir=tmp_path / "output",
        )


def test_unavailable_open_issues_produce_report_without_false_chart(tmp_path) -> None:
    client = collection_client()
    client.outcomes[3] = RequestFailure("forbidden", "Open Issue 请求不可用")
    selection = collect_repository(
        "example/project",
        requested_from=START,
        requested_to_exclusive=END,
        branch_option=None,
        max_pages=100,
        refresh=True,
        data_dir=tmp_path / "data",
        client=client,
        now_func=StepClock(),
    )

    processed_root = tmp_path / "data/processed"
    output_root = tmp_path / "output"
    report = analyze_selection(
        selection,
        processed_dir=processed_root,
        output_dir=output_root,
        now_func=StepClock(),
    )
    processed = processed_root / report.parent.relative_to(output_root)
    metadata = read_json(processed / "analysis-metadata.json")
    report_text = report.read_text(encoding="utf-8")

    assert "当前 Open Issue：不可用（Open Issue 请求不可用" in report_text
    assert "未生成：不可用（Open Issue 请求不可用" in report_text
    assert not (report.parent / "open_issue_age_distribution.png").exists()
    assert metadata["artifacts"]["open_issue_age_distribution"]["generated"] is False


def test_processed_and_output_roots_must_differ(tmp_path) -> None:
    selection = collect_fixture(tmp_path)

    with pytest.raises(AnalysisInputError, match="必须是不同目录"):
        analyze_selection(
            selection,
            processed_dir=tmp_path / "same",
            output_dir=tmp_path / "same",
        )


def test_complete_empty_repository_activity_still_generates_honest_report(
    tmp_path,
) -> None:
    selection = collect_repository(
        "example/sparse",
        requested_from=START,
        requested_to_exclusive=END,
        branch_option=None,
        max_pages=100,
        refresh=True,
        data_dir=tmp_path / "data",
        client=sparse_collection_client(),
        now_func=StepClock(),
    )

    report = analyze_selection(
        selection,
        processed_dir=tmp_path / "processed",
        output_dir=tmp_path / "output",
        now_func=StepClock(),
    )
    report_text = report.read_text(encoding="utf-8")

    assert "分析范围内 Commit：0" in report_text
    assert "当前 Open Issue：0" in report_text
    assert "请求范围内关闭的 Issue：0" in report_text
    assert "非草稿 GitHub Release：0" in report_text
    assert "分析期内最近 Commit：不适用" in report_text
    assert "相邻发布间隔中位数：不适用" in report_text
    assert (report.parent / "commits_by_month.png").exists()
    assert (report.parent / "open_issue_age_distribution.png").exists()


def test_only_bot_commits_still_generate_report(tmp_path) -> None:
    only_bot = commit(
        "bot-only",
        "2025-06-01T00:00:00Z",
        message="deps: automated update",
        actor={"login": "automation[bot]", "type": "Bot"},
    )
    selection = collect_repository(
        "example/sparse",
        requested_from=START,
        requested_to_exclusive=END,
        branch_option=None,
        max_pages=100,
        refresh=True,
        data_dir=tmp_path / "data",
        client=sparse_collection_client([only_bot]),
        now_func=StepClock(),
    )

    report = analyze_selection(
        selection,
        processed_dir=tmp_path / "processed",
        output_dir=tmp_path / "output",
        now_func=StepClock(),
    )
    report_text = report.read_text(encoding="utf-8")

    assert "分析范围内 Commit：1" in report_text
    assert "按规则识别的机器人提交：1；占比 100.0%" in report_text
    assert report.exists()
