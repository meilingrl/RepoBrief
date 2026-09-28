# Tauri Preview Delivery Implementation Plan

> **Historical full-preview plan, not a current checklist.** No Tauri workspace, sidecar server,
> package, preview disclosure set or clean-machine acceptance evidence exists on the current
> baseline. Keep the lifecycle, least-privilege, privacy, licensing and installation constraints,
> but implement the narrower internal vertical increment first as defined in
> `docs/next-iteration.md`.
>
> The original checkboxes, task order and commit commands below are retained as historical
> evidence. Do not execute them without a newly approved, vertically scoped implementation plan.

**Goal:** Integrate the backend and dossier UI into a secure Tauri 2 Apple-Silicon macOS desktop preview, validate the Python sidecar packaging form, and produce an unsigned invite-only DMG with explicit privacy, license, installation, and manual acceptance materials.

**Architecture:** Tauri owns the one main window, one instance, controlled Python sidecar lifecycle, session setup, native dialogs, external-link confirmation, and file-save operations. The Python sidecar binds a random loopback port and exposes the FastAPI contract; the React bundle talks through a small session-scoped bridge. Rust and Tauri capabilities never become a dependency of React feature logic or Python domain/application services.

**Tech Stack:** Tauri 2, Rust, WebKit on macOS, React/Vite output from `frontend/`, PyInstaller packaging spike, macOS `hdiutil`, GitHub Actions macOS runner, Playwright/pytest existing quality suites.

**Spec:** `docs/superpowers/specs/2026-09-06-desktop-preview-design.md`; depends on `docs/superpowers/plans/2026-09-06-desktop-backend-foundation.md` and `docs/superpowers/plans/2026-09-06-dossier-react-interface.md`.

## Global Constraints

- First delivery supports Apple Silicon macOS only; record the actual minimum macOS version only after the benchmark/clean-machine test proves it.
- Deliver a Tauri 2 single-instance, single-main-window application. A second launch must focus the existing window and must not start another sidecar or task.
- Tauri starts/stops the Python/FastAPI sidecar; users must not install Python, Rust, Node.js, or launch a terminal.
- Bind the sidecar to random loopback port only. Generate a high-entropy session secret on every application launch; hold it only in controlled process/WebView memory, never a file, log, SQLite, browser storage, manifest, export, command-line argument, or diagnostics bundle.
- Use least-privilege capabilities. Native file selection, save/export, workspace selection, and external link opening are explicit commands with validation and user confirmation.
- Sidecar failure keeps existing history browsable, disables new task creation, offers retry and redacted diagnostics, and leaves no orphan process on exit.
- Preview is unsigned and not notarized: no public promotion, no auto-updater, no claim that Gatekeeper warnings are absent. Build a manual Apple-Silicon DMG only for invited testers.
- Before inviting testers include privacy explanation, third-party notices/licenses, a private security feedback channel, install/uninstall/Gatekeeper guidance, and testable no-telemetry statement.
- Do not implement Developer ID signing, notarization, browser extension mode, plugin execution, cloud sync, public download, auto-update, or a public token-based API.
- Benchmark start/history/cancel/task/peak-memory/disk behavior on an Apple-Silicon 8 GB machine before freezing resource limits. Do not fabricate values.

---

## Planned File Structure

```text
src-tauri/
├── Cargo.toml
├── tauri.conf.json
├── capabilities/default.json
├── binaries/                   # target-specific PyInstaller sidecar artifact, never source secret
└── src/
    ├── main.rs                 # Tauri setup, single instance, controlled command registration
    ├── sidecar.rs              # readiness handshake, memory session, restart/stop
    ├── commands.rs             # dialog/export/link/retry commands with opaque values
    ├── state.rs                # AppState and child-process ownership
    └── security.rs             # URL/path/origin validation and diagnostic redaction
scripts/
├── build_sidecar.sh            # deterministic PyInstaller build into staging
├── package_preview_dmg.sh      # validates bundle then creates unsigned DMG
├── benchmark_preview.sh        # captures measured local performance facts
└── smoke_preview.sh            # launch, health, task, exit, uninstall checks
docs/preview/
├── INSTALL.md
├── PRIVACY.md
├── SECURITY.md
├── THIRD_PARTY_NOTICES.md
├── TESTER_GUIDE.md
└── BENCHMARKS.md
tests/tauri/                    # Rust unit/integration tests for sidecar and command validation
.github/workflows/{quality,preview-candidate}.yml
```

