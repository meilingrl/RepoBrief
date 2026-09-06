"""Application use cases are testable without HTTP, disk writes, or CLI."""

from dataclasses import FrozenInstanceError
from datetime import datetime, timezone

import pytest

from repobrief.application.models import DatasetSummary, ReportRequest, ReportResult
from repobrief.application.report import ReportService
from repobrief.domain.errors import InputError, LocalDataError


def request(tmp_path, **options):
    return ReportRequest.from_input(
        "example/project",
        from_date="2025-01-01",
        to_date="2025-12-31",
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "output",
        **options,
    )


class FakeBackend:
    def __init__(self, status="complete", failure=None):
        self.status = status
        self.failure = failure
        self.calls = []

    def collect(self, request):
        self.calls.append("collect")
        if self.failure == "collect":
            raise LocalDataError("collection failed")
        return request.data_dir / "raw/selection-fixed.json"

    def analyze(self, request, selection):
        self.calls.append("analyze")
        if self.failure == "analyze":
            raise LocalDataError("analysis failed")
        return ReportResult(
            request.output_dir / "report.md",
            request.processed_dir,
            selection,
            self.status,
            "api",
            "2026-01-01T00:00:00Z",
            (DatasetSummary("commits", self.status),),
        )


@pytest.mark.parametrize("status", ["complete", "partial", "unavailable"])
def test_report_service_returns_structured_result_and_events(tmp_path, capsys, status):
    backend = FakeBackend(status)
    events = []
    result = ReportService(backend).run(request(tmp_path), on_progress=events.append)
    assert result.status == status
    assert backend.calls == ["collect", "analyze"]
    assert [event.phase for event in events] == [
        "collecting",
        "collected",
        "analyzing",
        "completed",
    ]
    assert all(event.selection_path == result.selection_path for event in events[1:])
    captured = capsys.readouterr()
    assert not captured.out and not captured.err
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize("phase", ["collect", "analyze"])
def test_failure_propagates_without_completion_event(tmp_path, phase):
    backend = FakeBackend(failure=phase)
    events = []
    with pytest.raises(LocalDataError):
        ReportService(backend).run(request(tmp_path), on_progress=events.append)
    assert "completed" not in [event.phase for event in events]
    assert backend.calls == (
        ["collect"] if phase == "collect" else ["collect", "analyze"]
    )


def test_request_is_normalized_and_immutable(tmp_path):
    value = ReportRequest.from_input(
        "https://github.com/example/project.git", data_dir=tmp_path / "data"
    )
    assert value.repository == "example/project"
    assert value.processed_dir == tmp_path / "data/processed"
    with pytest.raises(FrozenInstanceError):
        value.repository = "other/project"


@pytest.mark.parametrize(
    "options",
    [{"max_pages": 0}, {"max_pages": True}, {"max_pages": -1}, {"branch": "  "}],
)
def test_request_rejects_invalid_options(tmp_path, options):
    with pytest.raises(InputError):
        request(tmp_path, **options)


def test_request_rejects_naive_times_and_overlapping_output_roots(tmp_path):
    with pytest.raises(InputError):
        ReportRequest(
            "example/project",
            datetime(2025, 1, 1, tzinfo=timezone.utc).replace(tzinfo=None),
            datetime(2026, 1, 1, tzinfo=timezone.utc).replace(tzinfo=None),
        )
    with pytest.raises(InputError):
        request(tmp_path, processed_dir=tmp_path / "output")
