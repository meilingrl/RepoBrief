# Dossier React Interface Implementation Plan

> **Historical full-preview plan, not a current checklist.** No `frontend/` implementation exists
> on the current baseline. Preserve its accessibility, fact-rendering, credential and path-safety
> constraints, but select only the components needed for the vertical increment in
> `docs/next-iteration.md`; do not scaffold every page before a usable flow exists.
>
> The original checkboxes, task order and commit commands below are retained as historical
> evidence. Do not execute them without a newly approved, vertically scoped implementation plan.

**Goal:** Build the Chinese-first, accessible “档案室” React interface that lets a user create, follow, inspect, verify, and export the factual research snapshots supplied by the desktop backend.

**Architecture:** The frontend is a standalone React + TypeScript + Vite single-page application organized by user-facing feature, not by backend table. A generated OpenAPI type layer and a single session-scoped API client isolate HTTP/SSE from components; route components render backend facts and never calculate repository metrics, read local paths, run shell commands, or store credentials. Theme tokens and primitive components make the archive visual language consistent without a generic SaaS dashboard shell.

**Tech Stack:** React, TypeScript, Vite, React Router, OpenAPI TypeScript generator, native `fetch`/`EventSource` abstraction, Vitest, React Testing Library, Playwright, CSS custom properties, system fonts.

**Spec:** `docs/superpowers/specs/2026-09-06-desktop-preview-design.md`; depends on `docs/superpowers/plans/2026-09-06-desktop-backend-foundation.md` having produced `docs/api/openapi.json` and `/api/v1`.

## Global Constraints

- UI language and report-facing labels are Simplified Chinese; isolate every user-facing string in a typed local message module for future i18n.
- Preserve the “档案室/Dossier” direction: warm paper ground, dark ink, serif display hierarchy, monospace metadata, integrity stamp, editorial reading sequence. Do not introduce a generic left-nav analytics dashboard.
- Use accessible semantic HTML, visible keyboard focus, skip navigation, text labels beside all status color, meaningful alt text, 200% zoom-safe layout, and contrast-compliant tokens.
- React renders data returned by `/api/v1` only. It has no filesystem, shell, GitHub-token, metric-calculation, arbitrary-URL, or arbitrary-artifact-path access.
- Never replace `unknown`, `partial`, `unavailable`, or `unverified` with numeric zero or a green success state.
- Only one active task exists. The page must remain useful when the sidecar is unavailable: history remains browsable while “开始研究” explains why creation is disabled and exposes a retry action.
- SSE lists factual phases/retries/cancellation only; never show a fabricated percentage or ETA.
- External links require the application confirmation flow supplied by the Tauri plan; the React layer does not call `window.open` directly.
- Do not add accounts, cloud sync, private repositories, PR analysis, multi-repo comparison, scoring, AI summaries, browser-extension behavior, plugin execution, or an updater.

---

## Planned File Structure

```text
frontend/
├── src/
│   ├── main.tsx                       # bootstrap only
│   ├── app/App.tsx                    # router, shell, query/error boundaries
│   ├── app/routes.tsx                 # archive, research, report, detail, settings routes
│   ├── api/{client,events,types}.ts    # generated types and session-scoped transport
│   ├── bridge/desktop.ts               # narrow optional Tauri bridge facade
│   ├── i18n/zh-CN.ts                  # all visible Chinese copy
│   ├── design/{tokens.css,global.css}  # dossier tokens, reset, focus/reduced motion
│   ├── components/                     # focused primitive components
│   └── features/
│       ├── archive/                    # shelf search/filter/dossier cards
│       ├── research/                   # form, preflight, activity log, cancellation
│       ├── report/                     # editorial report chapters and completeness
│       ├── snapshot/                   # manifest, integrity, assets, export/delete
│       └── settings/                   # workspace, token status, diagnostics preference
├── tests/{setup,api,archive,research,report,snapshot,settings}.test.tsx
├── e2e/{archive,research,accessibility}.spec.ts
├── package.json, package-lock.json, vite.config.ts, tsconfig.json
└── index.html
docs/ui/dossier-style-guide.md
```

### Task 1: Scaffold the independently buildable React/TypeScript application

**Files:**
- Create: `frontend/` Vite React-TypeScript project, `frontend/vitest.config.ts`, `frontend/src/app/App.tsx`, `frontend/src/i18n/zh-CN.ts`, `frontend/tests/setup.ts`
- Modify: `.gitignore`, `README.md`