### Task 1: Create the Tauri workspace and development-mode frontend integration

**Files:**
- Create: `src-tauri/Cargo.toml`, `src-tauri/tauri.conf.json`, `src-tauri/src/main.rs`, `src-tauri/capabilities/default.json`, `tests/tauri/`
- Modify: `frontend/package.json`, `.gitignore`, `README.md`

**Interfaces:**
- Consumes: `frontend/` Vite build/dev commands and the backend sidecar command from the backend plan.
- Produces: `npm run tauri:dev` and `npm run tauri:build`, with one main window and no shell command exposed to the webview.

- [ ] **Step 1: Write a failing Tauri configuration test**

```rust
#[test]
fn bundle_targets_only_apple_silicon_macos_preview() {
    let config = include_str!("../../src-tauri/tauri.conf.json");
    assert!(config.contains("RepoBrief"));
    assert!(!config.contains("updater"));
}
```

- [ ] **Step 2: Run it to verify it fails**

Run: `cargo test --manifest-path src-tauri/Cargo.toml --test config`

Expected: FAIL because the Tauri workspace and test target do not exist.

- [ ] **Step 3: Initialize only the selected desktop shell**

Create a Tauri 2 application rooted at the repository with `frontendDist` pointing to `../frontend/dist` and dev URL pointing to Vite. Configure one resizable main window titled `RepoBrief`, no updater block, and a preview semantic version such as `0.2.0-preview.1`. Add scripts:

```json
"tauri": "tauri",
"tauri:dev": "tauri dev",
"tauri:build": "npm run build && tauri build"
```

Configure Tauri `beforeDevCommand` to run `npm run dev -- --host 127.0.0.1`, and do not add Electron, Node sidecars, global shell permissions, or an updater plugin. Keep `capabilities/default.json` empty except the exact permissions introduced by Tasks 3 and 5.

- [ ] **Step 4: Run development shell checks**

Run: `cd frontend && npm ci && npm run tauri:dev`

Expected: a single main window appears and loads the React archive; close it before the next command.

- [ ] **Step 5: Commit**

```bash
git add src-tauri frontend/package.json frontend/package-lock.json .gitignore README.md tests/tauri
git commit -m "build: add Tauri desktop workspace"
```

### Task 2: Implement owned sidecar startup, readiness handshake, and stop semantics

**Files:**
- Create: `src-tauri/src/{sidecar,state}.rs`, `tests/tauri/sidecar.rs`
- Modify: `src-tauri/src/main.rs`, `src-tauri/tauri.conf.json`

**Interfaces:**
- Consumes: `python -m repobrief server --port 0 --workspace <canonical-root>` printing one ready JSON line, and `REPOBRIEF_SESSION_TOKEN` from the backend plan.
- Produces: `AppState { sidecar_status, base_url, session }`, `start_sidecar`, `retry_sidecar`, and `stop_sidecar`.

- [ ] **Step 1: Write failing ownership/readiness tests**

```rust
#[test]
fn readiness_accepts_only_loopback_json_without_session_echo() {
    let ready = parse_ready_line(r#"{"host":"127.0.0.1","port":45123,"api_version":"v1"}"#).unwrap();
    assert_eq!(ready.host, "127.0.0.1");
    assert!(ready.port > 0);
    assert!(parse_ready_line(r#"{"host":"0.0.0.0","port":80}"#).is_err());
}
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cargo test --manifest-path src-tauri/Cargo.toml --test sidecar`

Expected: FAIL because sidecar lifecycle functions are absent.

- [ ] **Step 3: Implement a memory-only launch handshake**

