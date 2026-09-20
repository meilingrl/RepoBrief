# Desktop Backend Foundation Implementation Plan

> **Historical plan, not a current checklist.** Tasks 1–7 have corresponding baseline
> implementations, while settings/Keychain, FastAPI, sidecar startup and OpenAPI remain
> unimplemented. Current facts and the next vertical increment are maintained in
> `docs/next-iteration.md`. Reuse the safety and data constraints below when relevant, but
> re-scope work around an independently usable increment instead of executing every remaining
> task or file list in order.
>
> The original checkboxes, task order and commit commands below are retained as historical
> evidence. Do not execute them without a newly approved, vertically scoped implementation plan.

**Goal:** Build the local FastAPI, durable task/snapshot services, and evidence workspace that turn the existing synchronous `ReportService` into one safe, auditable desktop-analysis backend.

**Architecture:** Keep `repobrief.domain` and `repobrief.application` free of HTTP, SQLite, keychain, and process concerns. Add a desktop application layer that owns task state transitions and snapshot semantics; adapters provide SQLite, filesystem, credential, and worker ports; `repobrief.api` is a thin authenticated `/api/v1` transport adapter. Each worker invokes the existing `ReportService` and publishes an immutable evidence snapshot only after filesystem verification succeeds.

**Tech Stack:** Python 3.14 development target, FastAPI, Uvicorn, Pydantic, built-in `sqlite3`, `zipfile`, existing requests/pandas/Matplotlib pipeline, pytest, Ruff, HTTPX/TestClient, macOS Keychain adapter.

**Spec:** `docs/superpowers/specs/2026-09-06-desktop-preview-design.md`

## Global Constraints

- Support one public GitHub repository per task; reject private repositories through the existing collection rules.
- Normalize repository input to `owner/repo`; accept only the existing supported GitHub repository URL form.
- Default to the default branch and the most recent 12 calendar months; advanced UTC date range is half-open and cannot exceed 24 calendar months.
- Only one task may be `validating` or `running` at a time; valid terminal states are `completed`, `partial`, `failed`, `cancelled`, and `interrupted`.
- A completed or partial task publishes a new immutable snapshot; never overwrite an old snapshot or silently delete it.
- Treat an empty dataset as valid evidence; distinguish it from missing, partial, unavailable, budget-stopped, and hash-mismatched evidence.
- SQLite stores task/settings/index/event summaries only. The managed workspace stores raw JSON, CSV, PNG, Markdown, manifests, and export ZIPs.
- Never persist the session credential, GitHub Token, authorization headers, absolute paths, machine identifiers, or full external payloads in database events, logs, diagnostics, manifests, or exports.
- Serve only `/api/v1` on a randomly assigned loopback port. Require a per-start in-memory session header, strict Host/origin/method/schema checks, and opaque IDs; never accept arbitrary file paths, shell strings, or third-party URLs.
- SSE emits actual phase events only; do not calculate or expose a synthetic percentage.
- Preflight records actual free disk/network/rate-limit observations. Do not invent performance thresholds; version measurable hard resource limits only after the Apple Silicon 8 GB benchmark task in the desktop plan.
- Retain evidence by default. Any delete operation must show scope/space impact and move content to a recoverable location or the system Trash.
- Preserve CLI behavior and the existing Python artifact/metric regression tests throughout this plan.

---

## Planned File Structure

```text
repobrief/
├── application/desktop/
│   ├── models.py              # immutable request, task, event, snapshot DTOs and state rules
│   ├── ports.py               # TaskStore, Workspace, CredentialStore, Worker protocols
│   ├── tasks.py               # submit/cancel/recover task orchestration and preflight
│   ├── snapshots.py           # list, verify, export and recoverable delete use cases
│   └── settings.py            # non-secret settings and token-status use cases
├── adapters/desktop/
│   ├── sqlite_store.py        # schema migration and durable task/event/snapshot index
│   ├── workspace.py           # controlled paths, manifests, hashes, ZIP and Trash handoff
│   ├── worker.py              # single worker process/thread boundary around ReportService
│   └── keychain.py            # macOS Keychain token adapter; no token in SQLite
├── api/
│   ├── app.py                 # FastAPI factory, lifespan, security middleware
│   ├── schemas.py             # Pydantic OpenAPI request/response models
│   ├── dependencies.py        # authenticated service dependencies
│   └── routes/{health,tasks,snapshots,reports,settings}.py
└── cli/server.py              # sidecar command: bind loopback port, print readiness JSON
tests/
├── test_desktop_models.py
├── test_desktop_sqlite.py
├── test_desktop_workspace.py
├── test_desktop_tasks.py
├── test_desktop_snapshots.py
└── test_api.py
docs/api/openapi.json          # checked-in contract generated from the FastAPI app
docs/desktop-data-layout.md    # workspace, retention, integrity, migration and recovery contract
```

