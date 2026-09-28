# RepoBrief 当前架构与演进约束

更新：2026-09-20。本文描述当前代码基线的模块职责和依赖方向。当前产品状态与
近期增量见 [当前状态与下一迭代](next-iteration.md)；MVP 统计含义仍以
[数据口径](data-definitions.md) 为准。

## 架构原则

- 采用模块化单体，按职责和变化原因划分边界，不按文件行数机械拆分。
- 领域计算只实现一次；CLI、未来 API 和界面复用应用服务与端口。
- 未知、部分、不可用和真实零值保持区分，UI 不重新计算指标。
- 凭据、任意路径和进程能力不进入领域或前端契约。
- 模块已实现不等于用户功能可用；CI 配置不等于远程验收完成。

## 当前模块职责

```text
repobrief/
├── domain/                       # 输入、清洗、统计、schema 与质量规则
├── application/
│   ├── models.py                 # CLI/应用报告请求、结果与阶段事件
│   ├── report.py                 # 同步 ReportService
│   ├── analysis.py               # 不读写文件的分析准备
│   └── desktop/
│       ├── models.py             # 任务、事件、快照 DTO 与状态规则
│       ├── ports.py              # 存储、工作区、worker、凭据协议
│       ├── tasks.py              # 提交、预检、取消、恢复、发布协调
│       └── snapshots.py          # 列表、详情、校验、导出、删除预览/删除
├── adapters/
│   ├── github/                   # GitHub 公开数据采集
│   ├── storage/                  # MVP 原始与分析快照
│   ├── rendering/                # 图表与 Markdown 报告
│   └── desktop/
│       ├── sqlite_store.py       # 任务/事件/快照索引和迁移
│       ├── worker.py             # 单独子进程中的 ReportService
│       └── workspace.py          # 受控目录、manifest、哈希与导出
├── cli/                          # CLI 参数、显示和退出码
├── runtime.py                    # 当前 CLI 装配
├── desktop_runtime.py             # 本机 sidecar 的桌面组合根
├── desktop_sidecar.py             # loopback sidecar 入口与父进程监控
└── api/                           # FastAPI 本机任务／报告 HTTP 适配器
```

根目录 `collect.py`、`analyze.py` 和 `repobrief.py` 是兼容入口，不承载新业务实现。

## 当前依赖方向

```text
CLI
  → application.ReportService
  → ReportBackend 端口
  ← runtime.LocalBackend
      → GitHub / storage / analysis / rendering adapters

React + TypeScript + Vite
  → 类型化 loopback `/api/v1` 任务与报告事实
  ← Tauri command 提供本机会话地址与令牌

Tauri 2
  → 拥有 Python sidecar 生命周期和受控本机工作区
  → Python sidecar
      → FastAPI
  → desktop application services
  → TaskStore / Workspace / Worker / CredentialStore 端口
  ← desktop adapters
      → SQLite / 子进程 / 受控证据工作区 / 未来 Keychain
  → 既有 ReportService
```

- `domain` 只依赖本层；允许 pandas 承载表格计算，不读写文件或访问网络。
- `application` 只依赖本层和 `domain`，不导入 FastAPI、SQLite、Keyring、requests、
  Matplotlib、CLI 或装配模块。
- `adapters` 实现端口，可以依赖应用和领域规则，不反向依赖 CLI 或 `runtime.py`。
- `api` 是本机入口适配器，不得直接复制 GitHub 采集、统计或文件安全规则。
- React 只消费类型化事实，不访问任意本地路径、不运行 shell、不保存 Token。
- Tauri 只拥有窗口、受控本机能力和 sidecar 生命周期，不实现统计业务。

## 已实现的桌面后端边界

### 任务与持久化

`TaskRequest`、`TaskRecord`、`TaskEvent` 和 `SnapshotRecord` 提供不可变 DTO 与显式
状态转换。`SqliteTaskStore` 持久化任务、有限事件和快照索引，使用事务保护状态更新，
每个任务最多保留 200 条事件；启动恢复把活动任务标为 `interrupted`。数据库包含
`settings` 表，但当前没有设置应用服务。

`TaskService` 限制单活动任务，记录磁盘/网络/限额预检事实，协调 worker、取消、失败、
完成和快照发布。预检未知不会被当作零；持久化诊断经过脱敏。

### Worker

`DesktopWorker` 在独立子进程中运行既有 `ReportService`，父进程保留工作区能力，阶段
消息只传递类型化事实。它支持单 worker 与协作取消，不在 worker 分支复制统计、CSV、
图表或报告算法。