Generate 32 random bytes with `rand::rngs::OsRng`, encode for an HTTP header, and set only the child process environment variable `REPOBRIEF_SESSION_TOKEN`. Do not pass it through CLI arguments. Spawn the packaged backend executable using `std::process::Command`; capture stdout/stderr, accept exactly one readiness line within a fixed startup timeout, and reject any host other than `127.0.0.1` and port `1..=65535`. Store child handle, base URL, and session in `tauri::State<Mutex<AppState>>`; never serialize them. Redact stdout/stderr before retaining a bounded diagnostic tail. On retry, stop the owned child before starting one replacement. On `RunEvent::ExitRequested` and window close, terminate then wait for the owned child; after timeout, force-kill only that recorded PID.

```rust
pub struct ReadySidecar { pub base_url: Url, pub session: SecretString, pub child: Child }
pub fn stop_sidecar(sidecar: &mut ReadySidecar) -> io::Result<()> { sidecar.child.kill()?; sidecar.child.wait()?; Ok(()) }
```

- [ ] **Step 4: Run lifecycle tests with a fake sidecar executable**

Run: `cargo test --manifest-path src-tauri/Cargo.toml --test sidecar`

Expected: PASS; malformed/non-loopback readiness fails closed, retry replaces only owned child, and test confirms termination.

- [ ] **Step 5: Commit**

```bash
git add src-tauri/src/sidecar.rs src-tauri/src/state.rs src-tauri/src/main.rs src-tauri/tauri.conf.json tests/tauri/sidecar.rs
git commit -m "feat: manage authenticated Python sidecar lifecycle"
```

### Task 3: Enforce one instance and one main window

**Files:**
- Modify: `src-tauri/Cargo.toml`, `src-tauri/src/main.rs`, `tests/tauri/sidecar.rs`

**Interfaces:**
- Produces: Tauri single-instance plugin behavior: a second launch focuses/unminimizes the existing main window and makes no new sidecar launch.

- [ ] **Step 1: Write the failing duplicate-launch behavior test**

