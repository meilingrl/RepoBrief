# RepoBrief 验收记录

> 第 1–6 节保留 `v0.1` CLI MVP 的历史验收；第 7 节记录 2026-10-12 近期持久化任务
> 历史的本机技术验收，尚待产品负责人签收。本文不证明对外预览已就绪。当前状态见
> [当前状态与下一迭代](next-iteration.md)。

- 技术验收日期：2026-08-14
- 用户产品验收日期：2026-09-03（用户明确确认 MVP 验收通过）
- 版本基线：`v0.1`
- 状态：通过
- 平台：macOS Darwin 25.5.0 arm64
- Python：3.14.6
- 需求基线：`docs/requirements.md`
- 统计口径：`docs/data-definitions.md`

## 1. 验收方法

两个公开仓库均使用未修改的 `collect.py` 和 `analyze.py` 完成以下链路：

```text
GitHub API → 原始分页 JSON → manifest → 哈希验证 → 清洗后 CSV
→ metrics.json → 两张 PNG → 中文 report.md
```

GitHub Token 仅通过临时 `GITHUB_TOKEN` 环境变量提供，没有写入命令参数或任何
产物。自动化测试仍全部离线运行。

## 2. 样本 A：pallets/markupsafe

输入使用标准仓库 URL、默认最近 12 个日历月和默认分支：

```bash
python collect.py https://github.com/pallets/markupsafe --refresh
python analyze.py --selection data/raw/latest.json
```

结果：

| 项目 | 结果 |
|---|---:|
| 规范仓库 / 分支 | `pallets/markupsafe` / `main` |
| 数据集完整性 | 6/6 `complete` |
| 范围内 Commit | 11 |
| Merge commit | 4 |
| 识别到的机器人提交 | 0 |
| 当前 Open Issue | 5 |
| 范围内 Closed Issue | 5 |
| 非草稿 GitHub Release | 1 |
| Open / Closed 结果中排除的 PR | 10 / 7 |
| CSV、两张 PNG、报告 | 全部生成 |

本地报告：
`output/pallets__markupsafe--0b0582bf/20260814T092517Z/20260814T092523Z/report.md`

## 3. 样本 B：psf/requests

输入使用 `owner/repo`、显式日期范围和显式 `main` 分支：

```bash
python collect.py psf/requests \
  --from 2025-08-14 \
  --to 2026-08-14 \
  --branch main \
  --refresh
python analyze.py --selection data/raw/latest.json
```

结果：

| 项目 | 结果 |
|---|---:|
| 规范仓库 / 分支 | `psf/requests` / `main` |
| UTC 半开范围 | `[2025-08-14, 2026-08-15)` |
| 数据集完整性 | 6/6 `complete` |
| 范围内 Commit / Commit CSV 行数 | 119 / 119 |
| Merge commit | 10 |
| 识别到的机器人提交 | 34 |
| 当前 Open Issue | 147 |
| 范围内 Closed Issue | 165 |
| 非草稿 GitHub Release | 6 |
| Open / Closed 结果中排除的 PR | 86 / 495 |
| CSV、两张 PNG、报告 | 全部生成 |

本地报告：
`output/psf__requests--a3d1696c/20260814T092609Z/20260814T092613Z/report.md`

## 4. 异常与边界证据

- 当时的 96 项离线自动化测试全部通过；固定依赖在全新临时虚拟环境中重新安装后，测试、
  Ruff 检查和格式检查仍全部通过。
- 离线测试覆盖分页中断、限流等待超过上限、网络重试耗尽、字段缺失、哈希不匹配
  和路径逃逸。
- 报告测试覆盖完整零值、部分数据、不可用和不适用四种表达。
- 上游 Open Issue 不可用时仍会生成报告，但不会生成虚假的空年龄分布图。
- `octocat/Hello-World` 的大量 Issue 还用于真实部分数据冒烟检查：分页受限时报告
  显示已获取记录数和实际覆盖，不把未知部分写成零。它不是正式完整样本。

## 5. 已验证的直接依赖

| 类型 | 包 | 版本 |
|---|---|---:|
| 运行 | requests | 2.34.2 |
| 运行 | pandas | 3.0.5 |
| 运行 | matplotlib | 3.11.1 |
| 开发 | pytest | 9.1.1 |
| 开发 | ruff | 0.16.3 |

`requirements.txt` 和 `requirements-dev.txt` 使用上述精确 `==` 版本。MVP 按冻结
决策不额外引入锁文件或复杂依赖管理工具。