**Interfaces:**
- Produces: `npm run dev`, `npm run build`, `npm run test`, and `npm run typecheck` commands from `frontend/`.
- Consumes: no backend at this task; a test-time fake API provider is used.

- [ ] **Step 1: Write a failing smoke test before the application exists**

```tsx
import { render, screen } from "@testing-library/react";
import { App } from "../src/app/App";

it("renders the archive landing landmark", () => {
  render(<App />);
  expect(screen.getByRole("main", { name: "档案架" })).toBeVisible();
});
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `cd frontend && npm run test -- tests/app.test.tsx`

Expected: FAIL because the frontend project and `App` do not exist.

- [ ] **Step 3: Scaffold and lock dependencies**

Create the Vite `react-ts` template, add exact lockfile-resolved development dependencies for Vitest, Testing Library, jsdom, ESLint/TypeScript checking, and Playwright. Do not use a hosted font or CDN. Define scripts:

```json
{
  "scripts": {
    "dev": "vite",
    "build": "tsc -b && vite build",
    "typecheck": "tsc -b --pretty false",
    "test": "vitest run",
    "test:watch": "vitest",
    "e2e": "playwright test"
  }
}
```

Export `MESSAGES` from `zh-CN.ts` and render a semantic `<main aria-label={MESSAGES.archive.title}>` in `App`. Add `frontend/node_modules`, `frontend/dist`, and Playwright result folders to `.gitignore` while retaining `package-lock.json`.

- [ ] **Step 4: Run the frontend quality baseline**

Run: `cd frontend && npm ci && npm run typecheck && npm run test && npm run build`

Expected: all commands exit 0 and the source build contains no remote resource dependency.

- [ ] **Step 5: Commit**

```bash
git add frontend .gitignore README.md
git commit -m "build: scaffold dossier React application"
```

### Task 2: Generate the OpenAPI type boundary and session-scoped API client

**Files:**
- Create: `frontend/src/api/types.ts`, `frontend/src/api/client.ts`, `frontend/src/api/events.ts`, `frontend/tests/api.test.ts`
- Modify: `frontend/package.json`

**Interfaces:**
- Consumes: `../docs/api/openapi.json` from the backend plan.
- Produces: `ApiClient` methods `health`, `listTasks`, `createTask`, `cancelTask`, `listSnapshots`, `snapshotDetail`, `exportSnapshot`, `settings`, and `subscribeTaskEvents`.

- [ ] **Step 1: Write failing contract/client tests**

```ts
it("sends the session only from module memory and maps structured errors", async () => {
  const fetcher = vi.fn().mockResolvedValue(jsonResponse({ code: "active_task" }, 409));
  const client = createApiClient({ baseUrl: "http://127.0.0.1:9999/api/v1", session: "memory-only", fetcher });
  await expect(client.createTask(validTask())).rejects.toMatchObject({ code: "active_task" });
  expect(fetcher.mock.calls[0][1]?.headers).toMatchObject({ "X-RepoBrief-Session": "memory-only" });
});
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd frontend && npm run test -- tests/api.test.ts`

Expected: FAIL because the API client is absent.

- [ ] **Step 3: Implement generated types and one transport adapter**

Add `openapi-typescript` as an exact dev dependency and script:

```json
"generate:api": "openapi-typescript ../docs/api/openapi.json -o src/api/types.ts"
```

Use a module-private `ApiClientConfig`, never localStorage/sessionStorage. Define `ApiError` with `status`, `code`, and Chinese-safe message. `client.ts` must construct every path from opaque route parameters through `encodeURIComponent`, accept only typed request payloads, and parse JSON using the generated schema keys. `events.ts` must use a testable `EventSourceFactory`, persist only the last sequence in React component state, reconnect after a network close, and ask `getTask(id)` for durable state after reconnect.

- [ ] **Step 4: Verify generated contract and client**

Run:

```bash
cd frontend
npm run generate:api
git diff --exit-code -- src/api/types.ts
npm run typecheck
npm run test -- tests/api.test.ts
```

Expected: PASS; no component imports `fetch` or `EventSource` directly.

- [ ] **Step 5: Commit**

```bash
git add frontend/package.json frontend/package-lock.json frontend/src/api frontend/tests/api.test.ts
git commit -m "feat: add typed desktop API client"
```

### Task 3: Establish dossier design tokens, accessibility primitives, and app shell

**Files:**
- Create: `frontend/src/design/tokens.css`, `frontend/src/design/global.css`, `frontend/src/components/{SkipLink,PageHeader,StatusStamp,MetadataLine,EmptyState,ErrorNotice}.tsx`, `frontend/tests/design.test.tsx`, `docs/ui/dossier-style-guide.md`
- Modify: `frontend/src/main.tsx`, `frontend/src/app/App.tsx`

**Interfaces:**
- Produces: `StatusStamp({ state, label })`, `MetadataLine`, `PageHeader`, and semantic landmarks reused by every route.

- [ ] **Step 1: Write failing semantic/color-independent tests**

```tsx
it("labels a partial status in text instead of relying on color", () => {
  render(<StatusStamp state="partial" label="部分完成" />);
  expect(screen.getByText("部分完成")).toBeVisible();
  expect(screen.getByLabelText("完整性：部分完成")).toBeVisible();
});
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd frontend && npm run test -- tests/design.test.tsx`

Expected: FAIL because design primitives are absent.

- [ ] **Step 3: Implement the archive visual system**

Define CSS variables for paper (`--paper`), ruled card surface, ink, muted ink, focus ring, success/partial/failure/unverified states, spacing, and type scales. Use `ui-serif, Georgia, "Times New Roman", serif` for display and `ui-monospace, SFMono-Regular, Menlo, monospace` for metadata. Add `:focus-visible`, `prefers-reduced-motion`, visually-hidden text, a skip link to `#main-content`, and no color-only state. The shell contains a compact top masthead, archive-oriented route navigation, and a responsive single-column reading canvas; it must not render charts-as-dashboard cards.