```rust
#[test]
fn second_launch_requests_focus_without_constructing_sidecar() {
    let mut calls = FakeLaunchActions::default();
    handle_second_instance(&mut calls);
    assert_eq!(calls.focuses, 1);
    assert_eq!(calls.sidecar_starts, 0);
}
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `cargo test --manifest-path src-tauri/Cargo.toml --test sidecar second_launch`

Expected: FAIL because duplicate-launch handler is absent.

- [ ] **Step 3: Add the Tauri 2 single-instance plugin and extracted handler**

Register the single-instance plugin before application setup. Its callback finds main window label `main`, calls show/unminimize/set_focus, and has no sidecar construction code. Keep `handle_second_instance` behind a tiny trait so Rust test uses a fake without launching macOS UI.

- [ ] **Step 4: Run focused tests and manual duplicate launch**

Run: `cargo test --manifest-path src-tauri/Cargo.toml --test sidecar && open -na "RepoBrief"`

Expected: Rust tests PASS; manual second open focuses one window and task count remains one.

- [ ] **Step 5: Commit**

```bash
git add src-tauri/Cargo.toml src-tauri/src/main.rs tests/tauri/sidecar.rs
git commit -m "feat: enforce single-instance desktop shell"
```

### Task 4: Provide a minimal, non-persistent frontend bridge for backend initialization and retry

**Files:**
- Create: `src-tauri/src/commands.rs`, `frontend/src/bridge/tauri.ts`, `frontend/tests/tauri-bridge.test.ts`
- Modify: `src-tauri/src/main.rs`, `frontend/src/bridge/desktop.ts`

**Interfaces:**
- Produces: `desktop.initializeApi() -> { baseUrl, session }`, `desktop.retryBackend()`, `desktop.backendStatus()` consumed only by `frontend/src/bridge/desktop.ts`.

- [ ] **Step 1: Write a failing bridge-memory test**

```ts
it("passes initialization credentials to ApiClient without browser storage", async () => {
  const bridge = fakeTauriBridge({ baseUrl: "http://127.0.0.1:43123/api/v1", session: "ephemeral" });
  await initializeDesktopApi(bridge);
  expect(localStorage.length).toBe(0);
  expect(sessionStorage.length).toBe(0);
});
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd frontend && npm run test -- tests/tauri-bridge.test.ts`

Expected: FAIL because Tauri bridge adapter is absent.

- [ ] **Step 3: Implement narrow initialization commands**

Expose a Tauri command that returns the current base URL/session only to the loaded internal window and only while the sidecar is ready. The frontend stores the return only in the module-private API client configuration. `retryBackend` has no parameters and calls Rust-owned lifecycle code. Do not expose generic `invoke`, process ID, command execution, filesystem roots, full diagnostics, or token APIs. Browser fallback remains unavailable/degraded as defined by the React plan.

- [ ] **Step 4: Run bridge and frontend regression tests**

Run: `cd frontend && npm run test -- tests/tauri-bridge.test.ts tests/routes.test.tsx && npm run typecheck`

Expected: PASS; a refresh can reinitialize in memory and no browser storage key is created.

- [ ] **Step 5: Commit**

```bash
git add src-tauri/src/commands.rs src-tauri/src/main.rs frontend/src/bridge frontend/tests/tauri-bridge.test.ts
git commit -m "feat: bridge Tauri sidecar session to React"
```

### Task 5: Add least-privilege dialogs, export saving, and external-link confirmation

**Files:**
- Create: `src-tauri/src/security.rs`, `tests/tauri/commands.rs`
- Modify: `src-tauri/src/commands.rs`, `src-tauri/capabilities/default.json`, `frontend/src/bridge/desktop.ts`

**Interfaces:**
- Produces: `select_workspace()`, `save_export(source_artifact_id)`, `confirm_and_open_https(url)`, and `redact_diagnostic(text)`.

- [ ] **Step 1: Write failing command-validation tests**

```rust
#[test]
fn external_link_rejects_credentials_non_https_and_non_github_hosts() {
    for value in ["file:///tmp/x", "https://user:pass@github.com/a", "https://example.com/"] {
        assert!(validated_external_url(value).is_err());
    }
    assert!(validated_external_url("https://github.com/pallets/markupsafe").is_ok());
}
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cargo test --manifest-path src-tauri/Cargo.toml --test commands`

Expected: FAIL because commands/security validation are absent.

- [ ] **Step 3: Implement precise permissions and commands**

Use only the dialog and opener capabilities required for explicit file/folder choice and save/open. `select_workspace` returns a canonical writable directory after rejecting app bundle paths. `save_export` takes an opaque backend-provided export ID, streams from authenticated loopback API, and uses a user-selected save destination; it never accepts a source path. `confirm_and_open_https` validates `https://github.com/<owner>/<repo>` or an explicitly approved GitHub documentation path, asks for a visible React confirmation first, then uses the system opener. Diagnostic redaction removes session strings, bearer values, home/workspace absolute prefixes, and lines beyond a bounded length.

- [ ] **Step 4: Run Rust and bridge checks**

Run: `cargo test --manifest-path src-tauri/Cargo.toml --test commands && cd frontend && npm run typecheck`

Expected: PASS; capability JSON has no blanket filesystem, shell, or process-execution permission.

- [ ] **Step 5: Commit**

```bash
git add src-tauri/src/security.rs src-tauri/src/commands.rs src-tauri/capabilities/default.json tests/tauri/commands.rs frontend/src/bridge/desktop.ts
git commit -m "feat: add constrained desktop file and link actions"
```

### Task 6: Run the PyInstaller one-file versus one-folder evidence spike

**Files:**
- Create: `scripts/build_sidecar.sh`, `scripts/verify_sidecar.sh`, `docs/preview/SIDECAR_SPIKE.md`, `tests/test_sidecar_package.py`
- Modify: `requirements-dev.txt`, `.gitignore`

**Interfaces:**
- Produces: measured decision record selecting exactly one PyInstaller artifact form and a reproducible command that puts a target-specific sidecar under `src-tauri/binaries/`.

- [ ] **Step 1: Write a failing packaged-sidecar test**

