"""Frozen pre-refactor CSV/metric contract using public, synthetic fixtures.

Hashes were captured before relocation. Normalize platform line endings only;
PNG/report byte parity is a same-environment manual acceptance check because
Matplotlib output depends on the installed fonts and renderer versions.
"""

import hashlib
from datetime import datetime, timezone

from repobrief.adapters.analysis import analyze_selection
from repobrief.adapters.github.collection import collect_repository
from tests.test_end_to_end import END, START, StepClock, collection_client

EXPECTED = {
    "closed_issues.csv": "f997a74cfd6ffde819c214ff8d503b10ddfeddb3ef60c702b07183307ec37ceb",
    "commits.csv": "265a4df9a4374080ccf041cba4bbf8288f92674c05c593e96d050c31b4dbec9e",
    "metrics.json": "7ced64ecdff7bc788e87c23a36c6e5fefa8618c14d0e584ba709c9ec1104ec6c",
    "open_issues.csv": "e94f99bb3d06c551524dd702edb3902c596b442ba662bc9790013fcdfa1572ca",
    "releases.csv": "017ef78ec2e880b27d501ef7502e830aac38ce9819ae73c6453b1e5b42bb13ae",
}


def test_existing_csv_and_metrics_remain_unchanged(tmp_path):
    selection = collect_repository(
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
    processed = tmp_path / "processed"
    analyze_selection(
        selection,
        processed_dir=processed,
        output_dir=tmp_path / "output",
        now_func=lambda: datetime(2026, 1, 2, tzinfo=timezone.utc),
    )
    for name, expected in EXPECTED.items():
        matches = list(processed.rglob(name))
        assert len(matches) == 1
        assert (
            hashlib.sha256(matches[0].read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            == expected
        ), name