- [ ] **Step 4: Run component and accessibility checks**

Run: `cd frontend && npm run test -- tests/design.test.tsx && npm run build`

Expected: PASS; styles use no remote fonts, no inaccessible outline reset, and status always includes text.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/design frontend/src/components frontend/src/main.tsx frontend/src/app/App.tsx frontend/tests/design.test.tsx docs/ui/dossier-style-guide.md
git commit -m "feat: establish dossier visual system"
```

### Task 4: Add route definitions and backend/sidecar availability state

**Files:**
- Create: `frontend/src/app/routes.tsx`, `frontend/src/app/AppProviders.tsx`, `frontend/src/bridge/desktop.ts`, `frontend/tests/routes.test.tsx`
- Modify: `frontend/src/app/App.tsx`

**Interfaces:**
- Produces routes `/`, `/research`, `/tasks/:taskId`, `/reports/:snapshotId`, `/snapshots/:snapshotId`, `/settings`; `useBackendAvailability()` and `useDesktopBridge()`.

- [ ] **Step 1: Write failing navigation/unavailable tests**

```tsx
it("keeps archive history reachable when the sidecar is unavailable", async () => {
  renderApp({ health: { available: false } }, "/research");
  expect(await screen.findByText("研究服务暂不可用")).toBeVisible();
  expect(screen.getByRole("link", { name: "返回档案架" })).toBeVisible();
  expect(screen.getByRole("button", { name: "开始研究" })).toBeDisabled();
});
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd frontend && npm run test -- tests/routes.test.tsx`

Expected: FAIL because router/providers are absent.

- [ ] **Step 3: Implement routes and a narrow desktop bridge facade**

Use React Router route objects and an error element that retains header/nav. `desktop.ts` exports only `retryBackend`, `selectWorkspace`, `confirmExternalLink`, and `saveExport`; its browser fallback returns typed `DesktopBridgeUnavailable`, never accesses Tauri globals at module import time. Health polling is bounded to page focus/retry actions; store resulting availability only in React memory. Keep an archive route available without current health success.

- [ ] **Step 4: Run routing suite**

Run: `cd frontend && npm run test -- tests/routes.test.tsx && npm run typecheck`

Expected: PASS; all six routes resolve and degraded mode never claims a task can start.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/app frontend/src/bridge frontend/tests/routes.test.tsx
git commit -m "feat: add dossier routes and backend availability"
```

### Task 5: Implement the archive shelf and task-history filtering

**Files:**
- Create: `frontend/src/features/archive/{ArchivePage,ArchiveFilters,DossierCard,useArchive}.tsx`, `frontend/tests/archive.test.tsx`