### Task 1: Establish exact backend dependencies and the API package boundary

**Files:**
- Modify: `requirements.txt`, `requirements-dev.txt`, `tests/test_architecture.py`
- Create: `repobrief/api/__init__.py`, `repobrief/application/desktop/__init__.py`, `repobrief/adapters/desktop/__init__.py`

**Interfaces:**
- Produces: importable empty package boundaries `repobrief.api`, `repobrief.application.desktop`, and `repobrief.adapters.desktop`.
- Protects: `domain` and `application` continue to have no FastAPI, sqlite, keychain, subprocess, or rendering imports.

- [ ] **Step 1: Write the failing architecture test**

```python
def test_desktop_application_has_no_transport_or_storage_dependencies():
    forbidden = {"fastapi", "sqlite3", "keyring", "subprocess", "uvicorn"}
    for path in (PACKAGE / "application" / "desktop").rglob("*.py"):
        assert not {item.split(".")[0] for item in imports(path)} & forbidden
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest tests/test_architecture.py::test_desktop_application_has_no_transport_or_storage_dependencies -v`

Expected: FAIL because `repobrief/application/desktop` does not exist.

- [ ] **Step 3: Add pinned dependencies and empty package boundaries**

Add FastAPI, Uvicorn, Keyring, and HTTPX as exact `==` pins in the two requirements files after resolving a clean Apple-Silicon/Python-3.14 environment. Record the resolved versions in the same commit; do not use floating ranges. Create the three `__init__.py` files. Extend the existing dependency-policy test so `repobrief.api` and `repobrief.adapters.desktop` may depend inward, while `repobrief.application.desktop` may depend only on `repobrief.application` and `repobrief.domain`.

```python
# tests/test_architecture.py
allowed = {"domain", "application"}
assert dependency.split(".")[1] in allowed, (path, dependency)
```

- [ ] **Step 4: Run quality checks for the new boundary**

Run: `python -m pip install -r requirements-dev.txt && python -m pytest tests/test_architecture.py -q && python -m ruff check .`

Expected: PASS; no dependency pins are ranges and no inward-layer import violation appears.

- [ ] **Step 5: Commit**

```bash
git add requirements.txt requirements-dev.txt repobrief/api repobrief/application/desktop repobrief/adapters/desktop tests/test_architecture.py
git commit -m "build: add desktop backend dependency boundary"
```

### Task 2: Define durable task, event, budget, and snapshot contracts

**Files:**
- Create: `repobrief/application/desktop/models.py`, `tests/test_desktop_models.py`

**Interfaces:**
- Produces: `TaskState`, `TaskRequest`, `TaskRecord`, `TaskEvent`, `BudgetChoice`, `SnapshotRecord`, `TaskTransitionError`, and `transition_task(task, target, now)`.
- Consumes: `ReportRequest.from_input()` input normalization and UTC rules.

- [ ] **Step 1: Write failing state-machine tests**

```python
def test_transition_allows_running_to_partial_but_never_cancelled_to_completed():
    running = task(state="running")
    assert transition_task(running, "partial", NOW).state == "partial"
    cancelled = task(state="cancelled")
    with pytest.raises(TaskTransitionError):
        transition_task(cancelled, "completed", NOW)


def test_task_request_rejects_range_longer_than_24_calendar_months():
    with pytest.raises(InputError, match="24"):
        TaskRequest.from_input(
            "owner/repo", from_date="2024-01-01", to_date="2026-01-02"
        )
```

- [ ] **Step 2: Run the focused tests to verify they fail**