```python
def test_packaged_sidecar_starts_and_reports_loopback_readiness(tmp_path):
    result = subprocess.run(
        [str(packaged_sidecar()), "--port", "0", "--workspace", str(tmp_path)],
        env=session_env(),
        capture_output=True,
        text=True,
        timeout=20,
    )
    ready = json.loads(result.stdout.splitlines()[0])
    assert ready["host"] == "127.0.0.1"
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -m pytest tests/test_sidecar_package.py -q`

Expected: FAIL because no packaged backend artifact exists.

- [ ] **Step 3: Build and measure both forms on Apple Silicon**

Pin PyInstaller exactly in `requirements-dev.txt`. `build_sidecar.sh` creates an isolated build directory, runs `python -m PyInstaller` twice with the real `repobrief` server entry, collects pandas/Matplotlib data files, and produces `onefile` and `onedir` candidates. For each candidate, record cold-start time, ready time, basic health request, successful one-repository cached analysis, exit behavior, artifact size, quarantine-safe copied launch, and failure text. `verify_sidecar.sh` runs the packaged binary with an ephemeral workspace/session and asserts no token/session appears in output.

Select only the form that passes all correctness checks. Record command lines, machine/OS/architecture, Python/dependency versions, measurements, selected form, and rejected form’s concrete failure/penalty in `SIDECAR_SPIKE.md`. Configure Tauri external binary target naming for `aarch64-apple-darwin`; do not commit test data, sidecar build caches, or secrets.

- [ ] **Step 4: Run both packaging verification paths**

Run: `scripts/build_sidecar.sh && scripts/verify_sidecar.sh && python -m pytest tests/test_sidecar_package.py -q`

Expected: one selected artifact passes all checks; the evidence document explains the selection without guessing package weight/performance.

- [ ] **Step 5: Commit**

```bash
git add scripts/build_sidecar.sh scripts/verify_sidecar.sh docs/preview/SIDECAR_SPIKE.md tests/test_sidecar_package.py requirements-dev.txt src-tauri/tauri.conf.json .gitignore
git commit -m "build: validate packaged Python sidecar"
```

### Task 7: Configure the unsigned Apple-Silicon preview bundle and reproducible DMG

**Files:**
- Create: `scripts/package_preview_dmg.sh`, `tests/test_preview_package.py`, `docs/preview/TESTER_GUIDE.md`
- Modify: `src-tauri/tauri.conf.json`, `frontend/package.json`, `README.md`

**Interfaces:**
- Produces: a locally built `RepoBrief_<version>_aarch64.dmg` containing the app bundle and all selected sidecar assets.

- [ ] **Step 1: Write failing package-content tests**

```python
def test_preview_dmg_contains_app_and_no_updater_or_signing_claim(tmp_path):
    image = package_preview(tmp_path)
    listing = hdiutil_list(image)
    assert "RepoBrief.app" in listing
    assert "updater" not in listing.lower()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_preview_package.py -q`

Expected: FAIL because no preview DMG build script exists.

- [ ] **Step 3: Implement deterministic local packaging**

Make `package_preview_dmg.sh` first run frontend production build, sidecar verification, Rust release build for `aarch64-apple-darwin`, bundle inspection, and then create a DMG with `hdiutil`. Fail if architecture is not `arm64`, if a sidecar is absent, if app version lacks `-preview.`, or if an updater/signing/notarization claim appears in metadata/documentation. The script must never run signing/notarization commands. Tester guide identifies it as an unsigned invited preview, gives accurate Gatekeeper instructions, states manual update policy, and states how to uninstall by moving the app to Trash plus optionally removing the user-chosen workspace.

- [ ] **Step 4: Run package verification**

Run: `scripts/package_preview_dmg.sh && python -m pytest tests/test_preview_package.py -q`

Expected: PASS; a DMG is produced locally and inspection confirms expected app/sidecar layout.

- [ ] **Step 5: Commit**

```bash
git add scripts/package_preview_dmg.sh tests/test_preview_package.py docs/preview/TESTER_GUIDE.md src-tauri/tauri.conf.json frontend/package.json README.md
git commit -m "build: package unsigned Apple Silicon preview"
```