**Interfaces:**
- Consumes: typed `ApiClient.listTasks()` result.
- Produces: archive search/filter state for repository, terminal status, and date range; links use only task/snapshot IDs.

- [ ] **Step 1: Write failing shelf tests**

```tsx
it("filters dossier cards by repository and shows integrity text", async () => {
  renderApp({ tasks: [task({ repository: "pallets/markupsafe", state: "partial" })] });
  await userEvent.type(screen.getByLabelText("筛选仓库"), "markupsafe");
  expect(screen.getByText("pallets/markupsafe")).toBeVisible();
  expect(screen.getByText("部分完成")).toBeVisible();
});
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd frontend && npm run test -- tests/archive.test.tsx`

Expected: FAIL because archive feature components are absent.

- [ ] **Step 3: Implement an editorial archive shelf**

Render each task as a dossier card with repository title, scope, collected date, terminal stamp, completeness line, and one contextual link: active task → research log; terminal task with snapshot → report. Default sort is newest task date. Filter controls use visible labels and retain results in URL query parameters but never expose secret/backend path data. Empty archive provides a single “开始第一份研究” call to action.

- [ ] **Step 4: Run archive tests**

Run: `cd frontend && npm run test -- tests/archive.test.tsx && npm run build`

Expected: PASS; no metric recomputation or raw artifact path is present in the DOM.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/features/archive frontend/tests/archive.test.tsx
git commit -m "feat: add dossier archive shelf"
```

### Task 6: Implement the research form, preflight disclosure, and cancellation confirmation

**Files:**
- Create: `frontend/src/features/research/{ResearchPage,ResearchForm,AdvancedScope,PreflightSummary,CancelDialog}.tsx`, `frontend/tests/research.test.tsx`

**Interfaces:**
- Consumes: `ApiClient.createTask()` structured validation/active-task errors.
- Produces: a typed create-task payload and navigation to `/tasks/:taskId` on HTTP 202.

- [ ] **Step 1: Write failing submission tests**

```tsx
it("submits the default 12-month scope and shows server validation without guessing", async () => {
  const api = mockApi({ createTask: vi.fn().mockRejectedValue({ code: "invalid_repository", message: "仓库地址无效" }) });
  renderResearch(api);
  await userEvent.type(screen.getByLabelText("公开 GitHub 仓库"), "bad/path/extra");
  await userEvent.click(screen.getByRole("button", { name: "开始研究" }));
  expect(await screen.findByText("仓库地址无效")).toBeVisible();
  expect(api.createTask).toHaveBeenCalledWith(expect.objectContaining({ budget_choice: "recommended" }));
});
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd frontend && npm run test -- tests/research.test.tsx`

Expected: FAIL because research components are absent.

- [ ] **Step 3: Implement form and honest preflight UI**

Present an input for `owner/repo` or supported repository URL, default range copy “最近 12 个月（UTC）”, and a collapsed advanced section for branch, dates, and budget choice. Client validation only rejects obvious empty/invalid date ordering; the backend remains authoritative. Before submit, state that actual free disk, network/rate-limit conditions, selected budget, and any triggered limits will be recorded in the dossier. Cancellation opens a modal explaining that confirmed cancellation publishes no complete snapshot; only call `cancelTask` after explicit confirmation.

- [ ] **Step 4: Run research component tests**

Run: `cd frontend && npm run test -- tests/research.test.tsx && npm run typecheck`

Expected: PASS; one active-task error provides a link to the active research record.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/features/research frontend/tests/research.test.tsx
git commit -m "feat: add research creation and cancellation UI"
```

### Task 7: Implement the factual research record and SSE recovery behavior

**Files:**
- Create: `frontend/src/features/research/{ResearchLog,TaskStageList,useTaskEvents}.tsx`
- Modify: `frontend/tests/research.test.tsx`

**Interfaces:**
- Consumes: `ApiClient.getTask`, `ApiClient.subscribeTaskEvents`, and persisted event sequences.
- Produces: chronological real event log with terminal state navigation.

- [ ] **Step 1: Write failing reconnect test**

