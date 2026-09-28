"""Run the loopback FastAPI sidecar owned by the Tauri desktop shell."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
from collections.abc import Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event, Thread

import uvicorn

from repobrief.api.app import create_api_app
from repobrief.desktop_runtime import build_desktop_runtime

_DEFAULT_ORIGIN = "tauri://localhost"


def _positive_pid(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            "parent PID must be a positive integer"
        ) from error
    if parsed <= 1:
        raise argparse.ArgumentTypeError("parent PID must be greater than one")
    return parsed


def _watch_parent(
    parent_pid: int,
    server: uvicorn.Server,
    stop_requested: Event,
) -> None:
    """Request a normal server exit if its desktop owner disappears."""

    while not stop_requested.wait(0.25):
        if os.getppid() != parent_pid:
            server.should_exit = True
            return


def run_sidecar(
    workspace_root: Path,
    allowed_origins: Sequence[str],
    parent_pid: int | None = None,
) -> None:
    """Bind a private loopback listener and serve until Tauri stops the process."""

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(socket.SOMAXCONN)
    port = listener.getsockname()[1]
    session_token = secrets.token_urlsafe(32)
    runtime = build_desktop_runtime(workspace_root)
    server: uvicorn.Server | None = None
    parent_watch_stop = Event()
    parent_watcher: Thread | None = None

    @asynccontextmanager
    async def lifespan(_app: object):
        runtime.start()
        print(
            json.dumps(
                {
                    "event": "ready",
                    "host": "127.0.0.1",
                    "port": port,
                    "session_token": session_token,
                },
                separators=(",", ":"),
            ),
            flush=True,
        )
        try:
            yield
        finally:
            runtime.close()

    app = create_api_app(
        task_service=runtime.task_service,
        snapshot_service=runtime.snapshot_service,
        session_token=session_token,
        allowed_origins=allowed_origins,
        lifespan=lifespan,
        request_shutdown=lambda: setattr(server, "should_exit", True),
    )
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            fd=listener.fileno(),
            log_config=None,
            access_log=False,
            server_header=False,
            date_header=False,
        )
    )
    if parent_pid is not None:
        parent_watcher = Thread(
            target=_watch_parent,
            args=(parent_pid, server, parent_watch_stop),
            daemon=True,
            name="repobrief-sidecar-parent-watch",
        )
        parent_watcher.start()
    try:
        server.run()
    finally:
        parent_watch_stop.set()
        if parent_watcher is not None:
            parent_watcher.join(timeout=1)
        runtime.close()
        listener.close()


def main(arguments: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the RepoBrief desktop sidecar")
    parser.add_argument("--workspace-root", required=True, type=Path)
    parser.add_argument("--allowed-origin", action="append", default=[])
    parser.add_argument("--parent-pid", type=_positive_pid)
    parsed = parser.parse_args(arguments)
    origins = tuple(parsed.allowed_origin) or (_DEFAULT_ORIGIN,)
    run_sidecar(parsed.workspace_root, origins, parent_pid=parsed.parent_pid)


if __name__ == "__main__":
    main()