## 6. 验收结论

两个活动特征不同的公开仓库均无需修改代码即可完整运行。输入形式、默认与自定义
日期、默认与显式分支、Merge 和机器人保留、Issue/PR 排除、Release、同源指标、
两张图及中文事实报告均符合 MVP 基线。报告未输出项目评分、健康判断或采用建议。

## 7. 近期持久化任务历史技术验收（2026-10-12）

状态：实现与本机技术验收完成；**产品尚未签收**，待产品负责人在独立审查后确认。
本记录只覆盖需求第 9.5 节的 Apple Silicon macOS 内部开发版，不包含安装、签名、
公证、分发环境或其他平台，也没有推送或远程 CI 证据。

### 环境与隔离

- MacBook Air，Apple M5，16 GB；macOS 26.6.2（25G83），arm64。
- Python 3.14.6，Node 26.4.0，npm 11.17.0，Rust/Cargo 1.98.1。
- 应用源码提交：`e02e1fab18912ac32f8649e726c311bee0741e1c`；生产实现来自
  `7b72aa63600a860649f4a3cd85db4cd4d52c6b20`，两者之间只有格式修正。
- Python 使用指定 foundation 虚拟环境；工作树临时 `.venv` 符号链接满足既有
  `sidecar_interpreter()` 查找规则。测试及由终端启动的应用使用独立 `MPLCONFIGDIR`。
- 本次临时目录为 `/private/tmp/repobrief-history.dObUmH`，测试 identifier 为
  `com.repobrief.desktop.acceptance.r20261012115501`。实际 sidecar 参数为
  `~/Library/Application Support/com.repobrief.desktop.acceptance.r20261012115501/workspace`，
  与常规 `com.repobrief.internal` 不同。先核实数据库、规范化路径、PID/PPID/PGID，
  再创建数据；路径守卫的正确输入仅调用一次 stub，错误路径、常规目录、错误临时根和
  非数字 PID 四个反例均拒绝调用。

原样 `tauri dev --config` 已启动并验证隔离，但 CUA 不能直接绑定裸开发可执行文件。
通用名称 `RepoBrief` 曾打开已有 release 应用；识别其常规工作区后立即正常关闭，未在
其中输入或创建任务。主控批准仅在临时配置中增加唯一 productName、窗口标题和 app
bundle target，再用 `npm run tauri -- build --debug --config <临时配置>` 生成测试 `.app`。
后续 UI 验收以该唯一 bundle 路径绑定，并在每次重启前后复核同一测试工作区与进程。
这只是验收入口调整，不增加产品路径能力，也不构成分发包验收。

### 真实 Tauri WebView 场景

| 场景 | 实际结果 |
|---|---|
| 初始空工作区 | 显示“暂无任务历史。”，本机服务已连接。 |
| 首个公开仓库分析 | `pallets/markupsafe` 任务 `b53df77c…` 于 11:58:58 创建、11:59:03 完成；界面读取已校验事实报告。 |
| 完全退出与重开 | Web Inspector 的 Session Storage 表为空，并执行 Clear Session Storage。正常退出、确认旧进程消失后按守卫重启；未输入任务 ID 即发现完成任务，点击后重新读取报告。 |
| 图表与 JSON | 重开后两张 PNG 均显示实际图像；点击两个 JSON 链接分别打开 macOS 原生保存对话框，保存到本次临时目录。两份 JSON 均可解析且与快照文件逐字节一致。 |
| 重开后创建新任务 | 第二个 `pallets/markupsafe` 任务 `1e6d7606…` 于 12:03:53 创建、12:03:58 完成，报告可读。 |
| Tauri owner 消失 | `psf/requests` 任务 `e804c309…` 仍 running 时，守卫匹配 Tauri PID 15976 后仅对该 PID 发 SIGKILL；sidecar 15980 完成关闭，任务为 cancelled，进程组无残留。重启列表和详情显示“已取消”，无 worker 续跑。 |
| sidecar 无终态硬崩溃 | `microsoft/vscode` 任务 `b9096d58…` 仍 running；确认 sidecar 18792 的 PGID=PID，组内只有 sidecar、resource tracker 和 worker，父链检查通过后 SIGKILL 整组。SQLite 保持 running；Tauri 正常退出并回收短暂 defunct sidecar 后全组消失。重启后为 interrupted，显示 `Task interrupted after restart.`，无自动续跑或孤儿 worker。 |
| 缺失快照 | 停止应用后按计划脚本移动新建快照 `28bf789b…`；重启列表显示“报告缺失”。选择该任务清除此前正常报告正文，保留真实 completed 状态。 |
| 损坏快照 | 同一脚本只修改另一份新建快照 `17537761…` 的报告内容；重启列表显示“报告校验失败”，选择后不渲染正文。 |
| 正常/异常退出 | 正常关闭、owner 消失及 sidecar 硬崩溃后均完成进程核对；最后未发现本次 Tauri、sidecar、worker 或最初开发 CLI/Vite 残留。 |

