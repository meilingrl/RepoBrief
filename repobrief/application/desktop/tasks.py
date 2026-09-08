"""Durable orchestration for one cancellable desktop research task."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from threading import Lock, RLock
from typing import Any

from repobrief.application.desktop.models import (
    MAX_PAGES,
    TaskEvent,
    TaskPhase,
    TaskRecord,
    TaskRequest,
    transition_task,
)
from repobrief.application.desktop.ports import (
    CredentialStore,
    TaskStore,
    Worker,
    WorkerMessage,
    WorkerOutcome,
    Workspace,
)


class ActiveTaskError(RuntimeError):
    """Raised when submission would create a second active task."""


@dataclass(frozen=True)
class Preflight:
    """Non-secret observations recorded before a worker starts."""

    free_bytes: int | None
    network: str = "unknown"
    rate_limit: str = "unknown"
    recommended_max_pages: int = MAX_PAGES

    @property
    def network_status(self) -> str:
        return self.network

    @property
    def rate_limit_status(self) -> str:
        return self.rate_limit


PreflightRecord = Preflight


class TaskService:
    """Coordinate durable task state, worker messages, and snapshot publication."""

    def __init__(
        self,
        *,
        store: TaskStore,
        workspace: Workspace,
        worker: Worker,
        credentials: CredentialStore,
        free_space: Callable[[], int] | None = None,
        preflight_observer: Callable[[Preflight], None] | None = None,
        observer: Callable[[Preflight], None] | None = None,
        network_probe: Callable[[], Any] | None = None,
        rate_limit_probe: Callable[[], Any] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.store = store
        self.workspace = workspace
        self.worker = worker
        self.credentials = credentials
        self._free_space = free_space or self._default_free_space
        self._preflight_observer = preflight_observer or observer
        self._network_probe = network_probe
        self._rate_limit_probe = rate_limit_probe
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._lock = RLock()
        self._cancellation_lock = Lock()
        self._preflights: dict[str, Preflight] = {}
        self._cancel_requested: set[str] = set()

    def submit(self, request: TaskRequest) -> TaskRecord:
        """Create, preflight, start, and return one desktop task."""

        with self._lock:
            if self._active_task_exists():
                raise ActiveTaskError("a desktop task is already active")

            timestamp = self._timestamp()
            preflight = self._record_preflight()
            validating = TaskRecord(
                request=request,
                state="validating",
                created_at=timestamp,
                updated_at=timestamp,
            )
            try:
                self.store.create_task(validating)
            except Exception as error:
                if self._active_task_exists():
                    raise ActiveTaskError("a desktop task is already active") from error
                raise
            self._preflights[validating.id] = preflight
            self._append_event(validating.id, "validating", timestamp)

            running = transition_task(validating, "running", timestamp)
            running = self.store.update_task(running)
            self._append_event(running.id, "running", timestamp)

            try:
                self.worker.start(
                    running,
                    lambda message, task_id=running.id: self._on_worker_message(
                        task_id, message
                    ),
                )
            except Exception:  # noqa: BLE001 - start failures become task facts.
                failed = self._fail_task(running, timestamp, "Worker failed to start.")
                self._cleanup(running.id)
                return self._with_preflight(failed)

            current = self.store.get_task(running.id) or running
            return self._with_preflight(current)

    def cancel(self, task_id: str) -> TaskRecord | None:
        """Cancel an active task and discard any later worker evidence."""

        task = self.store.get_task(task_id)
        if task is None:
            return None
        if task.state in {"validating", "running"}:
            with self._cancellation_lock:
                self._cancel_requested.add(task_id)

        with self._lock:
            task = self.store.get_task(task_id)
            if task is None:
                return None
            if task.state in {
                "completed",
                "partial",
                "failed",
                "cancelled",
                "interrupted",
            }:
                self._cleanup(task_id)
                self._clear_cancel_request(task_id)
                return self._with_preflight(task)

            cancelled = transition_task(task, "cancelled", self._timestamp())
            cancelled = self.store.update_task(cancelled)
            self._append_event(cancelled.id, "cancelled", cancelled.updated_at)
            self._request_worker_cancel(task_id)
            self._cleanup(task_id)
            self._clear_cancel_request(task_id)
            return self._with_preflight(cancelled)

    def get(self, task_id: str) -> TaskRecord | None:
        """Return a task and its in-process preflight observation when available."""

        with self._lock:
            task = self.store.get_task(task_id)
            return None if task is None else self._with_preflight(task)

    def list_events(
        self,
        task_id: str,
        after_sequence: int | None = None,
    ) -> list[TaskEvent]:
        """Replay durable events strictly after the supplied sequence cursor."""

        return self.store.list_events(task_id, after_sequence=after_sequence)

    def recover_startup(self) -> list[str]:
        """Interrupt persisted active tasks and discard their staging trees."""

        with self._lock:
            recovered = self.store.mark_active_tasks_interrupted(self._timestamp())
            for task_id in recovered:
                self._cleanup(task_id)
                self._clear_cancel_request(task_id)
                self._preflights.pop(task_id, None)
            return recovered

    def _on_worker_message(self, task_id: str, message: WorkerMessage) -> None:
        with self._lock:
            task = self.store.get_task(task_id)
            if task is None:
                return

            if isinstance(message, WorkerOutcome):
                self._handle_outcome(task, message)
                return

            if task.state == "running" and message.phase in {
                "collecting",
                "collected",
                "analyzing",
            }:
                self._append_event(task.id, message.phase, self._timestamp())

    def _handle_outcome(self, task: TaskRecord, outcome: WorkerOutcome) -> None:
        if task.state in {"completed", "partial"}:
            self._cleanup(task.id)
            return
        if task.state in {"failed", "interrupted"}:
            self._cleanup(task.id)
            return

        if task.state == "cancelled" or outcome.status == "cancelled":
            self._cleanup(task.id)
            if task.state != "cancelled":
                cancelled = transition_task(task, "cancelled", self._timestamp())
                cancelled = self.store.update_task(cancelled)
                self._append_event(cancelled.id, "cancelled", cancelled.updated_at)
            self._clear_cancel_request(task.id)
            return

        if outcome.status in {"completed", "partial"}:
            self._publish_outcome(task, outcome)
            return

        failed = self._fail_task(task, self._timestamp(), "Worker reported failure.")
        # WorkerOutcome has no diagnostic or staging fields for failures, so
        # this layer can only persist a safe generic reason and clean known
        # task staging; richer failure evidence requires a worker-port change.
        self._cleanup(task.id)
        self._with_preflight(failed)

    def _publish_outcome(self, task: TaskRecord, outcome: WorkerOutcome) -> None:
        if task.state != "running":
            self._cleanup(task.id)
            return
        # This check is the service commit point: after it, cancellation may
        # observe a completed task, but cannot turn a published snapshot back.
        if self._is_cancel_requested(task.id):
            self._cancel_before_publish(task)
            return
        if (
            outcome.result is None
            or outcome.staging_dir is None
            or outcome.manifest is None
        ):
            failed = self._fail_task(
                task,
                self._timestamp(),
                "Worker returned incomplete evidence.",
            )
            self._cleanup(task.id)
            self._clear_cancel_request(task.id)
            self._with_preflight(failed)
            return

        self._append_event(task.id, "publishing", self._timestamp())
        try:
            snapshot = self.workspace.publish_snapshot(
                task.id,
                outcome.staging_dir,
                outcome.manifest,
            )
            self.store.complete_with_snapshot(task.id, outcome.status, snapshot)
        except Exception:  # noqa: BLE001 - publication failures become task facts.
            current = self.store.get_task(task.id)
            if current is not None and current.state in {"validating", "running"}:
                failed = self._fail_task(
                    current,
                    self._timestamp(),
                    "Snapshot publication failed.",
                )
                self._with_preflight(failed)
            # Keep the controlled staging tree for a retry.  It may contain
            # raw evidence even though the snapshot was not indexed.
            self._clear_cancel_request(task.id)
            return

        completed = self.store.get_task(task.id)
        if completed is not None:
            self._append_event(completed.id, outcome.status, completed.updated_at)
        self._clear_cancel_request(task.id)

    def _fail_task(
        self,
        task: TaskRecord,
        timestamp: datetime,
        diagnostic: str,
    ) -> TaskRecord:
        failed = replace(
            transition_task(task, "failed", timestamp),
            error=diagnostic[:500],
        )
        failed = self.store.update_task(failed)
        self._append_event(failed.id, "failed", failed.updated_at)
        return failed

    def _append_event(
        self,
        task_id: str,
        phase: TaskPhase,
        timestamp: datetime,
    ) -> None:
        self.store.append_event(
            TaskEvent(
                task_id=task_id,
                phase=phase,
                occurred_at=timestamp,
            )
        )

    def _record_preflight(self) -> Preflight:
        # Ask only for the boolean status.  The token itself never enters the
        # task record, preflight object, observer, event stream, or diagnostics.
        self._credential_configured()
        try:
            observed = self._free_space()
        except (OSError, RuntimeError, ValueError, TypeError):
            observed = None
        if isinstance(observed, bool) or not isinstance(observed, int) or observed < 0:
            observed = None
        preflight = Preflight(
            free_bytes=observed,
            network=self._probe_status(self._network_probe),
            rate_limit=self._probe_status(self._rate_limit_probe),
        )
        if self._preflight_observer is not None:
            try:
                self._preflight_observer(preflight)
            except Exception:  # noqa: BLE001 - observers cannot block a task.
                return preflight
        return preflight

    def _active_task_exists(self) -> bool:
        return any(
            task.state in {"validating", "running"} for task in self.store.list_tasks()
        )

    def _timestamp(self) -> datetime:
        value = self._now()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("task timestamps must include a timezone")
        return value.astimezone(timezone.utc)

    @staticmethod
    def _default_free_space() -> int:
        return shutil.disk_usage(".").free

    def _cleanup(self, task_id: str) -> None:
        try:
            self.workspace.discard_staging(task_id)
        except Exception:  # noqa: BLE001 - cleanup cannot change the task fact.
            return

    def _cancel_before_publish(self, task: TaskRecord) -> None:
        cancelled = transition_task(task, "cancelled", self._timestamp())
        cancelled = self.store.update_task(cancelled)
        self._append_event(cancelled.id, "cancelled", cancelled.updated_at)
        self._request_worker_cancel(task.id)
        self._cleanup(task.id)
        self._clear_cancel_request(task.id)

    def _request_worker_cancel(self, task_id: str) -> bool:
        try:
            self.worker.cancel(task_id)
        except Exception:  # noqa: BLE001 - cancellation remains durable.
            return False
        return True

    def _is_cancel_requested(self, task_id: str) -> bool:
        with self._cancellation_lock:
            return task_id in self._cancel_requested

    def _clear_cancel_request(self, task_id: str) -> None:
        with self._cancellation_lock:
            self._cancel_requested.discard(task_id)

    def _credential_configured(self) -> bool:
        try:
            return bool(self.credentials.token_configured())
        except Exception:  # noqa: BLE001 - missing optional credentials are safe.
            return False

    @staticmethod
    def _probe_status(probe: Callable[[], Any] | None) -> str:
        if probe is None:
            return "unknown"
        try:
            observed = probe()
        except Exception:  # noqa: BLE001 - an unavailable probe is unknown.
            return "unknown"
        if observed is None:
            return "unknown"
        return str(observed)[:200]

    def _with_preflight(self, task: TaskRecord) -> TaskRecord:
        preflight = self._preflights.get(task.id)
        if preflight is not None:
            object.__setattr__(task, "preflight", preflight)
        return task
