# Persistent Task History Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 完全退出并重启内部 Tauri 应用后，从后端发现最近 50 条持久化任务并重新打开通过校验的报告。

**Architecture:** SQLite 负责有界排序读取，`TaskService` 暴露应用层查询，现有 FastAPI 会话边界提供固定上限摘要；React 将历史发现和任务详情阅读接起来。既有启动中断恢复、快照校验、固定产物读取、原生保存和 Tauri 生命周期保持各自所有权。

**Tech Stack:** Python 3.14、SQLite、FastAPI、pytest、Ruff、React 19、TypeScript、Vitest、Tauri 2、Rust。

**Spec:** [2026-10-12-persistent-task-history-design.md](../specs/2026-10-12-persistent-task-history-design.md)

## Global Constraints

- 仅 Apple Silicon macOS 内部开发版；不自动续跑或重跑。
- `GET /api/v1/tasks` 服务端固定返回最多 50 条，`updated_at DESC, id DESC`；不接受客户端排序、过滤或上限参数。
- 摘要字段固定为 `id`、`repository`、`state`、`created_at`、`updated_at`、`error`、`report_status`；报告状态为 `available | not_published | missing | invalid`。
- 列表不能成为报告授权；每次读取 Markdown 与产物继续经现有 manifest、哈希、固定产物名、会话和来源约束。
- 文档第 9.4 节的对外预览门槛独立；本计划不增加分页、搜索、筛选、删除、批量操作、快照对比、工作区切换、设置／Keychain、SSE／OpenAPI 或分发工作。
- 按 `CONTRIBUTING.md` 审查差异、相称验证与提交；每个任务一个独立可审查提交，不推送。

## 文件职责与接口图

| 文件 | 职责 |
| --- | --- |
| `repobrief/application/desktop/ports.py` | `TaskStore` 增加 `list_recent_tasks(limit: int) -> list[TaskRecord]` 端口 |
| `repobrief/adapters/desktop/sqlite_store.py` | SQL `ORDER BY updated_at DESC, id DESC LIMIT ?`，保留既有 `list_tasks()` |
| `repobrief/application/desktop/tasks.py` | `TaskService.list_recent(limit: int) -> list[TaskRecord]` |
| `repobrief/api/app.py` | 固定 50 条的 `GET /api/v1/tasks`，摘要和报告状态 |
| `src/api.ts` | `DesktopTaskSummary`、`DesktopReportStatus`、`DesktopApi.listTasks()` |
| `src/App.tsx`、`src/styles.css` | 空／错误／历史列表和详情打开，现有报告组件继续读取 |
| `tests/test_desktop_sqlite.py`、`tests/test_desktop_tasks.py` | 有界读取、排序和应用服务转发 |
| `tests/test_api.py` | 会话 API、快照缺失／损坏和固定字段 |
| `src/api.test.ts`、`src/App.test.tsx` | 类型化 client、新会话、报告与回归交互 |
| `tests/test_desktop_sidecar.py`、`src-tauri/src/lib.rs` | 既有启动与清理回归测试；只有发现真实缺陷才改生产代码 |

### Task 1: 有界持久化任务查询

**Files:** Modify `repobrief/application/desktop/ports.py`, `repobrief/adapters/desktop/sqlite_store.py`, `repobrief/application/desktop/tasks.py`; Test `tests/test_desktop_sqlite.py`, `tests/test_desktop_tasks.py`.

**Interfaces:** `TaskStore.list_recent_tasks(limit: int) -> list[TaskRecord]`; `TaskService.list_recent(limit: int) -> list[TaskRecord]`。调用者提供固定 50；存储验证 `1 <= limit <= 50`，拒绝 bool、零、负数及 51。内部关闭逻辑继续使用现有 `list_tasks()`。

- [ ] **Step 1: 先写失败测试。** 在 `tests/test_desktop_sqlite.py` 用现有 `task()` 辅助函数建 52 条持久化任务，为三条设置相同 `updated_at` 并比较 ID 降序；断言 `store.list_recent_tasks(50)` 恰好 50 条、顺序与 SQL 排序一致；参数化断言 `0, -1, 51, True` 被拒绝。另在 `tests/test_desktop_tasks.py` 的现有 `TaskService` fixture 中断言 `service.list_recent(50)` 返回持久化记录且不启动 worker。

```python
recent = store.list_recent_tasks(50)
assert len(recent) == 50
assert [(row.updated_at, row.id) for row in recent] == sorted(
    [(row.updated_at, row.id) for row in recent], reverse=True
)
assert {row.id for row in recent} == {row.id for row in all_rows[:50]}  # all_rows 已按相同排序
```