第一份硬崩溃候选 `psf/requests` 在发信号前自然完成，`require_active_task` 拒绝继续，
没有执行 kill；因此重新创建了上表中的 `microsoft/vscode` 任务。硬崩溃后 sidecar 曾
以 `<defunct>` 等待 Tauri 回收，不是存活 worker；在退出 Tauri 后、重启前确认全组消失。
清空存储后的首次 CUA 观察曾自动重新打开已退出应用；正式重启证据另做一次完整退出、
进程检查和受守卫保护的启动，后续退出只通过进程表确认，不再调用会重开应用的 UI 观察。

原生保存证据：`metrics.json` 为 5804 字节，SHA-256
`43c74551843ed8bf0ad17ca31aec0997a7a62e2713c30ef5ed62e3c65ca6f6a7`；
`analysis-metadata.json` 为 6333 字节，SHA-256
`0778a1a3fb84dd166b6c9b5eea4dff485ec88fcd6b69a94e5f23d22eb1752702`。

### 自动化与 API 证据

- 全量 Python：381 passed，2 条 FastAPI/Starlette 测试依赖弃用警告。
- Ruff check 与 format check 通过；首次 format 检查发现新增 API 测试和计划示例格式差异，
  仅格式化后重验 API 13 项通过，并单独提交 `e02e1fa`。
- Vitest 26 passed；TypeScript/Vite 生产构建通过。
- Rust 5 passed；Clippy `--all-targets -- -D warnings` 通过。首次 Rust 运行因工作树无
  `.venv/bin/python` 而有 3 项失败，补齐上述本地链接后通过，未修改生产解释器查找规则。
- 现有测试保留并通过 shutdown→cancelled 与 recover_startup→interrupted 的不同断言；
  覆盖 SQL 上限/排序、列表七字段、空/错误状态、异步选择竞态、会话、来源及固定产物边界。
- 真实故障快照的界面检查完成后，关闭应用，用现有 API adapter/TestClient 对同一隔离
  数据复核：missing/invalid 报告均 409，正常报告 200，未发布报告 409；无会话 401、
  不允许 origin 403、不允许 Host 400、任意路径和未知产物 422，两个固定 JSON 产物 200。
  这是实际验收数据上的进程内 API 检查，不是 WebView 发出的实时 HTTP 请求。
  索引缺失 404 另由既有 API 自动化测试覆盖。
- `git diff --check` 与暂存差异检查通过；未修改生产代码或生命周期行为。

### 清理、观察与限制

封存快照包含无 owner write 的目录；直接 `rm -rf` 可能部分删除后失败，使数据库路径
守卫无法重试。主控批准最小清理修正：先验证本次两个根及所有后代无符号链接且真实路径
受控，再仅恢复这些测试目录的 owner rwx，最后按原守卫删除。加入一个指向 `/dev/null`
的临时测试 symlink 时，预检拒绝且所有目录 mode 保持原值；移除该测试链接后才清理。
可复现步骤已同步到实施计划。临时数据、配置、导出、测试 bundle 和本次 MPL 缓存均清理；
工作树 `.venv` 临时链接也已移除。没有向常规工作区提交任务、注入故障或执行删除；旧应用
误启动及关闭见上文，未将其生命周期过程表述为经过前后文件比对的零写入。

实际两个 markupsafe 任务各约 5 秒，报告和历史交互未观察到明显停顿；这不是基准或 SLA。
Web Inspector 可见既有 CSP 对 `ipc://localhost/desktop_session` 的拒绝及 Tauri 转用
postMessage 的提示，实际会话、报告和原生保存均工作；本次没有放宽 CSP。
CUA 的坐标滚动/控制台输入及个别截图请求不稳定，使用可访问元素、Storage 面板和实际
截图完成可见操作核对。正式签收、独立审查和远程 CI 不由本次本机记录代替。