Run: `python -m pytest tests/test_desktop_models.py -q`

Expected: FAIL with `ModuleNotFoundError: repobrief.application.desktop.models`.

- [ ] **Step 3: Implement immutable DTOs and explicit transitions**

Define literals exactly as follows; `TaskRecord.id` and `SnapshotRecord.id` use generated UUID strings, never client-selected paths.

```python
TaskState = Literal[
    "validating",
    "running",
    "completed",
    "partial",
    "failed",
    "cancelled",
    "interrupted",
]
TERMINAL_STATES = frozenset(
    {"completed", "partial", "failed", "cancelled", "interrupted"}
)
ALLOWED_TRANSITIONS = {
    "validating": {"running", "failed", "cancelled", "interrupted"},
    "running": {"completed", "partial", "failed", "cancelled", "interrupted"},
    "completed": set(),
    "partial": set(),
    "failed": set(),
    "cancelled": set(),
    "interrupted": set(),
}
```

`TaskRequest.from_input` calls `ReportRequest.from_input`, defaults to 12 months, and rejects a range whose UTC end exceeds `add_calendar_months(start, 24)`. Implement `add_calendar_months` with `calendar.monthrange`, preserving the UTC timezone and clamping the day only when the target month is shorter. Store `budget_choice` as `"recommended" | "reduced" | "advanced"`, `max_pages` as a positive integer no greater than the established current collector ceiling of 100, and `requested_from/requested_to_exclusive` as aware UTC datetimes.

- [ ] **Step 4: Run model tests and existing application tests**

Run: `python -m pytest tests/test_desktop_models.py tests/test_application.py -q`

Expected: PASS; existing `ReportRequest` normalization remains unchanged.

- [ ] **Step 5: Commit**

```bash
git add repobrief/application/desktop/models.py tests/test_desktop_models.py
git commit -m "feat: define durable desktop task contracts"
```

### Task 3: Build the controlled evidence workspace and manifest verifier

**Files:**
- Create: `repobrief/adapters/desktop/workspace.py`, `tests/test_desktop_workspace.py`, `docs/desktop-data-layout.md`
- Modify: `repobrief/adapters/storage/raw.py`, `repobrief/adapters/analysis.py`

**Interfaces:**
- Produces: `DesktopWorkspace(root).task_staging(id)`, `publish_snapshot(...)`, `verify_snapshot(id)`, `snapshot_paths(id)`, `export_snapshot(id)`, and `move_snapshot_to_trash(id)`.
- Consumes: existing raw manifest hashes and analysis metadata.

- [ ] **Step 1: Write failing workspace tests**

```python
def test_publish_requires_hashes_then_atomically_exposes_immutable_snapshot(tmp_path):
    workspace = DesktopWorkspace(tmp_path)
    staging = workspace.task_staging("task-1")
    (staging / "report.md").write_text("facts", encoding="utf-8")
    snapshot = workspace.publish_snapshot("task-1", staging, manifest_for(staging))
    assert workspace.verify_snapshot(snapshot.id).verified is True
    assert not staging.exists()


def test_workspace_rejects_a_manifest_path_that_escapes_snapshot(tmp_path):
    with pytest.raises(WorkspaceIntegrityError):
        DesktopWorkspace(tmp_path).publish_snapshot(
            "task-1", tmp_path, {"files": [{"path": "../x"}]}
        )
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_desktop_workspace.py -q`

Expected: FAIL with `ModuleNotFoundError: repobrief.adapters.desktop.workspace`.

- [ ] **Step 3: Implement a single-root workspace and versioned desktop manifest**

Use only descendants of `root/{staging,snapshots,exports,trash}`. Construct all filenames from opaque IDs and validated relative paths. Copy or move existing raw, processed, output artifacts into one staging directory, calculate SHA-256 for every exported evidence file, write `snapshot-manifest.json`, verify it, then `os.replace(staging, snapshots/<snapshot-id>)`. Include `repository`, `branch`, UTC bounds, collected timestamp, dataset completeness, original raw hashes, `ANALYZER_VERSION`, raw manifest schema version, desktop manifest version, app version, actual budget, and triggered limits.

