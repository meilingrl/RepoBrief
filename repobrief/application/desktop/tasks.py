"""Durable orchestration for one cancellable desktop research task."""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from threading import Lock, RLock
from typing import Any

from repobrief.application.desktop.diagnostics import safe_diagnostic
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


class PreflightError(RuntimeError):
    """Raised when an observed preflight condition blocks task startup."""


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
            if preflight.network in {"offline", "unavailable"}:
                raise PreflightError("network is unavailable")
            validating = TaskRecord(
                request=request,
                state="validating",
                created_at=timestamp,
                updated_at=timestamp,
            )
            try:
                self.store.create_task(validating)
            except Exception as error:
                if self._is_active_task_constraint(error):
                    raise ActiveTaskError("a desktop task is already active") from error
                raise
            self._preflights[validating.id] = preflight
            self._append_event(
                validating.id,
                "validating",
                timestamp,
                message=self._preflight_message(preflight),
            )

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

        request_worker_cancel = False
        cleanup = False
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
                cleanup = True
                cancelled = task
            else:
                cancelled = transition_task(task, "cancelled", self._timestamp())
                cancelled = self.store.update_task(cancelled)
                self._append_event(cancelled.id, "cancelled", cancelled.updated_at)
                request_worker_cancel = True
                cleanup = True

        if request_worker_cancel:
            self._request_worker_cancel(task_id)
        if cleanup:
            self._cleanup(task_id)
        self._clear_cancel_request(task_id)
        return self._with_preflight(cancelled)

    def get(self, task_id: str) -> TaskRecord | None:
        """Return a task and its in-process preflight observation when available."""

        with self._lock:
            task = self.store.get_task(task_id)
            return None if task is None else self._with_preflight(task)

    def list_recent(self, limit: int) -> list[TaskRecord]:
        """Return recently persisted tasks without starting workers."""

        return self.store.list_recent_tasks(limit)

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

    def shutdown(self) -> None:
        """Persist app-close cancellation before releasing the worker process."""

        with self._lock:
            active_task_ids = [
                task.id
                for task in self.store.list_tasks()
                if task.state in {"validating", "running"}
            ]
        for task_id in active_task_ids:
            self.cancel(task_id)
        self.worker.close()

    def _on_worker_message(self, task_id: str, message: WorkerMessage) -> None:
        request_worker_cancel = False
        with self._lock:
            task = self.store.get_task(task_id)
            if task is None:
                return

            if isinstance(message, WorkerOutcome):
                request_worker_cancel = self._handle_outcome(task, message)
            elif task.state == "running" and message.phase in {
                "collecting",
                "collected",
                "analyzing",
            }:
                self._append_event(task.id, message.phase, self._timestamp())

        if request_worker_cancel:
            self._request_worker_cancel(task_id)

    def _handle_outcome(self, task: TaskRecord, outcome: WorkerOutcome) -> bool:
        if task.state in {"completed", "partial"}:
            # A Workspace can discard by task ID but does not expose whether
            # this late outcome's staging is still disposable.  Do not guess
            # from a path and risk deleting a published snapshot.
            return False
        if task.state in {"failed", "interrupted"}:
            self._cleanup(task.id)
            return False

        if task.state == "cancelled" or outcome.status == "cancelled":
            self._cleanup(task.id)
            if task.state != "cancelled":
                cancelled = transition_task(task, "cancelled", self._timestamp())
                cancelled = self.store.update_task(cancelled)
                self._append_event(cancelled.id, "cancelled", cancelled.updated_at)
            self._clear_cancel_request(task.id)
            return False

        if outcome.status in {"completed", "partial"}:
            return self._publish_outcome(task, outcome)

        failed = self._fail_task(
            task,
            self._timestamp(),
            outcome.diagnostic or "Worker reported failure.",
        )
        self._cleanup(task.id)
        self._with_preflight(failed)
        return False

    def _publish_outcome(self, task: TaskRecord, outcome: WorkerOutcome) -> bool:
        if task.state != "running":
            self._cleanup(task.id)
            return False
        # This check is the service commit point: after it, cancellation may
        # observe a completed task, but cannot turn a published snapshot back.
        if self._is_cancel_requested(task.id):
            return self._cancel_before_publish(task)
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
            return False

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
            return False

        completed = self.store.get_task(task.id)
        if completed is not None:
            self._append_event(completed.id, outcome.status, completed.updated_at)
        self._clear_cancel_request(task.id)
        return False

    def _fail_task(
        self,
        task: TaskRecord,
        timestamp: datetime,
        diagnostic: str,
    ) -> TaskRecord:
        failed = replace(
            transition_task(task, "failed", timestamp),
            error=safe_diagnostic(diagnostic),
        )
        failed = self.store.update_task(failed)
        self._append_event(failed.id, "failed", failed.updated_at)
        return failed

    def _append_event(
        self,
        task_id: str,
        phase: TaskPhase,
        timestamp: datetime,
        message: str | None = None,
    ) -> None:
        try:
            self.store.append_event(
                TaskEvent(
                    task_id=task_id,
                    phase=phase,
                    occurred_at=timestamp,
                    message=message,
                )
            )
        except Exception:  # noqa: BLE001 - events cannot block durable state.
            return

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
            network=self._network_status(self._network_probe),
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

    def _cancel_before_publish(self, task: TaskRecord) -> bool:
        cancelled = transition_task(task, "cancelled", self._timestamp())
        cancelled = self.store.update_task(cancelled)
        self._append_event(cancelled.id, "cancelled", cancelled.updated_at)
        self._cleanup(task.id)
        self._clear_cancel_request(task.id)
        return True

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
        if not isinstance(observed, str) or not observed:
            return "unknown"
        if TaskService._unsafe_probe_output(observed):
            return "unknown"
        return observed[:200]

    @staticmethod
    def _unsafe_probe_output(value: str) -> bool:
        return bool(
            value.startswith("/")
            or re.search(
                r"(?:authorization\s*:\s*(?:bearer|basic)\b|\b(?:bearer|basic)\s+\S+|"
                r"\b(?:token|api[_ -]?key|cookie|session|password|passwd)\s*[:=]|"
                r"(?:^|\s)/(?:Users|home|private|var|tmp)/|"
                r"\b(?:hostname|host|serial(?:\s+number)?|machine(?:\s+id)?|device(?:\s+id)?|"
                r"mac(?:\s+address)?|uuid)\s*[:=]?)",
                value,
                re.IGNORECASE,
            )
            or re.match(r"^[A-Za-z]:[\\/]", value)
        )

    @classmethod
    def _network_status(cls, probe: Callable[[], Any] | None) -> str:
        status = cls._probe_status(probe)
        return status if status in {"online", "offline", "unavailable"} else "unknown"

    @staticmethod
    def _is_active_task_constraint(error: Exception) -> bool:
        return "UNIQUE constraint failed: index 'one_active_task'" in str(error)

    @staticmethod
    def _preflight_message(preflight: Preflight) -> str:
        return json.dumps(
            {
                "free_bytes": preflight.free_bytes,
                "network": preflight.network,
                "rate_limit": preflight.rate_limit,
                "recommended_max_pages": preflight.recommended_max_pages,
            },
            separators=(",", ":"),
            sort_keys=True,
        )

    def _load_preflight(self, task_id: str) -> Preflight | None:
        try:
            events = self.store.list_events(task_id)
        except Exception:  # noqa: BLE001 - persisted facts remain optional.
            return None
        for event in events:
            if event.phase != "validating" or event.message is None:
                continue
            try:
                value = json.loads(event.message)
            except (TypeError, ValueError):
                continue
            if not isinstance(value, dict):
                continue
            free_bytes = value.get("free_bytes")
            recommended_max_pages = value.get("recommended_max_pages")
            network = value.get("network")
            rate_limit = value.get("rate_limit")
            if (
                isinstance(free_bytes, bool)
                or (free_bytes is not None and not isinstance(free_bytes, int))
                or isinstance(recommended_max_pages, bool)
                or not isinstance(recommended_max_pages, int)
                or isinstance(network, bool)
                or not isinstance(network, str)
                or isinstance(rate_limit, bool)
                or not isinstance(rate_limit, str)
            ):
                continue
            return Preflight(
                free_bytes=free_bytes,
                network=network,
                rate_limit=rate_limit,
                recommended_max_pages=recommended_max_pages,
            )
        return None

    def _with_preflight(self, task: TaskRecord) -> TaskRecord:
        preflight = self._preflights.get(task.id)
        if preflight is None:
            preflight = self._load_preflight(task.id)
            if preflight is not None:
                self._preflights[task.id] = preflight
        if preflight is not None:
            object.__setattr__(task, "preflight", preflight)
        return task
