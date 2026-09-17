# RepoBrief 当前架构与演进门槛

更新：2026-09-04。本文描述开发分支；原 MVP 设计保留为历史基线。
内部架构决策见 ADR-0003；前端/接口技术栈见 ADR-0004，桌面外壳见 ADR-0005，
预览产品基线见 ADR-0006 和 `frontend-options.md`。React + TypeScript + Vite、
FastAPI 与 Tauri 2 已选定；首批为 Apple Silicon macOS 本地受邀预览。

## 架构原则

RepoBrief 是持续演进的软件，不把低维护标准作为“简单”或“教学”的代价。
采用模块化单体：业务规则独立，副作用集中，接口明确，重要边界可自动验证。
暂不引入微服务；模块数量、框架数量和代码行数不作为成熟度评分。

## 当前文件与责任

```text
repobrief/
├── __main__.py                 # python -m repobrief
├── runtime.py                  # 本地装配：实现应用服务端口
├── cli/                        # 参数、环境变量、显示与退出码
│   ├── run.py
│   ├── collect.py
│   └── analyze.py
├── application/
│   ├── models.py               # ReportRequest / Result / ProgressEvent
│   ├── report.py               # 报告用例与 ReportBackend Protocol
│   └── analysis.py             # 不读写文件的 prepare_analysis
├── domain/
│   ├── errors.py               # 稳定的错误类别
│   ├── collection_rules.py     # 仓库、日期、公开性规则
│   ├── analysis_rules.py       # 身份、分类、质量状态等
│   ├── schemas.py              # CSV 列、指标版本、状态与分类规则
│   ├── cleaning/               # commits / issues / releases
│   └── metrics/                # common / commits / issues / releases / build
└── adapters/
    ├── analysis.py             # 校验输入、调用纯分析、发布本地产物
    ├── github/                 # config / ports / client / pagination / collection
    ├── storage/                # raw / analysis：快照、哈希、文件写入
    └── rendering/              # charts / markdown：读取公共指标进行展示

collect.py / analyze.py          # 旧命令与函数导出的兼容层
repobrief.py                     # 旧一键命令的薄启动器
tests/                          # 单元、集成、架构、用例与输出基线测试
.github/workflows/quality.yml    # 三平台质量检查配置，远程执行结果另行验收
```

## 依赖方向与运行方式

```text
CLI / 未来 FastAPI HTTP / 未来 Tauri 2 桌面入口
    → 应用请求 + ReportService
    → ReportBackend 端口
    ← runtime.LocalBackend 实现
        → GitHub 采集适配器 → 原始快照
        → 输入校验 → prepare_analysis → 清洗 / 统计
        → 文件与展示适配器 → CSV / JSON / PNG / Markdown
```

- `domain` 仅能引用本层；允许 pandas 承载表格计算，不读写文件。
- `application` 仅能引用本层和 `domain`，不导入 requests、Matplotlib、CLI 或装配模块。
- 适配器可以依赖业务规则和用例；不能反向调用 CLI 或装配入口。
- 业务模块不存在循环导入；包初始化不自动运行请求或任务。
- 原始分页、schema 版本、缓存键和统计公式均保持不变。
- CSV 导出和指标计算都来自同一批 DataFrame；图表、报告读取公共指标。

应用服务是同步调用，不是后台任务系统。阶段事件为 `collecting`、`collected`、
`analyzing`、`completed`；它们不冒充逐页进度或百分比。
`completed` 表示报告生成结束，不保证所有数据完整；看结果的 `status` 和各数据集状态。
预期错误向调用方传播；CLI 映射退出码，未来 HTTP 层映射结构化错误。
事件回调同步调用，应不抛异常；UI 桥接应先入队再通知界面。

桌面运行时由 Tauri 2 管理 Python/FastAPI sidecar 的启动、就绪检查和停止。React
只通过类型化接口访问应用服务；Tauri 专属文件、窗口和更新能力位于平台适配层，
不得成为业务规则的依赖。具体边界与安全要求见 ADR-0005。

## 数据和兼容性

选择文件、manifest、CSV、metrics、analysis metadata 仍使用原格式。
同一批次内不拼接不同采集时间的缓存；一键入口仍使用独立选择文件。
文件哈希只能检测内容变化，不能证明外部来源的真实性；不要把它描述为数字签名。
原子重命名保护单个文件/目录发布，但两个输出根不是数据库式跨目录事务，异常断电
仍需未来的恢复/清理策略。不要宣称已有完整事务或并发安全。

兼容层中的重导出不是新的扩展点。新增指标修改 `domain/metrics`，新增采集接口修改
`adapters/github`，UI 不得读取 Python 全局变量、解析终端文本或复制统计公式。
Matplotlib 使用全局绘图状态；未来多个任务应先采用独立 worker 进程，不能直接在
多个 HTTP 线程里并发画图。

## 质量门槛

合入前执行：

```bash
python -m pip check
python -m pytest -q
python -m ruff check .
python -m ruff format --check .
python -m compileall -q repobrief collect.py analyze.py repobrief.py
```

`test_architecture.py` 检查分层依赖、循环依赖、导入隔离与四种命令入口。
`test_application.py` 使用内存替身验证请求、事件、失败和部分数据，无需 HTTP。
`test_behavior_baseline.py` 固定重构前的 CSV/指标哈希，只规范化平台换行。
原有 110 项测试的业务断言保留，变更的是模块导入位置与依赖替换位置。

本次同环境验收：127 项测试通过；固定输入的 4 CSV、metrics JSON、2 PNG、report.md
与重构前逐字节一致。PNG 和报告含字体/渲染相关结果，不将跨平台字节一致作为门槛。
另外使用用户现有的 Starward 2026-09-03 原始快照离线复算，保留原分析时间进行比较：
4 CSV、metrics、2 PNG、Markdown 共 8 个产物全部逐字节一致；未更改原始快照和旧报告。
CI 已配置 Linux、macOS、Windows 的 Python 3.14 检查；未推送前不能声称远程矩阵通过。
Python 3.11+ 仍是历史需求目标，较低版本与依赖兼容性尚未验收，不作为已支持矩阵。

## 图形界面上线前必须完成

1. 类型契约：把剩余跨边界 `dict[str, Any]` 逐步替换成有版本的 DTO；加入静态类型检查。
2. 任务管理：任务 ID、状态持久化、失败原因、重试策略、取消、重启后恢复语义。
3. 资源管理：worker 并发上限、超时、数据集逐页进度、快照保留与清理预览。
4. API/IPC：参数和结果 schema、可访问产物 ID、结构化错误，禁止任意文件路径和任意 shell。
5. 安全：凭据留在后端；UI 不存 GitHub Token；Markdown/外部内容渲染防注入。
   本地 HTTP 也须 loopback、会话鉴权、来源/Host 校验与最小权限，不使用通配 CORS。
6. 交付：预览阶段完成可复现未签名构建、安装/卸载与真实环境冒烟；可信正式发布
   另行完成签名、公证、更新与回退验收。

本次先实现架构边界与回归护栏，不把以上未完成项隐藏在“已重构”的结论里。
