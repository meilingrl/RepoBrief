# RepoBrief 近期持久化任务历史设计

- 日期：2026-10-12
- 状态：产品范围已批准；设计供实施与审查，功能尚未实现或签收
- 权威范围：[需求基线第 9.5 节](../../requirements.md#95-当前增量近期持久化任务历史)
- 当前事实：[下一迭代](../../next-iteration.md)
- 实施拆解：[实施计划](../plans/2026-10-12-persistent-task-history.md)

## 目标与现状

用户完全退出并重启 Apple Silicon macOS 内部开发版后，能发现最近的持久化任务并重新打开可用报告。只恢复任务记录、状态和已有产物访问，不继续执行中断分析。当前 SQLite 已保存任务并在 sidecar 启动时把残留活动任务标为 `interrupted`；当前 React 只从 `sessionStorage` 的 `repobrief.latestTaskId` 找回单个已知任务，API 只有按 ID 读取任务和报告，因此新会话无法发现旧任务。

## 数据流和职责

1. Tauri 继续拥有 sidecar 启停和私有 ready 会话。`DesktopRuntime.start()` 在 sidecar 发出 ready 前调用 `TaskService.recover_startup()`；正常关闭仍调用现有取消与 worker 清理流程。历史读取不启动 worker。
2. SQLite 增加只读 `list_recent_tasks(limit: int)`，使用 `ORDER BY updated_at DESC, id DESC LIMIT ?`，只反序列化被选中的记录。保留既有不设限的 `list_tasks()` 供内部关闭和活动检查使用；列表响应不得借其全量读取后在内存切片。
3. `TaskService.list_recent(limit: int)` 向应用层提供持久化任务记录。FastAPI 固定传入 `50`，不接受客户端 `limit`、排序或任意查询过滤；服务器响应永不超过 50 条。列表单项只含 `id`、`repository`、`state`、`created_at`、`updated_at`、`error`、`report_status`，不加载事件。相同 `updated_at` 由 ID 降序稳定打破并列。
4. API 使用现有 `SnapshotService` 评估报告：`snapshot_id` 为空是 `not_published`；索引或快照缺失是 `missing`；完整性校验或安全读取失败是 `invalid`；只有现有 `SnapshotService.report()` 成功返回已校验 Markdown 时是 `available`。列表只输出状态，丢弃报告正文。每次打开详情仍调用现有 `GET /api/v1/tasks/{task_id}`；每次打开报告仍调用既有报告与固定产物 API 再校验，不把列表状态当授权凭证。列表最多处理 50 个报告，不建立单独缓存或后台索引。若在读取列表和打开报告之间文件发生变化，打开以当时的校验结果为准。
5. React 在初始化当前 Tauri 会话后调用 `GET /api/v1/tasks`；历史发现不读取旧 `sessionStorage`。列表展示公开仓库、创建／更新时间、真实状态（含 `interrupted`）、脱敏失败原因和报告状态。选择任务按 ID 读取详情并在 `available` 时读取报告；当前任务视图可继续使用既有事件和 Markdown 阅读组件。提交新任务后刷新列表并打开新任务。空列表显示明确空状态；历史请求失败显示可见错误，不伪装为空。`sessionStorage` 可作为当前视图偏好，但不承担历史发现或授权。

## 本机接口及错误语义

`GET /api/v1/tasks` 返回 JSON `{ "tasks": [...] }`，列表长度 `0..50`。单项 `report_status` 为 `available | not_published | missing | invalid`。`state` 沿用现有七种任务状态；`error` 沿用持久化后的脱敏文本或 `null`，不以快照异常改写任务终态。列表和详情均受现有 loopback Host、origin、`X-RepoBrief-Session` 约束；无会话 401、不允许来源 403、不允许 Host 400。路由不接受路径、任意文件名或 shell 参数。

列表中 `missing` 表示任务有快照 ID，但快照索引或受控快照目录缺失；`invalid` 表示索引和目录仍在但 manifest、哈希、文件内容或安全读取无法通过既有规则。`not_published` 包括无快照的运行、失败、取消或中断任务。服务级读取异常须作为可见列表错误返回，不静默缩为空数组；单个快照的预期缺失／完整性失败应保留该任务行并标出状态。报告详情维持现有语义：任务不存在 404、未发布 409、快照不存在 404、完整性失败 409；前端不得在失败后保留或渲染之前任务的报告内容。固定产物的白名单及 manifest 定位不变，`metrics.json` 和 `analysis-metadata.json` 继续经 Tauri 原生保存对话框保存。

## 边界与验收

不迁移现有任务、快照 schema 或统计口径，不扩展工作区路径能力、会话来源、产物名，也不修改 sidecar 生命周期所有权。历史只是最近 50 条的发现入口；不提供分页、搜索、筛选、删除、批量操作、快照对比、工作区切换、自动续跑、一键重跑、设置／Keychain、SSE／OpenAPI、安装包、签名、公证、受邀预览或其他平台。

自动化测试先失败再实现，覆盖 SQLite 顺序与硬上限、API 空列表与摘要字段、新会话无旧 `sessionStorage`、重开已验证报告、强制终止恢复为 `interrupted`、缺失快照、完整性失败拒绝渲染、新任务创建以及安全边界。回归检查包含原生 JSON 保存、正常和异常退出清理、Python 测试与 Ruff、React 测试与构建、Rust 测试和 Clippy。最后在真实 Apple Silicon macOS Tauri WebView 中按完全退出／重启、强制终止／重启、报告与错误路径、退出无残留进程逐项签收；记录机器与系统版本、应用构建和观察到的明显性能异常。自动化通过不等于真实产品签收，不设 benchmark 项目或最低系统/SLA。