### Task 8: Publish required preview disclosure, security, license, and privacy materials

**Files:**
- Create: `docs/preview/{INSTALL,PRIVACY,SECURITY,THIRD_PARTY_NOTICES}.md`, `tests/test_preview_docs.py`
- Modify: `README.md`, `CONTRIBUTING.md`

**Interfaces:**
- Produces: reviewable preview materials required before any invite-only distribution.

- [ ] **Step 1: Write failing disclosure tests**

```python
def test_preview_docs_name_unsigned_gatekeeper_zero_telemetry_and_private_security_channel():
    privacy = read("docs/preview/PRIVACY.md")
    security = read("docs/preview/SECURITY.md")
    assert "零遥测" in privacy and "本地" in privacy
    assert "私密" in security
    assert "Gatekeeper" in read("docs/preview/INSTALL.md")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_preview_docs.py -q`

Expected: FAIL because preview documents are absent.

- [ ] **Step 3: Write truthful delivery materials**

`PRIVACY.md` describes local task/evidence storage, GitHub public API requests, optional Keychain token, default zero telemetry, no account/cloud sync, diagnostics scope/preview, and export exclusions. `SECURITY.md` gives the private feedback destination selected by the project owner, scope, what not to include, and response expectation without promising a public bounty. `THIRD_PARTY_NOTICES.md` lists every shipped runtime/library/version/license/source based on lockfiles and cargo metadata. `INSTALL.md` explains unsigned status and never tells users to globally disable Gatekeeper. All materials state that source remains private and preview distribution is authorized only to invitees.

- [ ] **Step 4: Run content and dependency-license checks**

Run: `python -m pytest tests/test_preview_docs.py -q && cargo metadata --manifest-path src-tauri/Cargo.toml --format-version 1 > /tmp/repobrief-cargo-metadata.json`

Expected: PASS; notices reconcile with Python, npm, and Cargo dependencies.

- [ ] **Step 5: Commit**

```bash
git add docs/preview README.md CONTRIBUTING.md tests/test_preview_docs.py
git commit -m "docs: add desktop preview disclosures"
```

### Task 9: Measure benchmark limits and execute clean-machine preview smoke checks

**Files:**
- Create: `scripts/{benchmark_preview,smoke_preview}.sh`, `docs/preview/BENCHMARKS.md`, `tests/test_preview_smoke_script.py`
- Modify: `repobrief/application/desktop/models.py`, `docs/desktop-data-layout.md`, `docs/preview/TESTER_GUIDE.md`

**Interfaces:**
- Produces: versioned, measured resource-limit configuration and an executable acceptance record for launch → analyze → report → export → exit → uninstall.

- [ ] **Step 1: Write failing benchmark evidence test**

```python
def test_benchmark_record_has_machine_scope_measurements_and_frozen_limits():
    record = read("docs/preview/BENCHMARKS.md")
    for heading in [
        "Apple Silicon",
        "8 GB",
        "启动",
        "历史打开",
        "取消",
        "峰值内存",
        "磁盘",
        "任务时间",
        "冻结限制",
    ]:
        assert heading in record
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_preview_smoke_script.py -q`

Expected: FAIL because benchmark/acceptance assets are absent.

- [ ] **Step 3: Measure before freezing values**

Run benchmark script on an Apple Silicon Mac with 8 GB RAM against documented small/medium/large public-repository fixtures and an offline historical snapshot. Capture app cold start, archive open, task creation/preflight, task completion/cancel latency, peak resident memory, workspace/DMG disk use, task time, and sidecar exit. Only after data exists, put exact measured limits and fixture/version/date into `BENCHMARKS.md`, encode the same versioned values in the desktop budget configuration, and add unit tests for enforcement. Do not label a result as universal performance; identify it as preview baseline measurement.

`smoke_preview.sh` performs: fresh DMG mount/copy; launch; sidecar health; create one task; verify stages; open report; export evidence; quit; assert sidecar PID no longer exists; remove app; verify workspace is retained until user explicitly removes it. It must emit a pass/fail summary without token/absolute-path leakage.