```python
def publish_snapshot(
    self, task_id: str, staging: Path, manifest: dict[str, object]
) -> SnapshotRecord:
    self._validate_manifest_paths_and_hashes(staging, manifest)
    snapshot_id = uuid4().hex
    final = self.snapshots_root / snapshot_id
    os.replace(staging, final)
    return SnapshotRecord(
        id=snapshot_id, task_id=task_id, verified=True, created_at=utc_now()
    )
```

Update existing generated metadata only by adding fields; do not change the meanings or hashes of legacy raw artifacts. Document the exact workspace tree, verification behavior, export contents, and recoverable delete semantics.

- [ ] **Step 4: Run integrity regression tests**

Run: `python -m pytest tests/test_desktop_workspace.py tests/test_end_to_end.py -q`

Expected: PASS; a changed evidence byte produces `verified=False`, remains readable, and is never auto-deleted.

- [ ] **Step 5: Commit**

```bash
git add repobrief/adapters/desktop/workspace.py repobrief/adapters/storage/raw.py repobrief/adapters/analysis.py tests/test_desktop_workspace.py docs/desktop-data-layout.md
git commit -m "feat: add immutable desktop evidence workspace"
```

### Task 4: Add SQLite migration, task recovery, and bounded event persistence

**Files:**
- Create: `repobrief/adapters/desktop/sqlite_store.py`, `tests/test_desktop_sqlite.py`
- Modify: `repobrief/application/desktop/models.py`

**Interfaces:**
- Produces: `SqliteTaskStore(path)` implementing `create_task`, `get_task`, `list_tasks`, `update_task`, `append_event`, `list_events`, `upsert_snapshot`, `list_snapshots`, and `mark_active_tasks_interrupted`.
- Consumes: all DTOs from Task 2; workspace IDs only, never filesystem paths in API-visible fields.

- [ ] **Step 1: Write failing migration/recovery tests**

```python
def test_reopen_marks_non_terminal_task_interrupted_and_keeps_events(tmp_path):
    store = SqliteTaskStore(tmp_path / "index.sqlite3")
    store.create_task(task(state="running"))
    store.append_event(event(task_id="task-1", phase="collecting"))
    reopened = SqliteTaskStore(tmp_path / "index.sqlite3")
    assert reopened.mark_active_tasks_interrupted(NOW) == ["task-1"]
    assert reopened.get_task("task-1").state == "interrupted"
    assert len(reopened.list_events("task-1")) == 1
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_desktop_sqlite.py -q`

Expected: FAIL because `SqliteTaskStore` is absent.

- [ ] **Step 3: Implement schema versioning and transactions**

Create a `schema_migrations` table and version-1 tables: `tasks`, `task_events`, `snapshots`, and `settings`. Use `BEGIN IMMEDIATE` around every state transition and snapshot-index update. Store JSON only for DTO-shaped request/budget/completeness fields; redact exception details through `safe_diagnostic()` before persistence. Cap stored events to 200 per task by deleting oldest event rows in the same transaction. On startup, change `validating`/`running` to `interrupted`, append a terminal event, and return IDs so the workspace can clean staging directories.

```sql
CREATE TABLE tasks (
  id TEXT PRIMARY KEY, state TEXT NOT NULL, repository TEXT NOT NULL,
  request_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  terminal_reason TEXT, snapshot_id TEXT
);
```

- [ ] **Step 4: Run database tests and architecture checks**

Run: `python -m pytest tests/test_desktop_sqlite.py tests/test_architecture.py -q`

Expected: PASS; reopening has no active task and no token/plain absolute path is persisted.

- [ ] **Step 5: Commit**

```bash
git add repobrief/adapters/desktop/sqlite_store.py repobrief/application/desktop/models.py tests/test_desktop_sqlite.py
git commit -m "feat: persist desktop tasks and recovery state"
```

### Task 5: Run the existing report pipeline behind a cancellable single-worker port

**Files:**
- Create: `repobrief/adapters/desktop/worker.py`, `repobrief/application/desktop/ports.py`, `tests/test_desktop_tasks.py`
- Modify: `repobrief/application/report.py`