```tsx
it("reloads durable task state after an event connection closes", async () => {
  const api = mockApi({ getTask: vi.fn().mockResolvedValue(task({ state: "partial" })) });
  renderTaskLog(api);
  eventSourceFactory.latest().closeWithError();
  expect(await screen.findByText("部分完成")).toBeVisible();
  expect(api.getTask).toHaveBeenCalled();
  expect(screen.queryByText(/%/)).not.toBeInTheDocument();
});
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd frontend && npm run test -- tests/research.test.tsx`

Expected: FAIL because `ResearchLog` is absent.

- [ ] **Step 3: Implement phase/event presentation**

Map backend phases to Chinese labels: input validation, repository information, Commit/Issue/Release collection, analysis, artifact generation, publish, retry, and terminal state. Render event timestamp and concise factual detail in monospace metadata. Do not map phases to numbers, a progress bar percentage, or an ETA. On reconnect/reload, fetch task state and replay new events by sequence; show “连接已恢复，已以任务记录为准同步” only when that actually happens.

- [ ] **Step 4: Run event and route suites**

Run: `cd frontend && npm run test -- tests/research.test.tsx tests/routes.test.tsx`

Expected: PASS; terminal task transitions to its report/detail link and cancellation does not imply successful publication.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/features/research frontend/tests/research.test.tsx
git commit -m "feat: add truthful research activity log"
```

### Task 8: Implement the editorial factual report reader

**Files:**
- Create: `frontend/src/features/report/{ReportPage,ReportCover,CompletenessSummary,MetricChapter,Methodology}.tsx`, `frontend/tests/report.test.tsx`

**Interfaces:**
- Consumes: report/snapshot DTO and explicit artifact URLs from the API client.
- Produces: cover → scope/completeness → facts → Commit/Issue/Release → methodology/limits → evidence sequence.

- [ ] **Step 1: Write failing report-order/unknown-value tests**

```tsx
it("renders report chapters in dossier order and never changes unavailable into zero", () => {
  renderReport(snapshot({ datasets: [{ name: "releases", status: "unavailable" }] }));
  expect(headings()).toEqual(["研究档案", "范围与完整性", "事实概览", "Commit", "Issue", "Release", "方法与限制", "证据"]);
  expect(screen.getByText("未获取到数据")).toBeVisible();
  expect(screen.queryByText("0 个 Release")).not.toBeInTheDocument();
});
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd frontend && npm run test -- tests/report.test.tsx`

Expected: FAIL because report components are absent.

- [ ] **Step 3: Implement report reader components**

Use backend-provided facts and artifact metadata only. Create a cover with repository, branch, UTC scope, collected time, source, and integrity stamp. Present full/partial/unavailable data in text each time a chapter references it. Images receive Chinese alt text taken from a safe local artifact descriptor; Markdown is rendered through a sanitizer with raw HTML disabled. “方法与限制” displays collector/analyzer/manifest versions, declared definitions, actual budget, and triggered limits—never a quality score or adoption conclusion.

- [ ] **Step 4: Run report tests and build**

Run: `cd frontend && npm run test -- tests/report.test.tsx && npm run build`

Expected: PASS; no raw external HTML executes and source metric values are not recomputed in the component tree.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/features/report frontend/tests/report.test.tsx
git commit -m "feat: add dossier factual report reader"
```

### Task 9: Implement snapshot detail, integrity, export, deletion, and settings pages

**Files:**
- Create: `frontend/src/features/snapshot/{SnapshotPage,IntegrityPanel,ArtifactList,ExportDialog,DeleteSnapshotDialog}.tsx`, `frontend/src/features/settings/{SettingsPage,WorkspaceSettings,TokenStatus,DiagnosticsSettings}.tsx`, `frontend/tests/{snapshot,settings}.test.tsx`

**Interfaces:**
- Consumes: snapshot detail/verify/export/delete-preview/delete and settings/token-status APIs plus the desktop bridge.
- Produces: routes that only refer to opaque snapshot IDs and selected desktop actions.

- [ ] **Step 1: Write failing integrity/delete/settings tests**

```tsx
it("shows an unverified snapshot as readable but warns before export", async () => {
  renderSnapshot(mockApi({ verifySnapshot: vi.fn().mockResolvedValue({ state: "unverified" }) }));
  expect(await screen.findByText("完整性未通过校验" )).toBeVisible();
  expect(screen.getByRole("button", { name: "导出证据包" })).toBeEnabled();
});

it("requires impact preview before deletion", async () => {
  renderSnapshot(mockApi({ deletePreview: vi.fn().mockResolvedValue({ file_count: 8, reclaimable_bytes: 1200 }) }));
  await userEvent.click(screen.getByRole("button", { name: "移入可恢复位置" }));
  expect(await screen.findByText("8 个文件" )).toBeVisible();
});
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd frontend && npm run test -- tests/snapshot.test.tsx tests/settings.test.tsx`

