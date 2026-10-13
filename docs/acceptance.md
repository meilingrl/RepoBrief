# RepoBrief 验收记录

> 第 1–6 节保留 `v0.1` CLI MVP 的历史验收；第 7 节记录 2026-10-12 近期持久化任务
> 历史的本机技术验收；产品负责人已于 2026-10-13 签收已准备 Apple Silicon macOS
> 内部开发环境中的近期持久化历史增量，范围限于普通指针交互下的历史发现、报告重开和
> 两类 JSON 连续保存。旧 AXPress 禁用的根因仍未确定，冷 MPL 首次启动超时仍是开放跟进项。
> 本文不证明对外预览已就绪。当前状态见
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

状态：实现完成；2026-10-13 补留的原始 AX、原生导出文件和恢复归因证据已通过 I1/M1
复审；后续真实 RepoBrief 坐标鼠标复核满足本机普通指针连续保存场景。**产品负责人已于
2026-10-13 签收此限定增量**：已准备 Apple Silicon macOS 内部开发环境中的历史发现、报告
重开和普通指针连续保存两类 JSON。旧 AXPress 禁用的根因仍未确定，冷 MPL 首次启动超时
仍是开放跟进项；不能据此声称干净环境首次启动无异常。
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
  这是实际验收数据上的“in-process API verification with runtime startup/shutdown”，
  验证器在 GET 前调用 `runtime.start()`，结束时调用 `runtime.close()`；不是 WebView
  发出的实时 HTTP 请求。`final-api.json` 只能证明最终 API 响应，不能独立证明由哪次
  启动执行恢复。后续运行此验证器前必须先保存只读 SQLite 状态；若仍有活动任务则拒绝
  启动 runtime，并保留前后状态，避免验证器改变待证明的恢复结果。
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

### 2026-10-13 原生证据补留

独立审查指出上次原生 UI 观察缺少留存来源，且 API 验证器能执行恢复。这次只重复缺失的
原生场景，没有重跑 381/26/5 全量门禁，也没有修改生产功能。构建源码 HEAD 为
`8d3a75afaaacf1c34c74a4d28804f8def83d87a3`，测试 identifier 为
`com.repobrief.desktop.acceptance.r20261013144358`；使用新的 mktemp 根、独立 MPL 缓存和
唯一临时 debug `.app`。实际 workspace 位于该测试 identifier 下，完整路径/PID 守卫
通过后才创建任务和注入故障。前一次锁屏中止的测试根和进程已先复查清理完毕。

本地 ignored 证据目录为 `.superpowers/sdd/2026-10-12-persistent-task-history/task-4-native-evidence/`，
`scenario-index.md` 按时间、任务、快照、PID/PGID 映射原始记录；15 份 AX 返回同时保留
JSON 原文与未改写的文本副本。它们是本地复审材料，未作为远程 CI 或公开发布的附件。

| 场景 | 补留证据与结果 |
|---|---|
| 空工作区、退出与发现 | `01` 为连接成功及“暂无任务历史”；`03` 记录旧进程消失；`04` 在新进程中未输入任务 ID 即发现历史。首任务为 `f6042cbb…`，快照 `d170490a…`。 |
| 报告及两张图 | `05` 完整 AX 含“已校验”、快照 ID、报告正文和两张图表 image 元素；重开后另外两个新任务完成。 |
| 原生 JSON 保存 | `25` 与 `27` 为实际点击 Save 前的 enabled 原生 sheet；`28` 记录两个已保存文件与快照逐字节相等。`exports/` 和 `snapshot-reference/` 保留两份 JSON 供复算，未含 Token 或绝对路径。 |
| owner 消失 | `10–12` 记录任务 `0d8719d5…` 从 running 变 cancelled；仅终止 owner 45604，sidecar 45608 正常收尾，重启前进程清空；原始 AX 显示“已取消／尚未发布”。 |
| 无终态硬崩溃 | `13–17` 记录任务 `03f896a1…`：严格守卫后终止 PGID 55805，重启前只读 SQLite 仍为 running。仅实际 Tauri 57239 启动 sidecar 57252 后，于 07:00:15Z 保存只读 SQLite 的 interrupted 结果，再保存 UI AX；此前和本轮其余时间均未运行 TestClient 或额外验证器 runtime。后续进程表只有 sidecar，没有 worker 续跑。 |
| missing/invalid 清除旧正文 | `21–24` 分别保留先打开可用报告、再选择坏快照的 AX。`e874f9e2…` 显示“报告缺失”，`97106898…` 显示“报告校验失败”；两者完整 AX 均无此前报告正文和图表。 |
| 清理 | `29–32` 记录正常退出、进程清空、bundle/MPL 根核验、81 个受控目录恢复 owner rwx，以及测试 app-data、scratch、bundle、MPL 和临时 `.venv` 链接全部不存在。仅 ignored 证据副本保留。 |