**Interfaces:**
- Produces: `DesktopWorker.start(task, callback)`, `DesktopWorker.cancel(task_id)`, `WorkerOutcome`; `TaskStore`, `Workspace`, `Worker`, and `CredentialStore` protocols.
- Consumes: `ReportService.run(..., on_progress=...)` and controlled workspace paths.

- [ ] **Step 1: Write failing cancellation/partial-publication tests**

```python
def test_cancellation_never_publishes_completed_snapshot(service, fake_worker):
    task_id = service.submit(request()).id
    fake_worker.emit(task_id, phase="collecting")
    service.cancel(task_id)
    fake_worker.finish(task_id, outcome="completed")
    assert service.get(task_id).state == "cancelled"
    assert service.get(task_id).snapshot_id is None
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest tests/test_desktop_tasks.py::test_cancellation_never_publishes_completed_snapshot -q`

Expected: FAIL because no worker/task service exists.

- [ ] **Step 3: Implement the worker boundary without duplicating analytics**

Run one worker at a time in a dedicated child process; all communication uses typed `ProgressEvent`/`WorkerOutcome` values through a queue. Map existing `collecting`, `collected`, and `analyzing` progress to truthful desktop phases and emit `publishing` only while hashes/manifests are being verified. Check a cancellation event between phases and before publishing. A cancellation after computation but before atomic publish deletes staging and returns `cancelled`; it cannot become `completed`.

```python
class Worker(Protocol):
    def start(
        self, task: TaskRecord, on_event: Callable[[TaskEvent], None]
    ) -> None: ...
    def cancel(self, task_id: str) -> None: ...
```

- [ ] **Step 4: Run focused and legacy pipeline tests**

Run: `python -m pytest tests/test_desktop_tasks.py tests/test_application.py tests/test_end_to_end.py -q`

Expected: PASS; no worker branch changes metrics, CSV, report, or raw-hash behavior.

- [ ] **Step 5: Commit**

```bash
git add repobrief/application/desktop/ports.py repobrief/adapters/desktop/worker.py repobrief/application/report.py tests/test_desktop_tasks.py
git commit -m "feat: run report service in desktop worker"
```

### Task 6: Implement task submission, preflight, terminal handling, and event replay

**Files:**
- Create: `repobrief/application/desktop/tasks.py`
- Modify: `tests/test_desktop_tasks.py`

**Interfaces:**
- Produces: `TaskService.submit(request)`, `cancel(task_id)`, `get(task_id)`, `list_events(task_id, after_sequence)`, and `recover_startup()`.
- Consumes: `TaskStore`, `Workspace`, `Worker`, and `CredentialStore` protocols.

- [ ] **Step 1: Add failing service tests**

```python
def test_second_active_task_is_rejected_and_preflight_records_observations(service):
    first = service.submit(request())
    with pytest.raises(ActiveTaskError):
        service.submit(request(repository="other/repo"))
    assert first.preflight.free_bytes >= 0
    assert first.preflight.recommended_max_pages == 100
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest tests/test_desktop_tasks.py::test_second_active_task_is_rejected_and_preflight_records_observations -q`

Expected: FAIL because `TaskService` is absent.

- [ ] **Step 3: Implement explicit task orchestration**

`submit` creates `validating`, records free-disk bytes and a network/rate-limit observation without treating missing network as zero, transitions to `running`, and starts one worker. The recommended choice is existing collector defaults: 12 months and `max_pages=100`; a reduced choice changes only user-confirmed range/pages; advanced values remain within `TaskRequest` bounds. On worker result: publish only `complete`/`partial` evidence, then in one SQLite transaction set terminal task state and snapshot ID. Failure preserves redacted diagnostics and any safely completed raw evidence; it does not claim a snapshot exists.

```python
if outcome.cancelled or task.state == "cancelled":
    self.workspace.discard_staging(task.id)
    return self.store.update_task(transition_task(task, "cancelled", now))
if outcome.status in {"complete", "partial"}:
    snapshot = self.workspace.publish_snapshot(
        task.id, outcome.staging_dir, outcome.manifest
    )
    return self.store.complete_with_snapshot(task.id, outcome.status, snapshot)
```

- [ ] **Step 4: Run state and recovery suite**

Run: `python -m pytest tests/test_desktop_models.py tests/test_desktop_tasks.py tests/test_desktop_sqlite.py -q`

