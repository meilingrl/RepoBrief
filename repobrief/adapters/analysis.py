"""adapters.analysis: focused implementation extracted from the verified pipeline."""

from __future__ import annotations

import os
import secrets
import shutil
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from repobrief.adapters.rendering.charts import generate_charts
from repobrief.adapters.rendering.markdown import build_report
from repobrief.adapters.storage.analysis import (
    atomic_write_json,
    atomic_write_text,
    load_analysis_input,
    repository_directory,
    sha256_file,
    unique_analysis_id,
    write_dataframe,
)
from repobrief.adapters.storage.raw import manifest_file_hashes
from repobrief.application.analysis import prepare_analysis
from repobrief.domain.analysis_rules import (
    format_utc,
    overall_status,
    utc_now,
)
from repobrief.domain.errors import AnalysisInputError
from repobrief.domain.schemas import ANALYSIS_SCHEMA_VERSION, ANALYZER_VERSION


def analyze_selection(
    selection_path: Path,
    *,
    processed_dir: Path,
    output_dir: Path,
    now_func: Callable[[], datetime] = utc_now,
) -> Path:
    """Create all verified MVP artifacts and return the final report path."""

    context = load_analysis_input(selection_path)
    prepared = prepare_analysis(context)
    frames, qualities, metrics = prepared.frames, prepared.qualities, prepared.metrics
    started_at = now_func()
    if processed_dir.resolve() == output_dir.resolve():
        raise AnalysisInputError("--processed-dir 与 --output-dir 必须是不同目录")
    processed_parent = (
        processed_dir
        / repository_directory(context["repository"])
        / context["snapshot_id"]
    )
    output_parent = (
        output_dir
        / repository_directory(context["repository"])
        / context["snapshot_id"]
    )
    analysis_id = unique_analysis_id([processed_parent, output_parent], started_at)
    staging = processed_parent / f".tmp-{analysis_id}-{secrets.token_hex(3)}"
    output_staging = output_parent / f".tmp-{analysis_id}-{secrets.token_hex(3)}"
    try:
        staging.mkdir(parents=True, exist_ok=False)
        output_staging.mkdir(parents=True, exist_ok=False)
    except OSError as error:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise AnalysisInputError(f"无法创建分析目录：{staging}") from error

    csv_files: dict[str, Any] = {}
    for name, frame in frames.items():
        path = staging / f"{name}.csv"
        write_dataframe(path, frame)
        csv_files[name] = {
            "path": path.name,
            "rows": len(frame),
            "columns": list(frame.columns),
            "sha256": sha256_file(path),
        }

    metrics_path = staging / "metrics.json"
    atomic_write_json(metrics_path, metrics)
    metadata = {
        "analysis_schema_version": ANALYSIS_SCHEMA_VERSION,
        "analyzer_version": ANALYZER_VERSION,
        "analysis_id": analysis_id,
        "created_at": format_utc(started_at),
        "status": overall_status(qualities),
        "repository": context["repository"],
        "branch": context["branch"],
        "snapshot_id": context["snapshot_id"],
        "requested_from": format_utc(context["requested_from"]),
        "requested_to_exclusive": format_utc(context["requested_to_exclusive"]),
        "collected_at": format_utc(context["collected_at"]),
        "data_source": context["selection"]["data_source"],
        "raw_manifest_schema_version": context["manifest"]["manifest_schema_version"],
        "raw_hashes": manifest_file_hashes(context["manifest"]),
        "actual_budget": {"max_pages": context["manifest"]["max_pages"]},
        "triggered_limits": [
            {"dataset": name, "name": "max_pages"}
            for name, dataset in context["manifest"]["datasets"].items()
            if isinstance(dataset, dict)
            and dataset.get("stop_reason") == "max_pages_reached"
        ],
        "input": {
            "manifest": context["selection"]["manifest"],
            "manifest_sha256": context["manifest_sha256"],
            "selection_sha256": context["selection_sha256"],
        },
        "datasets": qualities,
        "csv_files": csv_files,
        "metrics": {
            "path": metrics_path.name,
            "sha256": sha256_file(metrics_path),
        },
    }
    chart_artifacts = generate_charts(metrics, output_staging)
    metadata["artifacts"] = {
        **chart_artifacts,
        "report": {"path": "report.md", "generated": True},
    }
    atomic_write_json(staging / "analysis-metadata.json", metadata)

    final_dir = processed_parent / analysis_id
    final_output_dir = output_parent / analysis_id
    report = build_report(
        metrics,
        metadata,
        chart_artifacts,
        processed_final=final_dir,
        output_final=final_output_dir,
    )
    atomic_write_text(output_staging / "report.md", report)

    try:
        os.replace(staging, final_dir)
        os.replace(output_staging, final_output_dir)
    except OSError as error:
        for temporary in (staging, output_staging):
            if temporary.exists():
                shutil.rmtree(temporary, ignore_errors=True)
        if final_dir.exists() and not final_output_dir.exists():
            shutil.rmtree(final_dir, ignore_errors=True)
        raise AnalysisInputError(f"无法完成分析目录：{final_dir}") from error
    return final_output_dir / "report.md"