- [ ] **Step 2: 确认红灯。** 运行 `python -m pytest tests/test_desktop_sqlite.py tests/test_desktop_tasks.py -q`；预期新测试因 `list_recent_tasks`／`list_recent` 尚不存在而失败，既有测试保持通过。
- [ ] **Step 3: 实现最小查询。** 在端口声明精确签名；SQLite 在获取行前校验整数边界，并以绑定参数执行 `SELECT * FROM tasks ORDER BY updated_at DESC, id DESC LIMIT ?`；复用 `_task_from_row`。`TaskService.list_recent` 只调用该端口，不读取全部任务再切片，也不改动 `recover_startup()` 或 `shutdown()`。
- [ ] **Step 4: 确认绿灯与范围。** 运行 `python -m pytest tests/test_desktop_sqlite.py tests/test_desktop_tasks.py -q` 和 `python -m ruff check repobrief/application/desktop/ports.py repobrief/application/desktop/tasks.py repobrief/adapters/desktop/sqlite_store.py tests/test_desktop_sqlite.py tests/test_desktop_tasks.py`；检查新 SQL 在 `fetchall()` 前已 `LIMIT`，原 `list_tasks()` 行为未变。
- [ ] **Step 5: 提交。** 只暂存本任务五个文件，运行 `git diff --cached --check`，提交 `feat: add bounded recent task query`。记录 SHA。

### Task 2: 会话保护的历史摘要 API

**Files:** Modify `repobrief/api/app.py`; Test `tests/test_api.py`.

**Interfaces:** 消费 `TaskService.list_recent(50)` 与 `SnapshotService.verify(snapshot_id)`／`report(snapshot_id)`；生产 `GET /api/v1/tasks -> {"tasks": DesktopTaskSummary[]}`。`report_status` 由快照服务判断；无快照为 `not_published`，`verify` 为 `missing` 时是 `missing`，未通过校验或安全读取失败为 `invalid`，`report` 成功才是 `available`。

- [ ] **Step 1: 先写失败 API 测试。** 用 `api_client()` 测空列表返回 `{"tasks": []}`；创建 51 条不同时间的持久化任务，断言接口只返回最近 50 条、顺序正确、每项键集严格等于七个摘要字段且没有 `events`、`markdown`、路径。用 `controlled_report_result()` 建可用报告，用 `store.upsert_snapshot()` 关联；分别让测试替身的 `get_snapshot()` 返回 `None`、移走受控快照目录，并篡改已封存报告，断言 `missing`、`invalid`、`available` 与 `not_published`。在既有未授权来源与缺会话测试中加 `GET /api/v1/tasks`，断言 401／403／400 与已有路由一致。

```python
body = client.get("/api/v1/tasks", headers=desktop_headers()).json()
assert len(body["tasks"]) <= 50
assert set(body["tasks"][0]) == {
    "id", "repository", "state", "created_at", "updated_at", "error", "report_status"
}
assert "events" not in body["tasks"][0]
```

- [ ] **Step 2: 确认红灯。** 运行 `python -m pytest tests/test_api.py -q`；预期新 GET 路由测试失败，现有报告与产物测试通过。
- [ ] **Step 3: 实现最小 API。** 在 `create_api_app()` 添加静态 `GET /api/v1/tasks`，调用 `task_service.list_recent(50)`；从每个 `TaskRecord` 构造固定摘要，不调用 `_task_payload()`，不输出事件。使用 `SnapshotService.verify()` 区分缺失／损坏，并调用 `report()` 确认可安全读取；仅将预期的快照缺失／完整性错误转换成单项报告状态，其他服务错误保留显式失败，避免把失败伪装为空列表。沿用全局会话、Host、origin 中间件，不添加 query 控制项。
- [ ] **Step 4: 确认绿灯与边界。** 运行 `python -m pytest tests/test_api.py tests/test_desktop_snapshots.py -q` 和 `python -m ruff check repobrief/api/app.py tests/test_api.py`；复核 `/api/v1/tasks/{task_id}/report` 与 `/api/v1/tasks/{task_id}/report-artifact` 的 404／409、白名单、manifest 和路径测试仍通过。
- [ ] **Step 5: 提交。** 只暂存 `repobrief/api/app.py`、`tests/test_api.py`，运行 `git diff --cached --check`，提交 `feat: expose session scoped recent task summaries`。记录 SHA。

### Task 3: 从后端发现历史并打开报告

**Files:** Modify `src/api.ts`, `src/App.tsx`, `src/styles.css`; Test `src/api.test.ts`, `src/App.test.tsx`.

**Interfaces:** `DesktopReportStatus = "available" | "not_published" | "missing" | "invalid"`；`DesktopTaskSummary` 精确匹配 API 七字段；`DesktopApi.listTasks(): Promise<{ tasks: DesktopTaskSummary[] }>` 使用现有带会话的 `request()`。选择摘要时调用现有 `getTask(id)`，随后仅对已发布快照调用现有 `getReport(id)`；报告错误清空旧正文。

- [ ] **Step 1: 先写失败 client 和组件测试。** `src/api.test.ts` 断言 `listTasks()` 请求 `/api/v1/tasks` 并带会话头。`src/App.test.tsx` 的 `completedApi()` 增加 `listTasks` mock；新用例在 `sessionStorage.clear()` 后返回两条历史，点击可用条目并断言 `getTask`、`getReport` 与 Markdown；另测空状态、历史请求失败、`interrupted` 与失败原因、`missing`／`invalid` 时不渲染 Markdown。现有提交、图表、固定 JSON 原生保存用例均需继续通过。