Expected: PASS; all restart/cancel/partial/failure paths have one truthful terminal state.

- [ ] **Step 5: Commit**

```bash
git add repobrief/application/desktop/tasks.py tests/test_desktop_tasks.py
git commit -m "feat: orchestrate durable desktop research tasks"
```

### Task 7: Implement snapshot details, integrity, export, and recoverable deletion

**Files:**
- Create: `repobrief/application/desktop/snapshots.py`, `tests/test_desktop_snapshots.py`
- Modify: `repobrief/adapters/desktop/workspace.py`, `repobrief/adapters/desktop/sqlite_store.py`

**Interfaces:**
- Produces: `SnapshotService.list()`, `detail(snapshot_id)`, `verify(snapshot_id)`, `export(snapshot_id)`, `delete_preview(snapshot_id)`, and `delete(snapshot_id)`.

- [ ] **Step 1: Write failing export/privacy tests**

```python
def test_export_contains_evidence_only_and_never_machine_or_token_values(service):
    archive = service.export("snapshot-1")
    names = zipfile.ZipFile(archive).namelist()
    assert "snapshot-manifest.json" in names
    assert all("/Users/" not in name and "diagnostic" not in name for name in names)


def test_delete_preview_precedes_recoverable_delete(service):
    preview = service.delete_preview("snapshot-1")
    assert preview.file_count > 0 and preview.reclaimable_bytes > 0
    assert service.delete("snapshot-1").recoverable is True
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_desktop_snapshots.py -q`

Expected: FAIL because `SnapshotService` is absent.

- [ ] **Step 3: Implement opaque-ID snapshot services**

Build ZIPs from the validated snapshot file list only: raw JSON, processed CSV, PNG, Markdown report, metrics, existing manifest, and desktop snapshot manifest. Never add database rows, logs, workspace root, absolute paths, headers, or keychain values. Before open/export/reuse, recompute listed hashes and return `verified`, `unverified`, or `missing`; leave content visible when unverified. Delete moves the snapshot directory under workspace `trash/<snapshot-id>-<utc>` and marks the index deleted; never recursively remove a caller-supplied path.

- [ ] **Step 4: Run snapshot and workspace suites**

Run: `python -m pytest tests/test_desktop_snapshots.py tests/test_desktop_workspace.py -q`

Expected: PASS; tampering changes the integrity result and export refuses an unsafe file list.

- [ ] **Step 5: Commit**

```bash
git add repobrief/application/desktop/snapshots.py repobrief/adapters/desktop/workspace.py repobrief/adapters/desktop/sqlite_store.py tests/test_desktop_snapshots.py
git commit -m "feat: add snapshot verification export and recovery delete"
```

### Task 8: Implement settings and macOS Keychain-backed optional token status

> **Historical illustration only; do not execute this Task 8 directly.** The file list, fixture
> names, helper methods, test bodies, commands and expected failures below were planning sketches,
> not executable tests against the current baseline. In particular, `settings`,
> `store.dump_for_test()`, `valid_workspace()` and `tests/test_desktop_settings.py` are illustrative
> names and may not exist or match the current ports. Any future settings increment must first
> inspect the current code and rewrite these tests in a newly approved vertical plan. Preserve the
> credential-isolation, canonical-workspace and production-source secret-scan requirements; do not
> copy, paste or run the snippets below as acceptance evidence.

**Files:**
- Create: `repobrief/application/desktop/settings.py`, `repobrief/adapters/desktop/keychain.py`
- Create: `tests/test_desktop_settings.py`
- Modify: `repobrief/application/desktop/ports.py`, `repobrief/adapters/desktop/sqlite_store.py`, `tests/test_architecture.py`

**Interfaces:**
- Produces: `SettingsService.get()`, `set_workspace(root)`, `token_status()`, `set_token(token)`, `remove_token()`.
- Produces: a non-secret `SettingsStore` port with explicit `get_setting` / `set_setting`
  operations, plus a writable credential port with `github_token`, `token_configured`,
  `set_github_token`, and `remove_github_token`.
- Consumes: SQLite settings through the port and macOS Keychain through the credential adapter;
  it does not reach into `SqliteTaskStore` internals or assume the current read-only
  `CredentialStore` protocol can write.

