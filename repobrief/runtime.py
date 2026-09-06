"""Composition root: wire local adapters to application ports.

Only entry adapters use this module. Credentials stay in the client.
"""

from pathlib import Path

from repobrief.adapters.analysis import analyze_selection
from repobrief.adapters.github.client import GitHubClient
from repobrief.adapters.github.collection import collect_repository
from repobrief.adapters.github.ports import GitHubTransport
from repobrief.adapters.storage.analysis import read_json
from repobrief.application.models import DatasetSummary, ReportRequest, ReportResult


class LocalBackend:
    def __init__(self, client: GitHubTransport) -> None:
        self.client = client

    def collect(self, request: ReportRequest) -> Path:
        return collect_repository(
            request.repository,
            requested_from=request.requested_from,
            requested_to_exclusive=request.requested_to_exclusive,
            branch_option=request.branch,
            max_pages=request.max_pages,
            refresh=request.refresh,
            data_dir=request.data_dir,
            client=self.client,
            independent_selection=True,
        )

    def analyze(self, request: ReportRequest, selection: Path) -> ReportResult:
        assert request.processed_dir is not None
        report = analyze_selection(
            selection,
            processed_dir=request.processed_dir,
            output_dir=request.output_dir,
        )
        processed = request.processed_dir / report.parent.relative_to(
            request.output_dir
        )
        metadata = read_json(processed / "analysis-metadata.json")
        return ReportResult(
            report_path=report,
            processed_dir=processed,
            selection_path=selection,
            status=metadata["status"],
            data_source=metadata["data_source"],
            collected_at=metadata["collected_at"],
            datasets=tuple(
                DatasetSummary(name, value["effective_completeness"])
                for name, value in metadata["datasets"].items()
            ),
        )


def local_backend(token: str | None = None) -> LocalBackend:
    return LocalBackend(GitHubClient(token))