本轮保存的 `metrics.json` 为 5804 字节，SHA-256
`6748188bbfdcfe9f21e4d9f7c3488287eaf5538c06d2a10521a139dfe37eac58`；
`analysis-metadata.json` 为 6333 字节，SHA-256
`d9761943950fa3d22118b14210cb056412bdb524d37a898c99f9237c53411a97`。

以下限制和历史观察保留供复审和产品决策：

- 首次使用全新 MPL 缓存时，原生 AX 显示 sidecar 就绪超时。随后仅导入 sidecar 模块的
  诊断输出 Matplotlib 正在构建字体缓存，耗时 10.51 秒，超过现有 8 秒等待。主控批准
  在确认唯一应用已退出、工作区仍为空后复用该缓存重试一次，启动成功。没有放宽超时，
  没有手工启动 runtime；本证据只覆盖已准备开发环境中的历史闭环。
- 此次补留运行中，部分原生 Save sheet 的 Save/New Folder 持续禁用；当时只能在重启后的
  不同实例分别保存 metrics 与 metadata。后续新的隔离 RepoBrief 运行已用普通坐标鼠标在
  同一进程、未观察到重启的情况下连续保存两份文件，满足本机普通指针交互场景；一次成功
  运行不能解释旧 AXPress 禁用，也不能排除产品、rfd/Tauri 或 macOS 原生层的间歇性问题。
  旧失败 sheet 和成功 sheet 仍作为历史证据保留。

### 2026-10-13 原生保存首次定向调查（历史阻塞）

复审已接受 I1 原生证据与 M1 恢复归因修正，但原生保存禁用仍阻止本增量技术验收收口。
在源码 `b634f82be353ad5e253692a3b6edc48235a5de7d` 新建测试 identifier
`com.repobrief.desktop.acceptance.r20261013175728`，先预热独立 MPL 缓存，再启动唯一 debug
应用。全程为同一 Tauri PID 99296、sidecar PID/PGID 99355，没有重启应用。真实 UI 创建
`pallets/markupsafe` 任务 `33b763cb…`，验证快照为 `59155ab8…`。

三个临时目标目录均为当前用户所有、mode 0755、可写，相关目标文件在各组开始前不存在。
本轮未使用 `setValue` 或文件系统写入替代原生保存；实际 AX、操作时间、目录权限、文件
时间和进程记录保存在本地 ignored 的
`.superpowers/sdd/2026-10-12-persistent-task-history/task-4-save-evidence/`，入口为
`scenario-index.md`。26 份 AX 原始返回与文本副本经过全字符串指纹核对。

| 定向观察 | 结果与边界 |
|---|---|
| 首个 metrics 面板 | 未修改文件名或目录前已禁用；原生输入目录并 Return、文件名失焦后仍禁用，排除这些动作是必要触发条件。 |
| 键盘编辑试验 | 首次加入 `x` 后启用，退格恢复文件名仍可保存；后续 metadata 重复相同编辑却仍禁用，因此不能将其写成可靠恢复步骤。 |
| 外部状态变化 | 两次点击请求均被 CUA 报告应用外部改变而中断；文件实际存在，其中第二次文件时间早于代理点击。保留文件和提示，不将其计入受控连续保存成功。 |
| 无干扰最终对 | 在新的 `exports-c` 中，metrics 默认文件名面板启用，Return 后关闭并生成 5804 字节文件，与快照逐字节一致；紧接着 metadata 默认文件名面板禁用，Return、编辑及焦点往返均无效，最终未生成文件。 |
| 前台激活假设 | Finder 原生打开已运行的唯一 `.app` 后 PID 不变，完整 AX 的文件名、目录、焦点与 Save 禁用状态均不变；此尝试未解除问题。 |

最终 metrics 的 SHA-256 为
`6a651daaa48dac47c16c2b755ce357fe906b125840ae4b24cfe5fda44e996cab`。
现有源代码表明应用把固定文件名交给 dialog/rfd 的原生面板，再等待用户选择；这些观察
在本次运行结束时仍不足以区分产品／rfd 生命周期、macOS 面板状态与 CUA 交互，因此未改
生产代码，也未重跑全量门禁。**本次运行没有通过无需重启的受控连续保存，是后续 I2 分层
调查的历史输入；下一节补充普通坐标路径的成功场景，但不追溯解释本次 disabled 的根因。**