- [ ] **Step 1: Historical pseudocode for credential-isolation tests**

The following fragment illustrates intended assertions only; it is not a complete runnable test:

```python
def test_token_status_never_returns_token_or_persists_it_in_sqlite(settings, store):
    settings.set_token("secret-value")
    assert settings.token_status().configured is True
    assert "secret-value" not in store.dump_for_test()


def test_workspace_setting_round_trips_only_a_validated_canonical_root(settings):
    saved = settings.set_workspace(valid_workspace())
    assert settings.get().workspace == saved
```

- [ ] **Step 2: Historical red-test command example**

Do not run directly: `python -m pytest tests/test_desktop_settings.py -q`

Historical expected result: FAIL because writable settings and credential ports were absent from
the plan's assumed baseline.

- [ ] **Step 3: Implement credential and workspace setting boundaries**

First define the missing port methods and implement their SQLite/Keychain adapters. Use service
name `com.repobrief.desktop-preview` and account name `github-public-read-token` in the Keychain
adapter. The application service returns only `{configured: bool}`, never the token. Validate a
selected workspace is writable, uses the supported controlled-workspace filesystem semantics, and
is not inside the application bundle before storing its canonical root in SQLite. When changing
workspace, copy neither old snapshots nor credentials; show the old root as history-only until
explicitly opened.

- [ ] **Step 4: Historical isolation-command example**

Do not run directly: `python -m pytest tests/test_desktop_settings.py tests/test_desktop_tasks.py tests/test_architecture.py -q && ! rg -n "secret-value" repobrief -g '*.py'`

Historical intended result: tests PASS and the production-source scan has no match. A future plan
must select real current test paths and production source roots. It must not scan the whole
repository for the fixture literal, because that makes the check match its own test source.

- [ ] **Step 5: Commit**

```bash
git add repobrief/application/desktop/settings.py repobrief/application/desktop/ports.py repobrief/adapters/desktop/keychain.py repobrief/adapters/desktop/sqlite_store.py tests/test_desktop_settings.py tests/test_architecture.py
git commit -m "feat: add keychain-backed desktop settings"
```

### Task 9: Expose the authenticated FastAPI contract, SSE, and artifact routes

**Files:**
- Create: `repobrief/api/app.py`, `repobrief/api/schemas.py`, `repobrief/api/dependencies.py`, `repobrief/api/routes/health.py`, `repobrief/api/routes/tasks.py`, `repobrief/api/routes/snapshots.py`, `repobrief/api/routes/reports.py`, `repobrief/api/routes/settings.py`, `tests/test_api.py`

**Interfaces:**
- Produces: `create_app(services, session_token, allowed_origin)` and OpenAPI routes under `/api/v1`.
- Consumes: task, snapshot, and settings services; never imports GitHub adapters directly.

- [ ] **Step 1: Write failing API security and SSE tests**

```python
def test_api_rejects_missing_session_bad_host_and_unknown_snapshot(client):
    assert client.get("/api/v1/health").status_code == 401
    assert client.get("/api/v1/health", headers=auth("wrong")).status_code == 403
    assert (
        client.get("/api/v1/snapshots/../../etc/passwd", headers=auth()).status_code
        == 404
    )


def test_task_events_are_sse_with_real_sequence_values(client, services):
    task = services.tasks.submit(request())
    body = client.get(f"/api/v1/tasks/{task.id}/events", headers=auth()).text
    assert "event: task" in body and '"sequence":' in body
    assert "percent" not in body
```

- [ ] **Step 2: Run the API tests to verify they fail**

Run: `python -m pytest tests/test_api.py -q`

Expected: FAIL because `create_app` is absent.

- [ ] **Step 3: Implement schemas, authentication, and routes**

Require `X-RepoBrief-Session` with `secrets.compare_digest`; only accept loopback `Host` values configured at server startup and the exact configured WebView origin. Reject unsafe methods/origins before route handling. Define Pydantic models for task create/read/cancel, event, snapshot summary/detail/integrity, export response, report asset metadata, and settings/token status. Files are obtained only through `snapshot_id` plus an enumerated artifact key such as `report`, `metrics`, `commits_csv`, never a path parameter.

