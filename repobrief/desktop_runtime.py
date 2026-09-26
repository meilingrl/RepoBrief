"""Composition root for the local desktop sidecar."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from repobrief.adapters.desktop.sqlite_store import SqliteTaskStore
from repobrief.adapters.desktop.worker import DesktopWorker
from repobrief.adapters.desktop.workspace import DesktopWorkspace
from repobrief.application.desktop.snapshots import SnapshotService
from repobrief.application.desktop.tasks import TaskService
from repobrief.runtime import local_backend


class EnvironmentCredentialStore:
    """Keep the optional GitHub token in the sidecar process environment only."""

    def github_token(self) -> str | None:
        return os.environ.get("GITHUB_TOKEN")

    def token_configured(self) -> bool:
        return self.github_token() is not None


@dataclass
class DesktopRuntime:
    """Own desktop resources that must start and stop together."""

    task_service: TaskService
    snapshot_service: SnapshotService
    workspace: DesktopWorkspace
    _started: bool = False
    _closed: bool = False

    def start(self) -> None:
        if self._closed:
            raise RuntimeError("desktop runtime is closed")
        if not self._started:
            self.task_service.recover_startup()
            self._started = True

    def close(self) -> None:
        if self._closed:
            return
        try:
            self.task_service.shutdown()
        finally:
            self.workspace.close()
            self._closed = True


def build_desktop_runtime(workspace_root: Path) -> DesktopRuntime:
    """Build the desktop composition without exposing adapters to HTTP routes."""

    workspace = DesktopWorkspace(workspace_root)
    credentials = EnvironmentCredentialStore()
    worker = DesktopWorker(
        backend_factory=partial(local_backend, credentials.github_token()),
        workspace=workspace,
    )
    store = SqliteTaskStore(workspace.root / "tasks.sqlite3")
    task_service = TaskService(
        store=store,
        workspace=workspace,
        worker=worker,
        credentials=credentials,
    )
    return DesktopRuntime(
        task_service=task_service,
        snapshot_service=SnapshotService(store=store, workspace=workspace),
        workspace=workspace,
    )