最后一次 CUA 取消动作遇到 native pipe closed，尚未执行 Cmd-Q。完整路径与进程守卫
通过后仅向 owner 99296 发送一次 SIGTERM，sidecar 自行退出；未继续重试界面。仅对
本轮限定根执行清理，恢复 31 个受控目录的 owner rwx。最终 app-data、scratch、bundle、
MPL 缓存和精确 `.venv` 链接均不存在，旧 PID/PGID 无残留；证据副本保留供复审。

### 2026-10-13 原生保存坐标复核与证据边界（I2 根因未定）

在源码 `780dfbe948cc4b6a8f857a0644a72d715a8f3aec` 上做了四组对照，但留存强度不同：纯 AppKit
和模拟 rfd shielding window level 只保留源码，运行观察只存在于本任务 CUA 工具 transcript；
非 fetch 的锁定 Tauri/rfd 对照没有独立源码、AX、事件或构建日志；完整
`fetch → arrayBuffer → invoke → spawn_blocking → blocking_save_file` 对照保留源码、Rust
事件日志和两个输出文件，但没有面板 AX／截图、临时 `Cargo.lock` 或构建日志。这些对照提供
诊断线索，不能由本地证据目录独立排除默认文件名、rfd/Tauri 或原生面板层。

最后使用新的 identifier `com.repobrief.desktop.acceptance.r20261013184916` 和独立工作区启动
真实 RepoBrief；保留时间线记录同一 Tauri PID 43390／sidecar PID 43409，操作期间没有观察到
应用重启。该进程创建 `pallets/markupsafe` 任务 `f2ff42a0…`，快照为 `cd2f4de4…`。只用
普通坐标鼠标依次点击报告中的两个 JSON 链接和原生 Save：

| 同进程坐标连续保存 | 原生面板与文件结果 |
|---|---|
| `metrics.json` | 默认文件名，目标 `coordinate-exports`，Save enabled；5804 字节，SHA-256 `1fdd0658ebbebc0542312d92886ff4fea9811a0faf05372190176b34eb80ecc3`，与快照逐字节一致。 |
| `analysis-metadata.json` | 紧接上一项；时间线记录同一 PID 且未观察到重启；同一目标目录、默认文件名、Save enabled；6333 字节，SHA-256 `31f634dfb56b4d0fc56727b3b6079801bc9096667d8ec484ca084dd40e3e108f`，与快照逐字节一致。 |

本地 ignored 证据入口为
`.superpowers/sdd/2026-10-12-persistent-task-history/task-4-save-diagnosis-20261013184916/evidence-index.md`，
其中逐项标出原始文件、transcript-only 观察和缺口。三份面板 AX 是 CUA 返回的逐字文本副本，
没有保留截图字节或 CUA JSON envelope；实际输出、快照引用和字节比较可独立复算。

这次新隔离运行足以证明：真实 RepoBrief 的普通指针路径在同一进程且未观察到重启时，可以连续
保存两类 JSON，文件与快照一致，满足本机普通指针交互技术场景。它不能确定旧 AXPress disabled
的根因，不能宣称已排除产品或原生层，也不能将问题确定归因于 AX。因为没有确认产品侧修复点，
本轮没有生产代码修复。可人工复核的最小路径是：在同一实例用普通鼠标点击 metrics 并保存，
再点击 metadata 并保存，最后分别与快照同名文件做字节比较。

`cleanup-result.json` 和 `final-process-check.json` 记录本次运行实例、app-data、scratch、debug
bundle、MPL、临时 `.venv` 及对照临时根最终不存在；强守卫源码和逐项 preflight 日志没有留存，
不能仅凭目录独立审计 guard 实现。`src-tauri/target` 仍保留诊断 Cargo build cache，因此清理结论
不包括全部构建缓存。全新 MPL 字体缓存可能超过现有 8 秒 sidecar 就绪等待的冷首启限制仍然有效；
本结果不外推为干净安装首次启动、分发或其他平台验收。

产品负责人于 2026-10-13 根据 `19da90d2c132af356f32344a26a63bb208d7936d`
的独立复审结论完成签收。该决定只覆盖已准备 Apple Silicon macOS 内部开发环境中的普通
指针路径：完全退出并重启后发现既有任务、重新打开已校验报告，以及在同一应用进程中连续
保存 `metrics.json` 与 `analysis-metadata.json`。旧 AXPress 下 Save disabled 的根因和冷
MPL 首次启动超过现有就绪等待仍为开放跟进项；本签收不等于对外受邀预览或发布。
