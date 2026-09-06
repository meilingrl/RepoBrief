"""Offline integration and error-contract tests for the one-command entry point."""

import json
from pathlib import Path

import pytest

import analyze
import collect
from repobrief import runtime
from repobrief.cli import run as repobrief
from tests.http_fakes import QueueClient, api_result
from tests.test_end_to_end import collection_client


def arguments(tmp_path: Path) -> list[str]:
    return [
        "example/project",
        "--from",
        "2025-01-01",
        "--to",
        "2025-12-31",
        "--data-dir",
        str(tmp_path / "data"),
        "--output-dir",
        str(tmp_path / "output"),
    ]


@pytest.mark.parametrize("scenario", ["complete", "partial", "unavailable", "missing"])
def test_one_command_generates_honest_report(tmp_path, monkeypatch, capsys, scenario):
    client = collection_client()
    argv = arguments(tmp_path)
    if scenario == "partial":
        client.outcomes[3]["headers"]["link"] = (
            '<https://api.github.com/repos/example/project/issues?page=2>; rel="next"'
        )
        argv += ["--max-pages", "1"]
    elif scenario == "unavailable":
        client.outcomes[3] = collect.RequestFailure("network_error", "模拟不可用")
    elif scenario == "missing":
        client.outcomes[2]["data"][0].pop("sha")
    received_tokens = []

    def make_client(token):
        received_tokens.append(token)
        return client

    monkeypatch.setattr(runtime, "GitHubClient", make_client)
    monkeypatch.setenv("GITHUB_TOKEN", "test-only-not-a-credential")
    assert repobrief.main(argv) == 0
    captured = capsys.readouterr()
    report = Path(captured.out.strip())
    assert len(captured.out.splitlines()) == 1
    assert report.is_file()
    assert "[1/3]" in captured.err and "[3/3]" in captured.err
    assert received_tokens == ["test-only-not-a-credential"]
    assert "test-only-not-a-credential" not in captured.out + captured.err
    assert not (tmp_path / "data/raw/latest.json").exists()
    selections = list((tmp_path / "data/raw").glob("selection-*.json"))
    assert len(selections) == 1
    assert analyze.load_analysis_input(selections[0])["repository"] == "example/project"
    processed = (
        tmp_path / "data/processed" / report.parent.relative_to(tmp_path / "output")
    )
    for name in ("commits", "open_issues", "closed_issues", "releases"):
        assert (processed / f"{name}.csv").is_file()
    metadata = analyze.read_json(processed / "analysis-metadata.json")
    assert metadata["status"] == ("complete" if scenario == "complete" else "partial")
    assert (report.parent / "commits_by_month.png").is_file()
    assert (report.parent / "open_issue_age_distribution.png").exists() == (
        scenario != "unavailable"
    )
    if scenario == "unavailable":
        assert "open_issues: 不可用" in captured.err


def test_changing_global_latest_cannot_redirect_this_run(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(runtime, "GitHubClient", lambda token: collection_client())
    original_analyze = analyze.analyze_selection

    def other_run_changes_latest(selection, **kwargs):
        collect.atomic_write_json(selection.parent / "latest.json", {"other_run": True})
        assert selection.name != "latest.json"
        return original_analyze(selection, **kwargs)

    monkeypatch.setattr(runtime, "analyze_selection", other_run_changes_latest)
    assert repobrief.main(arguments(tmp_path)) == 0
    report = Path(capsys.readouterr().out.strip())
    assert "事实报告：example/project" in report.read_text()
    assert json.loads((tmp_path / "data/raw/latest.json").read_text()) == {
        "other_run": True
    }


def test_cache_reuse_has_new_selection_and_preserves_first(
    tmp_path, monkeypatch, capsys
):
    first_client = collection_client()
    second_client = QueueClient([api_result(first_client.outcomes[0]["data"])])
    clients = iter([first_client, second_client])
    monkeypatch.setattr(runtime, "GitHubClient", lambda token: next(clients))
    assert repobrief.main(arguments(tmp_path)) == 0
    capsys.readouterr()
    first_selection = next((tmp_path / "data/raw").glob("selection-*.json"))
    original = first_selection.read_bytes()
    assert repobrief.main(arguments(tmp_path)) == 0
    captured = capsys.readouterr()
    assert "数据来源：cache" in captured.err
    assert len(second_client.calls) == 1
    assert first_selection.read_bytes() == original
    selections = list((tmp_path / "data/raw").glob("selection-*.json"))
    assert len(selections) == 2
    values = [collect.read_json(path) for path in selections]
    assert {value["data_source"] for value in values} == {"api", "cache"}
    assert len({value["manifest"] for value in values}) == 1


@pytest.mark.parametrize("invalid", ["repository", "date", "branch", "directories"])
def test_bad_input_fails_before_network(tmp_path, monkeypatch, invalid):
    def forbidden_client(token):
        pytest.fail("invalid input must not construct a network client")

    monkeypatch.setattr(runtime, "GitHubClient", forbidden_client)
    argv = arguments(tmp_path)
    if invalid == "repository":
        argv[0] = "owner/repo/issues"
    elif invalid == "date":
        argv += ["--from", "not-a-date"]
    elif invalid == "branch":
        argv += ["--branch", "  "]
    else:
        argv += ["--processed-dir", str(tmp_path / "output")]
    with pytest.raises(SystemExit) as error:
        repobrief.main(argv)
    assert error.value.code == 2


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (collect.FatalCollectionError("模拟私有仓库"), 3),
        (collect.LocalDataError("模拟磁盘故障"), 4),
        (KeyboardInterrupt(), 130),
    ],
)
def test_collection_failure_exit_codes(tmp_path, monkeypatch, capsys, failure, code):
    def failing_collection(*args, **kwargs):
        raise failure

    monkeypatch.setattr(runtime, "collect_repository", failing_collection)
    assert repobrief.main(arguments(tmp_path)) == code
    assert capsys.readouterr().out == ""


def test_analysis_failure_does_not_print_success_path(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(runtime, "GitHubClient", lambda token: collection_client())

    def failing_analysis(*args, **kwargs):
        raise analyze.AnalysisInputError("模拟原始页损坏")

    monkeypatch.setattr(runtime, "analyze_selection", failing_analysis)
    assert repobrief.main(arguments(tmp_path)) == 4
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "模拟原始页损坏" in captured.err