Expected: FAIL because snapshot/settings feature components are absent.

- [ ] **Step 3: Implement controlled evidence and settings pages**

Display manifest fields, hash verification state, raw/processed/chart/report artifact list, and export. Export calls API for a prepared opaque artifact then asks `desktop.saveExport`; it does not display a filesystem path. Delete calls preview first, then has the user explicitly confirm recoverable movement. Settings displays token configured/not configured only, workspace selection through bridge, diagnostic preference, and exact privacy copy; it never renders a token input value after submission or browser-persistent preference.

- [ ] **Step 4: Run detail/settings tests**

Run: `cd frontend && npm run test -- tests/snapshot.test.tsx tests/settings.test.tsx && npm run typecheck`

Expected: PASS; unverified remains readable, deletion is recoverable, and secret text never appears.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/features/snapshot frontend/src/features/settings frontend/tests/snapshot.test.tsx frontend/tests/settings.test.tsx
git commit -m "feat: add snapshot evidence and settings pages"
```

### Task 10: Add browser-level accessibility and API-contract quality gates

**Files:**
- Create: `frontend/e2e/archive.spec.ts`, `frontend/e2e/research.spec.ts`, `frontend/e2e/accessibility.spec.ts`, `frontend/scripts/check-api-contract.mjs`
- Modify: `frontend/package.json`, `.github/workflows/quality.yml`, `README.md`

**Interfaces:**
- Produces: deterministic frontend CI commands that regenerate API types, typecheck, test components, build, and exercise critical keyboard flows with a mock backend.

- [ ] **Step 1: Write a failing keyboard-flow browser test**

```ts
test("keyboard user can start research and reach the activity record", async ({ page }) => {
  await page.goto("/");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await page.getByLabel("公开 GitHub 仓库").fill("pallets/markupsafe");
  await page.getByRole("button", { name: "开始研究" }).press("Enter");
  await expect(page.getByRole("main", { name: "研究记录" })).toBeVisible();
});
```

- [ ] **Step 2: Run the browser test to verify it fails**

Run: `cd frontend && npm run e2e -- e2e/accessibility.spec.ts`

Expected: FAIL until Playwright configuration/mocked server and the route are complete.

- [ ] **Step 3: Implement test server, contract check, and CI gates**

Configure Playwright to launch Vite against a deterministic mock `/api/v1`. `check-api-contract.mjs` runs the generator then exits nonzero if `src/api/types.ts` changed. Extend the quality workflow to cache npm by lockfile, run `npm ci`, contract check, typecheck, Vitest, production build, and focused Playwright suite. Document local commands and note that visual/desktop acceptance belongs to the Tauri plan.

- [ ] **Step 4: Run the complete frontend verification set**

Run:

```bash
cd frontend
npm ci
npm run generate:api
git diff --exit-code -- src/api/types.ts
npm run typecheck
npm run test
npm run build
npm run e2e
```

Expected: all commands exit 0; keyboard navigation, status text, degraded mode, create/cancel, report, integrity, export, and settings paths are covered.

- [ ] **Step 5: Commit**

```bash
git add frontend .github/workflows/quality.yml README.md
git commit -m "test: add dossier frontend quality gates"
```

## Self-Review

- Spec coverage: Tasks 3–9 implement every first-release page, dossier visual direction, text-accessible integrity, real-stage progress, offline/history behavior, evidence inspection, export, deletion, and settings. Tasks 1/2/10 establish the lockfile, generated OpenAPI contract, component/browser verification, and accessibility gates.
- Placeholder scan: package versions are locked by the committed lockfile; no remote visual assets, invented resource thresholds, or undefined route/service names are introduced. Tauri-specific capability and sidecar behavior is deliberately consumed through the narrow bridge and implemented in the next plan.
- Type consistency: `ApiClient`, `TaskResponse`, `SnapshotDetail`, typed errors, opaque IDs, `subscribeTaskEvents`, and `DesktopBridge` are introduced before any component uses them.