### 证据工作区与快照

`DesktopWorkspace` 管理 `staging`、`snapshots`、`exports` 和 `trash`。发布前验证清单、
文件类型、相对路径和 SHA-256，封存后原子发布且不覆盖旧快照。打开和导出可重新校验；
导出 ZIP 只包含 manifest 声明的证据。删除先提供文件数和可回收空间，再移动到带时间戳
的可恢复位置。完整文件约束见 [桌面数据布局](desktop-data-layout.md)。

`repobrief.desktop_runtime` 装配 SQLite、受控工作区、独立 worker 和快照服务；
`repobrief.desktop_sidecar` 在随机 loopback 端口启动 FastAPI，并将会话令牌仅通过私有
ready 握手交给其桌面拥有者。它可在拥有者消失后自行退出，但这仍不替代实际 Tauri 应用
的主路径与退出行为验收。

React 前端只消费 API 返回的任务事实、已验证 Markdown 及固定枚举的受控图表／追溯产物；
服务端按产品产物名从已验证 manifest 定位文件。前端不存储 Token、不访问工作区路径，并以
session storage 保存已知任务 ID 以恢复持久化终态。图表在前端转换为 CSP 允许的内存 `data:`
URL；`metrics.json` 和
`analysis-metadata.json` 通过 Tauri 原生保存对话框写出，桥接层只接受这两个固定文件名，不
接受任意路径。它通过 API 健康探测显示本机服务可用性，不把启动成功推测为持续可用。

`src-tauri` 是唯一拥有 Python sidecar 的进程：它从私有 ready 行校验 loopback 地址和会话
令牌，并确认 `/health` 后才提供会话；macOS 内嵌应用只允许 `tauri://localhost`，开发环境
只额外允许 Vite 的固定 loopback origin。sidecar 处于独立进程组，退出优先使用认证 HTTP
关闭，超时才终止整个进程组。sidecar 同时监控其父进程，覆盖桌面进程异常消失时的残留风险。

## 尚未实现的边界

- `SettingsService`、SQLite 设置读写接口和 macOS Keychain 生产适配器；
- SSE 和 OpenAPI 文件；
- 完整退出后的任务自动恢复；当前已签收的内部图形闭环仅覆盖会话内已知任务恢复，不扩展为完整
  退出后的任务恢复。
- 分发环境的 sidecar 资源解析、安装包和对外预览材料。

依赖文件中出现 FastAPI、Uvicorn、Keyring 和 HTTPX，只证明依赖边界已准备，不证明
对应服务或产品能力已实现。

## 数据与安全约束

- MVP 原始 JSON、selection、manifest、CSV、metrics 和分析元数据格式保持兼容。
- 桌面 manifest 只保存白名单元数据和相对路径；不保存 Token、授权头、绝对路径、
  机器标识或完整诊断。
- 哈希只能检测内容变化，不是外部来源签名。
- 受控目录依赖 descriptor-relative、no-follow 和原子 no-replace 操作；平台缺少所需
  原语时失败关闭，不退化为不安全路径写入。
- 快照发布与 SQLite 完成状态各自有提交边界；不能把它描述为跨文件系统和数据库的
  单一事务。
- Matplotlib 仍使用全局绘图状态，桌面分析必须留在独立 worker，不在 HTTP 线程中
  并发绘图。

## 演进约束

1. 先完成最小内部纵向闭环，再扩展历史筛选、丰富设置、工作区或快照界面。
2. API 只暴露类型化请求、任务/快照 ID 和枚举产物，不接受任意路径、shell 或代理 URL。
3. 设置与凭据必须分开：非秘密设置可持久化，Token 只进入系统凭据存储和受控内存。
4. Tauri 必须拥有 sidecar 启停；退出后无后台进程是功能验收，不是实现细节。
5. 真实组件组合与关键流程需要测试；关键规则和安全边界保留聚焦单元测试。
6. 重复缺陷回到状态契约、数据契约或架构边界处理，不在 UI、API 和 worker 各自补一层。
7. Discovery Digest、PR、云端、定时任务和其他平台需要独立需求与决策，不进入当前增量。

## 验证边界

日常 Python 质量命令记录在 `CONTRIBUTING.md`。当前 CI 文件配置了 Python 3.14 的
Linux、macOS、Windows job，并在 macOS job 运行完整桌面 API、sidecar、工作区和快照
测试。2026-09-28，PR #2 的 push 与 pull request 两组远程矩阵均通过。纯文档修改只需
验证链接、内容一致性和 `git diff --check`，不重复运行全量软件测试。
