# Persistent Task History Implementation Plan

> **文档属性：实施前冻结记录。** 本计划保留开工时的拆解与检查项，不作为完成台账；当前权威状态见[下一迭代](../../next-iteration.md#已签收增量近期持久化任务历史)，验收事实见[验收记录](../../acceptance.md#7-近期持久化任务历史技术验收2026-10-12)。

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

- [ ] **Step 1: 先写失败测试。** 在 `tests/test_desktop_sqlite.py` 用 `task(state="completed")` 建 52 条持久化任务，并用 `dataclasses.replace` 设置各自 `updated_at`（三条同时间，比较 ID 降序）；不能用默认 `running` 批量插入，因为 `one_active_task` 只允许一条活动任务。断言 `store.list_recent_tasks(50)` 恰好 50 条、顺序与 SQL 排序一致；参数化断言 `0, -1, 51, True` 被拒绝。`tests/test_desktop_tasks.py` 直接用实际辅助函数 `service, store, worker, _ = make_service(tmp_path)`，插入终态记录，断言 `service.list_recent(50)` 返回它们且 `worker.callbacks == {}`。

```python
all_rows = sorted(
    store.list_tasks(), key=lambda row: (row.updated_at, row.id), reverse=True
)
recent = store.list_recent_tasks(50)
assert len(recent) == 50
assert [(row.updated_at, row.id) for row in recent] == sorted(
    [(row.updated_at, row.id) for row in recent], reverse=True
)
assert [row.id for row in recent] == [row.id for row in all_rows[:50]]
```

- [ ] **Step 2: 确认红灯。** 运行 `python -m pytest tests/test_desktop_sqlite.py tests/test_desktop_tasks.py -q`；预期新测试因 `list_recent_tasks`／`list_recent` 尚不存在而失败，既有测试保持通过。
- [ ] **Step 3: 实现最小查询。** 在端口声明精确签名；SQLite 在获取行前校验整数边界，并以绑定参数执行 `SELECT * FROM tasks ORDER BY updated_at DESC, id DESC LIMIT ?`；复用 `_task_from_row`。`TaskService.list_recent` 只调用该端口，不读取全部任务再切片，也不改动 `recover_startup()` 或 `shutdown()`。
- [ ] **Step 4: 确认绿灯与范围。** 运行 `python -m pytest tests/test_desktop_sqlite.py tests/test_desktop_tasks.py -q` 和 `python -m ruff check repobrief/application/desktop/ports.py repobrief/application/desktop/tasks.py repobrief/adapters/desktop/sqlite_store.py tests/test_desktop_sqlite.py tests/test_desktop_tasks.py`；检查新 SQL 在 `fetchall()` 前已 `LIMIT`，原 `list_tasks()` 行为未变。
- [ ] **Step 5: 提交。** 只暂存本任务五个文件，运行 `git diff --cached --check`，提交 `feat: add bounded recent task query`。记录 SHA。

### Task 2: 会话保护的历史摘要 API

**Files:** Modify `repobrief/api/app.py`; Test `tests/test_api.py`.

**Interfaces:** 消费 `TaskService.list_recent(50)` 与 `SnapshotService.verify(snapshot_id)`／`report(snapshot_id)`；生产 `GET /api/v1/tasks -> {"tasks": DesktopTaskSummary[]}`。`report_status` 由快照服务判断；无快照为 `not_published`，`verify` 为 `missing` 时是 `missing`，未通过校验或安全读取失败为 `invalid`，`report` 成功才是 `available`。

- [ ] **Step 1: 先写失败 API 测试。** 用 `api_client()` 测空列表返回 `{"tasks": []}`；创建 51 条不同时间的终态 `TaskRecord`（例如 `replace(desktop_task(task_id=str(uuid4())), state="completed", updated_at=datetime(2026, 9, 20, tzinfo=timezone.utc) + timedelta(seconds=offset))`，相应导入 `uuid4`、`timedelta`），避免 `one_active_task` 冲突；断言接口只返回最近 50 条、顺序正确、每项键集严格等于七个摘要字段且没有 `events`、`markdown`、路径。可用报告夹具严格按现有 `tests/test_api.py` 顺序：`controlled_report_result()` → `workspace.publish_snapshot()` → `store.create_task(replace(task, state="completed"))` → `store.upsert_snapshot(snapshot)`。另造一项无快照任务；分别让测试替身的 `get_snapshot()` 对该快照返回 `None`、仅对待移走的测试快照根 `source = workspace.snapshot_paths(snapshot.id).root` 调用 `allow_owner_write(source)` 后移动 `source`、对已封存报告先 `chmod(0o600)` 再篡改，断言四种摘要状态。不要调整 `snapshots_root` 或生产封存策略。对索引缺失、目录缺失和内容篡改分别请求既有报告详情，断言 404、409、409；列表可将前两者均报 `missing`。额外断言服务级列表读取异常产生可见失败，而非 200 空列表。在既有未授权来源与缺会话测试中加 `GET /api/v1/tasks`，断言 401／403／400 与已有路由一致。

```python
body = client.get("/api/v1/tasks", headers=desktop_headers()).json()
assert len(body["tasks"]) <= 50
assert set(body["tasks"][0]) == {
    "id",
    "repository",
    "state",
    "created_at",
    "updated_at",
    "error",
    "report_status",
}
assert "events" not in body["tasks"][0]
```

- [ ] **Step 2: 确认红灯。** 运行 `python -m pytest tests/test_api.py -q`；预期新 GET 路由测试失败，现有报告与产物测试通过。
- [ ] **Step 3: 实现最小 API。** 在 `create_api_app()` 添加静态 `GET /api/v1/tasks`，调用 `task_service.list_recent(50)`；从每个 `TaskRecord` 构造固定摘要，不调用 `_task_payload()`，不输出事件。使用 `SnapshotService.verify()` 区分缺失／损坏，并调用 `report()` 确认可安全读取；仅将预期的快照缺失／完整性错误转换成单项报告状态，其他服务错误保留显式失败，避免把失败伪装为空列表。沿用全局会话、Host、origin 中间件，不添加 query 控制项。
- [ ] **Step 4: 确认绿灯与边界。** 运行 `python -m pytest tests/test_api.py tests/test_desktop_snapshots.py -q` 和 `python -m ruff check repobrief/api/app.py tests/test_api.py`；复核 `/api/v1/tasks/{task_id}/report` 对快照索引缺失 404、目录缺失／完整性失败 409，且 `/report-artifact` 的白名单、manifest 和路径测试仍通过。
- [ ] **Step 5: 提交。** 只暂存 `repobrief/api/app.py`、`tests/test_api.py`，运行 `git diff --cached --check`，提交 `feat: expose session scoped recent task summaries`。记录 SHA。

### Task 3: 从后端发现历史并打开报告

**Files:** Modify `src/api.ts`, `src/App.tsx`, `src/styles.css`; Test `src/api.test.ts`, `src/App.test.tsx`.

**Interfaces:** `DesktopReportStatus = "available" | "not_published" | "missing" | "invalid"`；`DesktopTaskSummary` 精确匹配 API 七字段；`DesktopApi.listTasks(): Promise<{ tasks: DesktopTaskSummary[] }>` 使用现有带会话的 `request()`。选择摘要时调用现有 `getTask(id)`，随后仅对已发布快照调用现有 `getReport(id)`；报告错误清空旧正文。选择 ID／请求代次必须门控详情、轮询、报告的异步状态提交。

- [ ] **Step 1: 先写失败 client 和组件测试。** `src/api.test.ts` 断言 `listTasks()` 请求 `/api/v1/tasks` 并带会话头。`src/App.test.tsx` 的 `completedApi()` 增加 `listTasks` mock；新用例在 `sessionStorage.clear()` 后返回两条历史，点击可用条目并断言 `getTask`、`getReport` 与 Markdown；另测空状态、历史请求失败、`cancelled`／`interrupted` 与失败原因、`missing`／`invalid` 时不渲染 Markdown。用 deferred promise 控制请求完成顺序，写五组独立回归：选 A 后选 B，B 详情先完成而 A 详情迟到，最终仍是 B；A 活动任务的轮询已发出，选 B 后 A 轮询迟到不能覆盖 B；A 报告已发出，选 B 后 A 报告迟到不能覆盖 B 正文；B 详情失败与 B 报告失败时均不重现 A 正文；列表标 `available` 的 B 在实际 `getReport` 返回 409 时只显示错误，不重现 A 正文。现有提交、图表、固定 JSON 原生保存用例均需继续通过。

```typescript
expect(api.listTasks).toHaveBeenCalled();
expect(api.getTask).toHaveBeenCalledWith(completedTask.id);
expect(api.getReport).toHaveBeenCalledWith(completedTask.id);
expect(screen.queryByText("旧报告正文")).toBeNull();
```

用以下最小测试辅助函数让 A／B 的完成顺序可控，分别断言屏幕标题、任务 ID 对应正文与错误提示；轮询用 Vitest fake timers 触发一次请求后再切换选择。

```typescript
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}
```

- [ ] **Step 2: 确认红灯。** 运行 `npm test -- src/api.test.ts src/App.test.tsx`；预期新增列表方法／历史交互测试失败。
- [ ] **Step 3: 实现最小界面。** 在 `src/api.ts` 增加两种类型和 `listTasks()`；`App` 初始化时直接请求历史列表，独立维护 `loading | empty | error | ready` 呈现。历史行显示仓库、时间、真实状态、失败原因与四种报告状态；点击行时同步更新当前选择 ID 与请求代次，立即清空旧任务正文／错误，随后加载详情。`refreshTask` 与报告读取在每次异步返回后比较当前选择 ID 和代次，只有仍属当前选择的结果才可提交；轮询闭包在选中 B 后不得提交 A，报告 effect 清理时也须使旧请求失效。B 详情／报告失败保持 B 的错误状态，不恢复 A 正文。提交成功后将新任务作为当前任务并刷新历史。移除以旧 `sessionStorage` 作为历史发现入口的逻辑；若保留该键，只可作当前视图偏好。样式仅支持可读列表和状态，不扩展管理操作。
- [ ] **Step 4: 确认绿灯。** 运行 `npm test -- src/api.test.ts src/App.test.tsx` 和 `npm run build`；手动审查新列表没有携带路径、Token 或可编辑操作，也没有跳过现有 `ReportImage`、`ReportLink` 固定产物处理。
- [ ] **Step 5: 提交。** 只暂存本任务五个文件，运行 `git diff --cached --check`，提交 `feat: discover persistent tasks in desktop view`。记录 SHA。

### Task 4: 跨边界回归与隔离的真实产品签收

**Files:** 若验证发现缺陷，只修改其所属层及对应测试；验收记录写入 `docs/acceptance.md`，事实状态更新 `docs/next-iteration.md` 和 `docs/improvement-checklist.md`。临时配置放在运行时新建的 `/tmp/repobrief-history.XXXXXX/tauri.acceptance.conf.json`，不提交仓库，也不是产品工作区切换功能。`src-tauri/src/lib.rs`、`tests/test_desktop_sidecar.py` 默认只验证，不预设修改。

**Interfaces:** 不增加产品接口；验收只使用 Task 1–3 的 `GET /api/v1/tasks`、现有详情／报告／产物 API 与 Tauri 会话。`src-tauri/src/lib.rs::app_workspace()` 仍由实际 `app.path().app_data_dir().join("workspace")` 决定；CLI `dev --config` 合并临时 `identifier`，不向产品暴露路径参数。

- [ ] **Step 1: 先运行自动化回归门。** 运行 `python -m pytest -q`、`python -m ruff check .`、`npm test`、`npm run build`、`cargo test --manifest-path src-tauri/Cargo.toml`、`cargo clippy --manifest-path src-tauri/Cargo.toml --all-targets -- -D warnings`。失败时先记录可重现命令与所属边界，再写聚焦失败测试、确认红灯、修复、确认绿灯，不跨层掩盖错误。特别保留 `test_task_service_recover_startup_interrupts_and_discards_active_staging` 和 `test_task_service_shutdown_cancels_active_task_and_closes_worker`，两者断言不同终态。

- [ ] **Step 2: 建立仅供验收的 Tauri 数据隔离。** 在 Apple Silicon macOS 记录芯片、macOS、Python／Node／Rust 版本和应用提交 SHA。`npm run tauri -- dev --help` 已在本基线核对支持 `--config <CONFIG>`，会与默认 Tauri config 合并 JSON／JSON5／TOML。验收者在同一终端运行以下命令，后台启动是为了让同一终端保留本次变量做路径守卫；新标识仅覆盖临时应用实例，临时 JSON 不提交：

```bash
if ! acceptance_dir="$(mktemp -d /tmp/repobrief-history.XXXXXX)"; then exit 1; fi
if ! created_acceptance_dir="$(cd "$acceptance_dir" && pwd -P)"; then exit 1; fi
acceptance_id="com.repobrief.desktop.acceptance.r$(date +%Y%m%d%H%M%S)"
printf '{"identifier":"%s"}\n' "$acceptance_id" > "$acceptance_dir/tauri.acceptance.conf.json"
if ! python -m json.tool "$acceptance_dir/tauri.acceptance.conf.json" >/dev/null \
    || [ -e "$HOME/Library/Application Support/$acceptance_id" ]; then
  exit 1
fi
npm run tauri -- dev --config "$acceptance_dir/tauri.acceptance.conf.json" > "$acceptance_dir/tauri.log" 2>&1 &
tauri_cli_pid=$!
```

  应用启动后，在同一终端从进程表选出唯一一个 Python sidecar，其命令行 `--workspace-root` 必须指向本次隔离目录；输出它的 PID／PPID／PGID，并以 sidecar PPID 作为本次 Tauri PID。`observed_workspace` 同时须与这行的实际参数完全一致，`observed_app_data_dir` 为该路径的父目录。任一条件不符立即停止验收，不能修改快照。后续所有任务和快照只在这个新标识下创建，空状态也由这个初始空目录验证；切换 Git 工作树本身不能隔离应用数据。

```bash
observed_workspace="$HOME/Library/Application Support/$acceptance_id/workspace"
observed_app_data_dir="$(dirname "$observed_workspace")"
require_acceptance_paths() {
  case "$acceptance_id" in com.repobrief.desktop.acceptance.r[0-9]*) ;; *) return 1;; esac
  case "$created_acceptance_dir" in /private/tmp/repobrief-history.*|/tmp/repobrief-history.*) ;; *) return 1;; esac
  [ ! -L "$acceptance_dir" ] && [ -d "$acceptance_dir" ] || return 1
  actual_acceptance_dir="$(cd "$acceptance_dir" && pwd -P)" || return 1
  [ "$actual_acceptance_dir" = "$created_acceptance_dir" ] || return 1
  data_base="$(cd "$HOME/Library/Application Support" && pwd -P)" || return 1
  expected_app_data_dir="$data_base/$acceptance_id"
  actual_app_data_dir="$(cd "$observed_app_data_dir" && pwd -P)" || return 1
  actual_workspace="$(cd "$observed_workspace" && pwd -P)" || return 1
  [ "$actual_app_data_dir" = "$expected_app_data_dir" ] \
    && [ "$actual_app_data_dir" != "$data_base/com.repobrief.internal" ] \
    && [ "$actual_workspace" = "$expected_app_data_dir/workspace" ] \
    && [ "$observed_workspace" = "$HOME/Library/Application Support/$acceptance_id/workspace" ] \
    && [ -f "$actual_workspace/tasks.sqlite3" ]
}
require_live_sidecar() {
  case "$sidecar_pid:$sidecar_ppid:$sidecar_pgid:$tauri_pid" in
    *[!0-9:]*|:*|*::*|*:) return 1;;
  esac
  [ "$sidecar_ppid" = "$tauri_pid" ] || return 1
  ps -axo pid=,ppid=,pgid=,command= | awk \
    -v pid="$sidecar_pid" -v ppid="$sidecar_ppid" -v pgid="$sidecar_pgid" \
    -v root="$observed_workspace" '
    $1 == pid && $2 == ppid && $3 == pgid && index($4, "python") &&
      index($0, "-m repobrief.desktop_sidecar") {
      argument = "--workspace-root " root
      at = index($0, argument)
      next_char = substr($0, at + length(argument), 1)
      if (at && (next_char == "" || next_char == " ")) matches++
    }
    END { exit matches != 1 }'
}
if ! require_acceptance_paths; then exit 1; fi
if ! sidecar_row="$(ps -axo pid=,ppid=,pgid=,command= | awk -v root="$observed_workspace" '
  index($4, "python") && index($0, "-m repobrief.desktop_sidecar") {
    argument = "--workspace-root " root
    at = index($0, argument)
    next_char = substr($0, at + length(argument), 1)
    if (at && (next_char == "" || next_char == " ")) {
      count++; row = $1 " " $2 " " $3
    }
  }
  END { if (count == 1) print row; else exit 1 }')" || [ -z "$sidecar_row" ]; then exit 1; fi
read -r sidecar_pid sidecar_ppid sidecar_pgid <<< "$sidecar_row"
tauri_pid="$sidecar_ppid"
if ! require_live_sidecar; then exit 1; fi
printf 'isolated sidecar PID/PPID/PGID: %s\n' "$sidecar_row"
```

  `require_acceptance_paths` 在每次危险动作前重新规范化并核对本次 `mktemp`、实际工作区与常规标识；任何 `cd`／解析失败都返回失败。所有 `kill`、快照改写和 `rm -rf` 均放在调用该函数的成功分支，不能把独立 `test` 当执行门控。先用无副作用 stub 验证相同路径／进程守卫：正确路径仅记录一次，错误路径、常规应用目录、本次 `mktemp` 规范化路径不匹配、非数字 PID 均不得调用 stub；任一反例调用了 stub 就停止验收。

```bash
guard_marker="$acceptance_dir/guard-calls"
: > "$guard_marker"
record_if_safe() {
  if require_acceptance_paths && require_live_sidecar; then
    printf 'called\n' >> "$guard_marker"
  else
    return 1
  fi
}
if ! record_if_safe; then exit 1; fi
if (observed_workspace="$HOME/Library/Application Support/wrong/workspace"; record_if_safe); then exit 1; fi
if (observed_app_data_dir="$HOME/Library/Application Support/com.repobrief.internal"; record_if_safe); then exit 1; fi
if (created_acceptance_dir="/private/tmp/repobrief-history.not-this-run"; record_if_safe); then exit 1; fi
if (sidecar_pid="not-a-pid"; record_if_safe); then exit 1; fi
if [ "$(wc -l < "$guard_marker")" -ne 1 ]; then exit 1; fi
```

- [ ] **Step 3: 完全退出与报告重开。** 在隔离实例中新建公开仓库任务，等待可用报告；完全退出应用，清除旧 WebView 的 `repobrief.latestTaskId`，确认上一轮 Tauri CLI／Vite 已退出后，先运行 `if ! require_acceptance_paths; then exit 1; fi`，再用同一临时 config 重新运行 `npm run tauri -- dev --config "$acceptance_dir/tauri.acceptance.conf.json" > "$acceptance_dir/tauri.log" 2>&1 &` 并更新 `tauri_cli_pid=$!`。每次后续重启也先运行同一守卫，并重新观察 sidecar 进程行与 `tauri_pid`。确认列表自动发现任务、打开 Markdown／图表，并通过系统对话框保存 `metrics.json` 与 `analysis-metadata.json`；再创建一个新任务并等待其报告可用，以排除提交回归并供 Step 5 使用。只保存到验收者指定的临时目标。

- [ ] **Step 4: 分开验证两种故障终态。** 先在该隔离实例创建一个仍在运行的任务，确认它处于 `validating`／`running`；只对已核实 PPID 的本次 Tauri 应用进程发送 `SIGKILL`，保留 sidecar 运行机会。等待 sidecar 父进程监控触发正常关闭及 worker 清理，确认上一轮 CLI／Vite 已退出，再用同一 config 重启，断言该任务是 `cancelled`，不是 `interrupted`，且没有自动续跑；若任务先自然终结则重新创建运行任务再验证。另新建一个运行任务，记录其 ID；从 `ps` 再次核实 sidecar 命令含本次 `observed_workspace`、PPID 为本次 Tauri PID、PGID 等于 sidecar PID 且只含此隔离实例的 sidecar／worker；若不符立即停止。向已核实的 sidecar 进程组发 `SIGKILL`，使其无法写关闭终态；确认整个组无存活进程且重启前 SQLite 中该任务仍是 `validating`／`running`。退出此时仍运行但已失去 sidecar 的 Tauri，再以相同 config 启动，断言该任务成为 `interrupted`、无自动续跑和孤儿进程。若任务已自然终结，重新创建运行任务再做注入；不可为了获得 `interrupted` 而改 `shutdown()` 或父进程监控行为。

  对 owner 消失场景，从上一步进程表记录 `sidecar_pid`、`sidecar_ppid`、`sidecar_pgid`，以 sidecar PPID 作为 `tauri_pid`。以下同一成功分支在发信号前重查路径、sidecar 行及 Tauri 可执行文件；匹配失败即退出，不会调用 `kill`。等待 sidecar／worker 均退出后才重启。

```bash
if require_acceptance_paths && require_live_sidecar \
    && ps -p "$tauri_pid" -o command= | rg -q '/repobrief-desktop([[:space:]]|$)'; then
  /bin/kill -KILL "$tauri_pid"
else
  exit 1
fi
```

  对无终态场景，在同一隔离工作区新建运行任务，先用以下只读查询取得任务 ID，确认状态仍活动：

```bash
if ! require_acceptance_paths; then exit 1; fi
if ! crash_task_id="$(python - "$observed_workspace/tasks.sqlite3" <<'PYSQL'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    rows = db.execute("SELECT id FROM tasks WHERE state IN ('validating', 'running')").fetchall()
if len(rows) != 1:
    raise SystemExit(f"expected exactly one active task, got {rows!r}")
print(rows[0][0])
PYSQL
)"; then exit 1; fi
if ! ps -axo pid=,ppid=,pgid=,command= | rg -F -- "--workspace-root $observed_workspace"; then exit 1; fi
```

  从该唯一进程行分别记录 `sidecar_pid`、`sidecar_ppid`、`sidecar_pgid` 和本次 `tauri_pid`。`src-tauri/src/lib.rs::configure_sidecar_process_group()` 把 sidecar 设为独立进程组，故 PGID 应等于 sidecar PID。先读进程组成员供人工核对，再由同一成功分支重新验证其成员的父链确实归属本次 sidecar、任务仍活动，才发信号：

```bash
if ! require_acceptance_paths || ! require_live_sidecar \
    || [ "$sidecar_pid" != "$sidecar_pgid" ]; then exit 1; fi
if ! ps -axo pid=,ppid=,pgid=,command= | awk -v group="$sidecar_pgid" '$3 == group { print }'; then exit 1; fi
```

  人工核对上一行输出只包含本次 sidecar／worker 之后，运行以下一个完整代码块。`require_isolated_group` 对每个组成员沿 PPID 链追到已核实的 sidecar PID；解析失败、缺少 leader 或出现其他父链均失败。`require_active_task` 再次读取本次数据库，确保强杀前没有终态。

```bash
require_isolated_group() {
  [ "$sidecar_pid" = "$sidecar_pgid" ] || return 1
  ps -axo pid=,ppid=,pgid=,command= | awk \
    -v group="$sidecar_pgid" -v sidecar="$sidecar_pid" '
    $3 == group { count++; parent[$1] = $2; if ($1 == sidecar) leader++ }
    END {
      if (leader != 1 || count < 1) exit 1
      for (pid in parent) {
        current = pid; hops = 0
        while (current != sidecar && (current in parent) && hops <= count) {
          current = parent[current]; hops++
        }
        if (current != sidecar) exit 1
      }
    }'
}
require_active_task() {
  python - "$observed_workspace/tasks.sqlite3" "$crash_task_id" <<'PYSQL'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    row = db.execute("SELECT state FROM tasks WHERE id = ?", (sys.argv[2],)).fetchone()
if row is None or row[0] not in {"validating", "running"}:
    raise SystemExit(f"task no longer active: {row!r}")
PYSQL
}
if require_acceptance_paths && require_live_sidecar \
    && require_isolated_group && require_active_task; then
  /bin/kill -KILL "-$sidecar_pgid"
else
  exit 1
fi
if ! require_active_task; then exit 1; fi
```

  执行后再次按 PGID 查进程表，必须无该组成员；再退出 Tauri 并重启。严禁把 SIGKILL 发给未经匹配的 PID／PGID。

- [ ] **Step 5: 缺失与损坏快照。** 只对隔离环境中新建、已经发布的两份不同快照做故障注入。停止该 Tauri 实例后，先核对 `observed_workspace` 与本次标识及进程实参仍一致，再运行下面的测试专用脚本；它从该数据库取两条最近完成任务的快照 ID，确认 UUID、受控目录和 manifest 声明，才对第一份目录模拟缺失、对第二份报告模拟哈希损坏。脚本所有路径、对象和内容检查都在首次写操作前完成；任一规范化或检查失败即退出。仅给待移动的 `missing` 测试快照根加 owner 写权限，再移动它；`invalid` 只调整测试报告文件权限，不调整父 `snapshots_root`，也不改变生产封存策略。重启后确认两项列表状态分别为 `missing`／`invalid`，打开既有报告端点均拒绝渲染（目录缺失和损坏为 409）；API 测试另覆盖索引缺失为 404。不得触碰常规应用标识的任何目录。

```bash
if ! require_acceptance_paths; then exit 1; fi
python - "$observed_workspace" "$acceptance_dir" "$acceptance_id" "$created_acceptance_dir" <<'PYFAULT'
import json, re, sqlite3, stat, sys
from pathlib import Path, PurePosixPath
from uuid import UUID

workspace = Path(sys.argv[1]).resolve(strict=True)
scratch = Path(sys.argv[2]).resolve(strict=True)
identifier = sys.argv[3]
created_scratch = Path(sys.argv[4]).resolve(strict=True)
data_base = (Path.home() / "Library/Application Support").resolve(strict=True)
if not re.fullmatch(r"com\.repobrief\.desktop\.acceptance\.r\d{14}", identifier):
    raise SystemExit("invalid acceptance identifier")
if workspace != data_base / identifier / "workspace" or identifier == "com.repobrief.internal":
    raise SystemExit("workspace is not the isolated app data directory")
if scratch != created_scratch or scratch.parent != Path("/tmp").resolve(strict=True):
    raise SystemExit("scratch is not this run's mktemp directory")
snapshots = (workspace / "snapshots").resolve(strict=True)
if snapshots.parent != workspace:
    raise SystemExit("snapshot parent mismatch")
with sqlite3.connect(workspace / "tasks.sqlite3") as db:
    rows = db.execute("SELECT snapshot_id FROM tasks WHERE state IN ('completed', 'partial') AND snapshot_id IS NOT NULL ORDER BY updated_at DESC, id DESC LIMIT 2").fetchall()
if len(rows) != 2 or rows[0][0] == rows[1][0]:
    raise SystemExit(f"expected two different completed snapshots, got {rows!r}")
missing_id, invalid_id = (row[0] for row in rows)
if not all(UUID(value).version == 4 for value in (missing_id, invalid_id)):
    raise SystemExit("snapshot identifier is not UUIDv4")
missing = snapshots / missing_id
invalid = snapshots / invalid_id
if missing.is_symlink() or missing.resolve(strict=True).parent != snapshots:
    raise SystemExit("missing snapshot root escapes isolated snapshots")
if invalid.is_symlink() or invalid.resolve(strict=True).parent != snapshots:
    raise SystemExit("invalid snapshot root escapes isolated snapshots")
manifest = json.loads((invalid / "snapshot-manifest.json").read_text(encoding="utf-8"))
paths = [item["path"] for item in manifest["files"] if item["path"].startswith("output/") and item["path"].endswith("/report.md")]
if len(paths) != 1 or PurePosixPath(paths[0]).is_absolute() or ".." in PurePosixPath(paths[0]).parts:
    raise SystemExit("manifest report path is not a single confined file")
report = invalid / paths[0]
if report.is_symlink() or not report.is_file() or not report.resolve(strict=True).is_relative_to(invalid.resolve(strict=True)):
    raise SystemExit("report escapes invalid snapshot")
destination = scratch / ("missing-" + missing_id)
if destination.exists() or destination.is_symlink():
    raise SystemExit("destination already exists")
missing.chmod(stat.S_IMODE(missing.stat().st_mode) | stat.S_IWUSR)
missing.rename(destination)
report.chmod(stat.S_IMODE(report.stat().st_mode) | stat.S_IWUSR)
report.write_bytes(report.read_bytes() + b"\\nacceptance-tamper\\n")
print("missing:", missing_id, "invalid:", invalid_id)
PYFAULT
```

- [ ] **Step 6: 清理与记录。** 正常退出并确认该实例 Tauri、sidecar、worker、Vite 无残留。清理前再次核对 `observed_app_data_dir` 的实际规范化路径严格等于 `$HOME/Library/Application Support/$acceptance_id`，且与 `com.repobrief.internal` 的目录不同；只删除本次测试标识对应的数据目录和本次 `/tmp` 临时 config 目录。若路径不完全相等则保留数据并报告，禁止扩大删除范围。在 `docs/acceptance.md` 记录每种操作、实际终态、目录隔离证据、环境、构建 SHA、明显性能异常及限制；产品负责人签收前，`docs/next-iteration.md` 仍标“尚未签收”，清单保持未勾选，签收后才更新事实入口。

  已发布快照的目录不含 owner write；直接递归删除可能中途失败，且先删除的数据库会使路径守卫无法再次成立。因此删除前，在同一成功分支内预检两根及其全部后代均非符号链接、实际路径仍在本次两个根内，再仅给这些测试目录恢复 owner rwx。所有检查先于首次 chmod；文件内容及生产封存策略不变。任一检查失败即停止，保留数据。

```bash
if require_acceptance_paths \
    && [ "$actual_app_data_dir" = "$expected_app_data_dir" ] \
    && [ "$actual_acceptance_dir" = "$created_acceptance_dir" ]; then
  python - "$actual_app_data_dir" "$actual_acceptance_dir" "$acceptance_id" "$created_acceptance_dir" <<'PYCLEAN' || exit 1
import re, stat, sys
from pathlib import Path

app_data, scratch = (Path(value) for value in sys.argv[1:3])
identifier = sys.argv[3]
created_scratch = Path(sys.argv[4])
data_base = (Path.home() / "Library/Application Support").resolve(strict=True)
if not re.fullmatch(r"com\.repobrief\.desktop\.acceptance\.r\d{14}", identifier):
    raise SystemExit("invalid acceptance identifier")
if app_data.is_symlink() or scratch.is_symlink() or created_scratch.is_symlink():
    raise SystemExit("cleanup root is a symlink")
if app_data.resolve(strict=True) != data_base / identifier:
    raise SystemExit("cleanup app data mismatch")
if scratch.resolve(strict=True) != created_scratch.resolve(strict=True):
    raise SystemExit("cleanup scratch mismatch")
if scratch.resolve(strict=True).parent != Path("/tmp").resolve(strict=True) or not scratch.name.startswith("repobrief-history."):
    raise SystemExit("cleanup scratch is not this run's mktemp")
directories = []
for root in (app_data, scratch):
    actual_root = root.resolve(strict=True)
    for candidate in (root, *root.rglob("*")):
        if candidate.is_symlink():
            raise SystemExit("cleanup tree contains a symlink")
        if not candidate.resolve(strict=True).is_relative_to(actual_root):
            raise SystemExit("cleanup candidate escapes its root")
        if candidate.is_dir():
            directories.append(candidate)
for directory in directories:
    directory.chmod(stat.S_IMODE(directory.stat().st_mode) | stat.S_IRWXU)
print("prepared isolated cleanup directories:", len(directories))
PYCLEAN
  /bin/rm -rf -- "$actual_app_data_dir" "$actual_acceptance_dir" || exit 1
  if [ -e "$actual_app_data_dir" ] || [ -L "$actual_app_data_dir" ] \
      || [ -e "$actual_acceptance_dir" ] || [ -L "$actual_acceptance_dir" ]; then
    exit 1
  fi
else
  exit 1
fi
```

- [ ] **Step 7: 提交。** 审查 `git status --short` 和所有差异，仅暂存经验证的修复、测试与验收文档，运行 `git diff --cached --check`，提交 `test: verify persistent task history in Tauri`（若只有验收文档则用 `docs: record persistent task history acceptance`）。记录所有 SHA、剩余变更和远程同步状态；本计划不授权推送或对外发布。

## 计划自审对应

第 9.5 节的有界排序由 Task 1–2 覆盖；新会话发现、报告重开、空／错误状态由 Task 3 覆盖；两种故障终态、隔离的缺失／损坏快照、原生 JSON 保存、安全与退出回归及实际产品签收由 Task 2–4 覆盖。旧计划和 ADR 保持历史属性；任何新增功能范围须先回到第 9.5 节决策。