- [ ] **Step 4: Run measured verification on the target machine**

Run: `scripts/benchmark_preview.sh && scripts/smoke_preview.sh && python -m pytest tests/test_preview_smoke_script.py -q`

Expected: actual measurements are documented, limits match code, and all install/use/exit/uninstall checks pass on the target Apple-Silicon Mac.

- [ ] **Step 5: Commit**

```bash
git add scripts/benchmark_preview.sh scripts/smoke_preview.sh docs/preview/BENCHMARKS.md tests/test_preview_smoke_script.py repobrief/application/desktop/models.py docs/desktop-data-layout.md docs/preview/TESTER_GUIDE.md
git commit -m "test: benchmark and smoke test desktop preview"
```

### Task 10: Add tiered CI and the preview-candidate release gate

**Files:**
- Create: `.github/workflows/preview-candidate.yml`, `docs/preview/RELEASE_CHECKLIST.md`
- Modify: `.github/workflows/quality.yml`, `README.md`

**Interfaces:**
- Produces: per-PR fast checks, main/daily build/license checks, and an explicitly manual preview-candidate checklist; no automatic public release/upload.

- [ ] **Step 1: Write a failing workflow/checklist assertion**

```python
def test_preview_candidate_requires_manual_clean_machine_and_does_not_publish():
    workflow = read(".github/workflows/preview-candidate.yml")
    checklist = read("docs/preview/RELEASE_CHECKLIST.md")
    assert "workflow_dispatch" in workflow
    assert "upload" not in workflow.lower()
    assert "干净的 Apple Silicon Mac" in checklist
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_preview_docs.py::test_preview_candidate_requires_manual_clean_machine_and_does_not_publish -q`

Expected: FAIL because workflow/checklist are absent.

- [ ] **Step 3: Implement tiered quality gates**

Update PR workflow to run Python checks, OpenAPI regeneration, frontend lockfile/type/component checks, and Rust format/clippy/test. Add scheduled/main workflow jobs for dependency audit/license inventory and unsigned macOS build verification. `preview-candidate.yml` is manually dispatched, builds but does not upload or publish, and emits an artifact only within the private CI context if project policy permits. The release checklist requires all automated checks plus manual sidecar start/stop, unsigned install, real GitHub repository run, exit/orphan test, uninstall, privacy/notices/security review, and clean-machine Apple-Silicon results. It explicitly prohibits claiming signed/notarized/autoupdating release status.

- [ ] **Step 4: Run all local quality gates before the review gate**

Run:

```bash
python -m pip check
python -m pytest -q
python -m ruff check .
python -m ruff format --check .
cd frontend && npm ci && npm run generate:api && npm run typecheck && npm run test && npm run build
cargo fmt --manifest-path src-tauri/Cargo.toml --check
cargo clippy --manifest-path src-tauri/Cargo.toml -- -D warnings
cargo test --manifest-path src-tauri/Cargo.toml
```

Expected: all commands exit 0 before a human follows the preview-candidate checklist.

- [ ] **Step 5: Commit**

```bash
git add .github/workflows/quality.yml .github/workflows/preview-candidate.yml docs/preview/RELEASE_CHECKLIST.md README.md tests/test_preview_docs.py
git commit -m "ci: add desktop preview candidate gates"
```

## Self-Review

- Spec coverage: Tasks 1–5 implement Tauri 2, one window/instance, sidecar lifecycle, local session boundary, explicit native operations, degraded/retry behavior, and least privilege. Tasks 6–10 implement the undecided packaging spike, unsigned DMG, required disclosure, measured Apple-Silicon baseline, manual preview acceptance, and tiered CI without silently adding signing/notarization/updater work.
- Placeholder scan: the user-approved undecided points—PyInstaller form, performance limits, minimum macOS version, and private security destination—are measured or supplied by project ownership before external preview. The plan does not invent their outcomes.
- Type consistency: `ReadySidecar`, `AppState`, desktop bridge `initializeApi/retryBackend`, opaque export IDs, and backend sidecar readiness JSON are named before use and match the preceding backend/frontend plans.