```python
@router.post("/tasks", response_model=TaskResponse, status_code=202)
def create_task(
    payload: CreateTaskRequest, service: TaskService = Depends(task_service)
) -> TaskResponse:
    return TaskResponse.from_record(service.submit(payload.to_application_request()))
```

Use `StreamingResponse(media_type="text/event-stream")` to replay persisted events after `Last-Event-ID`, then stream new queue entries. If a browser reconnects, it must retrieve task state; events never become the sole source of truth.

- [ ] **Step 4: Run API, task, and architecture suites**

Run: `python -m pytest tests/test_api.py tests/test_desktop_tasks.py tests/test_architecture.py -q`

Expected: PASS; malformed JSON, wrong session, wrong origin/host, unexpected method, unsafe IDs, and invalid task state all have structured errors.

- [ ] **Step 5: Commit**

```bash
git add repobrief/api tests/test_api.py
git commit -m "feat: expose authenticated desktop API contract"
```

### Task 10: Add sidecar startup, OpenAPI contract export, and full backend verification

**Files:**
- Create: `repobrief/cli/server.py`, `docs/api/openapi.json`, `scripts/export_openapi.py`
- Modify: `repobrief/__main__.py`, `README.md`, `docs/architecture.md`, `docs/desktop-data-layout.md`

**Interfaces:**
- Produces: `python -m repobrief server --port 0 --workspace <path>` readiness JSON on stdout and a checked-in OpenAPI contract for the frontend plan.

- [ ] **Step 1: Write a failing subprocess readiness test**

```python
def test_server_prints_only_ready_json_with_loopback_port(tmp_path):
    result = subprocess.run([...], capture_output=True, text=True, check=True)
    ready = json.loads(result.stdout.splitlines()[0])
    assert ready["host"] == "127.0.0.1" and ready["port"] > 0
    assert "session" not in result.stdout.lower()
```

- [ ] **Step 2: Run the readiness test to verify it fails**

Run: `python -m pytest tests/test_api.py::test_server_prints_only_ready_json_with_loopback_port -q`

Expected: FAIL because the `server` command is unavailable.

- [ ] **Step 3: Implement controlled Uvicorn startup and contract export**

Read the session token only from `REPOBRIEF_SESSION_TOKEN` in process memory; never accept it as a CLI argument or print it. Bind `127.0.0.1` with port `0`, construct services, run startup recovery, print one JSON line containing `{host, port, api_version}` after the socket is ready, then serve. Add `scripts/export_openapi.py` that imports `create_app` with test services and writes sorted `docs/api/openapi.json`; fail CI if regeneration changes the checked-in file.

- [ ] **Step 4: Run complete backend verification**

Run:

```bash
python -m pip check
python -m pytest -q
python -m ruff check .
python -m ruff format --check .
python -m compileall -q repobrief collect.py analyze.py repobrief.py
python scripts/export_openapi.py
git diff --exit-code -- docs/api/openapi.json
```

Expected: all commands exit 0; the API contract is deterministic and no legacy regression changes unexpectedly.

- [ ] **Step 5: Commit**

```bash
git add repobrief/cli/server.py repobrief/__main__.py scripts/export_openapi.py docs/api/openapi.json README.md docs/architecture.md docs/desktop-data-layout.md tests/test_api.py
git commit -m "feat: add local desktop sidecar server"
```

## Self-Review

- Spec coverage: Tasks 2/4/5/6 cover states, cancellation, recovery, resource observations, and one worker; Tasks 3/7 cover immutable snapshots, hashes, manifests, export, and retention; Task 8 isolates optional credentials; Tasks 9/10 cover API, SSE, local-session security, and OpenAPI. Tauri lifecycle, React views, packaging, privacy delivery, and benchmark gates are intentionally implemented by the next two plans.
- Placeholder scan: no unresolved implementation marker is used; exact decisions deliberately deferred by the approved specification (measured performance thresholds and PyInstaller form) have concrete measurement tasks in the desktop plan rather than guessed constants here.
- Type consistency: all later tasks consume `TaskRecord`, `TaskEvent`, `SnapshotRecord`, `TaskService`, `SnapshotService`, and opaque IDs defined in Tasks 2, 6, and 7.