```typescript
expect(api.listTasks).toHaveBeenCalled();
expect(api.getTask).toHaveBeenCalledWith(completedTask.id);
expect(api.getReport).toHaveBeenCalledWith(completedTask.id);
expect(screen.queryByText("旧报告正文")).toBeNull();
```

- [ ] **Step 2: 确认红灯。** 运行 `npm test -- src/api.test.ts src/App.test.tsx`；预期新增列表方法／历史交互测试失败。
- [ ] **Step 3: 实现最小界面。** 在 `src/api.ts` 增加两种类型和 `listTasks()`；`App` 初始化时直接请求历史列表，独立维护 `loading | empty | error | ready` 呈现。历史行显示仓库、时间、真实状态、失败原因与四种报告状态；点击行加载现有详情。任务切换时立即清空旧报告；只有现有 `getReport` 成功后渲染 Markdown。提交成功后将新任务作为当前任务并刷新历史。移除以旧 `sessionStorage` 作为历史发现入口的逻辑；若保留该键，只可作当前视图偏好。样式仅支持可读列表和状态，不扩展管理操作。
- [ ] **Step 4: 确认绿灯。** 运行 `npm test -- src/api.test.ts src/App.test.tsx` 和 `npm run build`；手动审查新列表没有携带路径、Token 或可编辑操作，也没有跳过现有 `ReportImage`、`ReportLink` 固定产物处理。
- [ ] **Step 5: 提交。** 只暂存本任务五个文件，运行 `git diff --cached --check`，提交 `feat: discover persistent tasks in desktop view`。记录 SHA。

### Task 4: 跨边界回归与真实产品签收

**Files:** 若验证发现缺陷，只修改其所属层及对应测试；验收记录写入 `docs/acceptance.md`，事实状态更新 `docs/next-iteration.md` 和 `docs/improvement-checklist.md`。`src-tauri/src/lib.rs`、`tests/test_desktop_sidecar.py` 默认只验证，不预设修改。

**Interfaces:** 不增加产品接口；验收只使用 Task 1–3 的 `GET /api/v1/tasks`、现有详情／报告／产物 API 与 Tauri 会话。

- [ ] **Step 1: 先运行自动化回归门。** 运行 `python -m pytest -q`、`python -m ruff check .`、`npm test`、`npm run build`、`cargo test --manifest-path src-tauri/Cargo.toml`、`cargo clippy --manifest-path src-tauri/Cargo.toml --all-targets -- -D warnings`。失败时先记录可重现命令与所属边界，再写聚焦失败测试、确认红灯、修复、确认绿灯，不跨层掩盖错误。
- [ ] **Step 2: 真实 Tauri 场景。** 在 Apple Silicon macOS 记录芯片、macOS 版本、Python／Node／Rust 版本和应用提交 SHA；用 `npm run tauri dev` 启动实际应用。创建公开仓库任务，等待报告，完全退出应用；清除 WebView 的 `repobrief.latestTaskId` 后重启，确认列表自动出现任务、打开 Markdown／图表、原生保存 `metrics.json` 与 `analysis-metadata.json`。检查新任务创建仍正常。
- [ ] **Step 3: 故障与清理场景。** 运行中强制终止 Tauri，再启动并确认该任务为 `interrupted` 且没有自动续跑；使用受控测试工作区分别移走一个快照和篡改一份已封存报告，确认 `missing`／`invalid` 可见且无法渲染正文。验证空工作区、正常退出及强制终止后无对应 sidecar／worker 残留；复查 401／403／400 会话来源限制与固定产物白名单／任意路径拒绝测试。不要更改真实用户工作区证据。
- [ ] **Step 4: 记录与签收。** 在 `docs/acceptance.md` 记录每个场景的实际结果、环境、命令／构建 SHA、明显性能异常及失败限制；由产品负责人完成真实 Tauri 产品签收前，`docs/next-iteration.md` 保持“尚未签收”，清单保持未勾选。签收后才将事实入口更新为已签收。
- [ ] **Step 5: 提交。** 审查 `git status --short` 和所有差异，仅暂存经验证的修复、测试与验收文档，运行 `git diff --cached --check`，提交 `test: verify persistent task history in Tauri`（若只有验收文档则用 `docs: record persistent task history acceptance`）。记录所有 SHA、剩余变更和远程同步状态；本计划不授权推送或对外发布。

## 计划自审对应

第 9.5 节的有界排序由 Task 1–2 覆盖；新会话发现、报告重开、空／错误状态由 Task 3 覆盖；强制终止、缺失／损坏快照、原生 JSON 保存、安全与退出回归及实际产品签收由 Task 2–4 覆盖。旧计划和 ADR 保持历史属性；任何新增功能范围须先回到第 9.5 节决策。
