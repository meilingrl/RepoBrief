"""Process-level checks for the local desktop sidecar entrypoint."""

from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import time
import urllib.request
from pathlib import Path


def test_sidecar_announces_readiness_on_loopback_and_stops_cleanly(
    tmp_path: Path,
) -> None:
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "repobrief.desktop_sidecar",
            "--workspace-root",
            str(tmp_path / "workspace"),
        ],
        cwd=Path(__file__).resolve().parents[1],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        ready_stream, _, _ = select.select([process.stdout], [], [], 10)
        assert ready_stream, process.stderr.read() if process.stderr is not None else ""
        ready = json.loads(process.stdout.readline())
        assert ready["event"] == "ready"
        assert ready["host"] == "127.0.0.1"
        assert isinstance(ready["port"], int)
        assert len(ready["session_token"]) >= 24

        with urllib.request.urlopen(
            f"http://127.0.0.1:{ready['port']}/health", timeout=5
        ) as response:
            assert response.status == 200
            assert json.loads(response.read()) == {"status": "ready"}

        shutdown = urllib.request.Request(
            f"http://127.0.0.1:{ready['port']}/api/v1/shutdown",
            method="POST",
            headers={"X-RepoBrief-Session": ready["session_token"]},
        )
        with urllib.request.urlopen(shutdown, timeout=5) as response:
            assert response.status == 200
            assert json.loads(response.read()) == {"status": "stopping"}

        assert process.wait(timeout=10) == 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)


def test_sidecar_stops_when_its_owner_process_exits(tmp_path: Path) -> None:
    launcher = subprocess.Popen(
        [
            sys.executable,
            "-c",
            """\
import json
import os
import subprocess
import sys

child = subprocess.Popen(
    [
        sys.executable,
        '-m',
        'repobrief.desktop_sidecar',
        '--workspace-root',
        sys.argv[1],
        '--parent-pid',
        str(os.getpid()),
    ],
    cwd=sys.argv[2],
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    text=True,
)
assert child.stdout is not None
assert child.stderr is not None
ready_line = child.stdout.readline()
if not ready_line:
    raise SystemExit(child.stderr.read())
print(json.dumps({'pid': child.pid, 'ready': json.loads(ready_line)}), flush=True)
""",
            str(tmp_path / "workspace"),
            str(Path(__file__).resolve().parents[1]),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert launcher.stdout is not None
        assert launcher.stderr is not None
        ready_line = launcher.stdout.readline()
        assert ready_line, launcher.stderr.read()
        announced = json.loads(ready_line)
        child_pid = announced["pid"]
        assert announced["ready"]["event"] == "ready"
        assert launcher.wait(timeout=5) == 0

        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            raise AssertionError("sidecar survived after its owner exited")
    finally:
        if launcher.poll() is None:
            launcher.kill()
            launcher.wait(timeout=5)
