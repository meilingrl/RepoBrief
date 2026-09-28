# RepoBrief：GitHub 开源仓库活动简报

> Show the facts. Leave the judgment to you.
>
> 呈现事实，把判断留给你。

RepoBrief 面向所有希望了解开源项目活动情况的人。用户输入一个公开的 GitHub
仓库，程序采集并整理 Commit、Issue 和 Release 数据，生成带有统计口径、
图表及数据限制说明的可复查事实报告。

RepoBrief 不给项目打分，不判断项目“健康”与否，也不替用户决定是否采用、
参与或维护某个项目。

## 当前状态

`v0.1` MVP 已于 2026-09-03 通过产品验收；它仍是统计口径和命令行行为的历史基线。
当前状态、近期增量和验收边界只维护在 [下一迭代](docs/next-iteration.md)。重要
实现变化见 [版本记录](CHANGELOG.md)，不移动或覆盖 `v0.1`。

当前基线已实现模块化 Python 核心、任务与事件持久化、单 worker、恢复／取消、不可变
证据快照及受控报告读取，并贯通 FastAPI、React/Vite、Tauri 2 与 Python sidecar。首个
Apple Silicon macOS 内部图形闭环已于 2026-09-26 完成产品验收：可提交单个公开仓库、
查看真实状态与失败原因、阅读报告及保存两个 JSON 追溯产物，刷新可恢复已知终态，退出
后不遗留本轮后台进程。

这仍是内部开发环境验证版，不是可分发产品。完整退出后的任务自动恢复、分发环境 sidecar
资源解析、安装包、签名／公证，以及隐私、许可证、安全和真实安装环境验收仍未完成；对外
受邀预览必须作为独立增量重新确认范围。CI 配置也不等于远程 workflow 已实际通过。

## 第一版目标

- 一次分析一个公开 GitHub 仓库。
- 默认分析最近 12 个月，并允许用户调整时间范围。
- 接受 `owner/repo` 和标准 GitHub 仓库 URL。
- 默认分析仓库默认分支，也允许显式选择其他分支。
- 整理 Commit、Issue 和 Release 的客观数据。
- 保留 Merge commit 与机器人提交，并分别统计。
- 获取全部当前 Open Issue，以及分析时间范围内关闭的 Issue。
- 数据不完整时仍生成报告，同时清楚标明缺失范围。
- 生成处理后的 CSV、两张指定图和一份中文 Markdown 事实报告。
- 明确数据来源、统计口径、缺失和可能造成误判的因素。

第一版不分析 Pull Request，也不计算 Issue 首次外部响应时间。相关能力已记录
在路线图中。

## 处理流程

```mermaid
flowchart LR
    A["输入 GitHub 仓库"] --> B["GitHub API"]
    B --> C["保存原始 JSON 与采集清单"]
    C --> D["pandas 清洗"]
    D --> E["处理后 CSV"]
    D --> F["公共统计函数"]
    F --> G["图表"]
    F --> H["事实报告"]
    C --> I["完整性与覆盖范围"]
    I --> H
```

## 当前可运行：采集与分析

创建虚拟环境并安装开发依赖：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

开发分支推荐一键运行（`v0.1` 标签仍使用下面的两步入口）：

```bash
python repobrief.py pallets/markupsafe
```

也可使用包入口 `python -m repobrief pallets/markupsafe`。

新入口继承 `collect.py` 的日期、分支、页数、刷新和 `--data-dir` 参数，也支持
`--processed-dir`（默认 `<data-dir>/processed`）与 `--output-dir`（默认 `output`）。
每次运行使用独立 `data/raw/selection-*.json`，不读取或覆盖全局 `latest.json`；
缓存仍按相同的仓库、分支和日期范围复用。运行提示包含阶段、数据集完整性、缓存
来源及原始采集时间；标准输出只返回最终报告路径。不自动打开应用或删除数据。

以下两步教学入口保持兼容：

采集公开仓库：

```bash
python collect.py octocat/Hello-World
```

也可以指定日期、分支、分页上限或强制刷新：

```bash
python collect.py https://github.com/octocat/Hello-World \
  --from 2025-08-14 \
  --to 2026-08-14 \
  --branch master \
  --max-pages 100 \
  --refresh
```

可选 Token 通过环境变量 `GITHUB_TOKEN` 提供。程序不会接受命令行 Token，也
不会将 Token 写入文件。采集结果默认位于 `data/raw/`，最后一行会打印
`latest.json` 路径。该目录已被 Git 忽略。

验证原始页面哈希、清洗数据并生成 CSV、指标、图表和报告：

```bash
python analyze.py
```

默认读取 `data/raw/latest.json`，并在 `data/processed/` 的独立快照目录中生成：

- `commits.csv`；
- `open_issues.csv`；
- `closed_issues.csv`；
- `releases.csv`；
- `metrics.json`；
- `analysis-metadata.json`。

同时在 `output/` 的对应快照目录生成：

- `commits_by_month.png`；
- `open_issue_age_distribution.png`；
- `report.md`。

如需复算旧快照或使用其他输出位置，可以传入 `--selection` 和
`--processed-dir`、`--output-dir`。分析阶段不会请求 GitHub API，成功后最后一行
会打印 `report.md` 的路径。

运行离线测试与代码检查：

```bash
pytest
ruff check .
```

CSV、图表和报告都消费同一个内存指标对象；`metrics.json` 是它的可审计副本，
报告模板不会另算一套数字。

## 给 Python 初学者的数据结构说明

RepoBrief 在“获取 → 清洗 → 分析 → 可视化”过程中主要使用三种数据结构：

- **列表（list）**：按顺序放多条同类记录。例如一个 GitHub API 页面返回的
  Commit 集合就是列表，可以用 `for` 循环逐条处理。
- **字典（dict）**：用名字查找一条记录的字段。例如
  `commit["sha"]` 取得提交哈希，`metrics["commits"]` 取得 Commit 指标组。
- **DataFrame**：pandas 提供的二维表格，像带列名的电子表格。每行是一条记录，
  每列是一种字段，适合筛选、处理缺失值和按月份 `groupby` 汇总。

简单地说：列表回答“有哪些记录”，字典回答“一条记录有哪些字段”，DataFrame
回答“怎样批量清洗和统计这些记录”。采集适配器主要处理列表和字典，
`repobrief/domain/cleaning/` 把记录转换为 DataFrame，再供指标计算与 CSV 导出。

## 怎样增加一个统计指标

以“某类 Commit 数量”为例，建议沿着现有同源链路增加：

1. 先在 `docs/data-definitions.md` 写明输入字段、计算规则，以及零值、缺失和部分
   数据应该怎样表达；不要先写结论。
2. 在 `repobrief/domain/metrics/commits.py` 的 `build_commit_metrics()` 或对应数据集函数中计算一次，并用
   `metric()` 包装数值、单位、状态和限制说明。
3. 让 `build_metrics()` 把新指标放入公共指标对象。图表和报告只读取这个对象，
   不在模板里重复 `groupby` 或计算比例。
4. 在报告中用 `scalar_metric_text()` 等展示函数区分数字 `0`、“部分数据”、
   “不可用”和“不适用”。
5. 在 `tests/test_metrics.py` 至少覆盖正常值、完整零值、字段缺失和上游部分数据；
   如果指标进入报告，再补充 `tests/test_reporting.py` 或端到端断言。

这样可以从 `report.md` 的数字追溯到 `metrics.json`、处理后 CSV、清洗规则和原始
JSON，而不产生两套互相矛盾的算法。

## 阅读报告时要注意的数据局限

- Commit 数量不等于工作量、代码质量或项目价值；一次提交的大小差异可能很大。
- Issue 数量、年龄和评论数量不等于维护质量或真实响应速度；不同仓库使用 Issue
  的方式不同。
- GitHub Releases 只表示 GitHub Release API 中可见的记录，不一定覆盖包管理器、
  网站或其他渠道的发布。
- 贡献者身份按 GitHub 登录名、邮箱、姓名依次保守分组；它不等于真实人数，同一
  人可能出现多个身份键。
- 机器人识别只使用 GitHub actor 类型和以 `[bot]` 结尾的登录名，无法识别的身份
  不会被猜测成机器人。
- 分页上限、限流、请求失败或关键字段缺失会产生“部分数据”或“不可用”。它们不
  等于真实零值；请先查看报告顶部的完整性摘要。

## 文档入口

日常开发从以下文件开始：

- [当前状态、近期增量与两类验收门槛](docs/next-iteration.md)
- [产品需求与稳定验收合同](docs/requirements.md)
- [数据口径](docs/data-definitions.md)
- [当前模块职责与演进约束](docs/architecture.md)
- [开发、测试与协作约定](CONTRIBUTING.md)
- [重要实现变化](CHANGELOG.md)

<details>
<summary>历史、决策与方向性材料</summary>

- MVP 基线：[技术设计](docs/technical-design.md)、[验收记录](docs/acceptance.md)、
  [初始产品范围](docs/decisions/0001-initial-product-scope.md)、
  [统计与交付口径](docs/decisions/0002-mvp-statistics-and-delivery.md)。
- 架构与技术选型：[模块化边界](docs/decisions/0003-modular-core-and-ui-boundaries.md)、
  [共享 Web/桌面栈](docs/decisions/0004-shared-web-desktop-stack.md)、
  [Tauri 2 桌面外壳](docs/decisions/0005-tauri-desktop-shell.md)、
  [前端技术与交付形态](docs/frontend-options.md)。
- 完整桌面预览基线：[产品决策](docs/decisions/0006-desktop-preview-product-baseline.md)、
  [设计规格](docs/superpowers/specs/2026-09-06-desktop-preview-design.md)。
- 历史实施计划：[桌面后端基础](docs/superpowers/plans/2026-09-06-desktop-backend-foundation.md)、
  [React 界面](docs/superpowers/plans/2026-09-06-dossier-react-interface.md)、
  [Tauri 预览交付](docs/superpowers/plans/2026-09-06-tauri-preview-delivery.md)。
- 方向性材料：[历史不足清单定位](docs/known-limitations.md)、
  [路线图](docs/roadmap.md)。

以上材料用于追溯决策和约束，不替代当前状态页，也不作为逐项执行清单。

</details>

## 项目结构

```text
RepoBrief/
├── repobrief.py               # 一键采集与分析（开发分支新增）
├── collect.py                 # 旧采集入口与兼容导出
├── analyze.py                 # 旧分析入口与兼容导出
├── repobrief/                 # 可复用 Python 包
│   ├── runtime.py            # CLI 本地适配器装配
│   ├── desktop_runtime.py    # 桌面服务、worker 与工作区装配
│   ├── desktop_sidecar.py    # 本机 FastAPI sidecar 启动入口
│   ├── api/                  # 最小本机任务与报告路由
│   ├── cli/                  # 命令行交互
│   ├── application/          # 用例、请求、结果、进度事件
│   │   └── desktop/           # 任务、worker、快照的应用契约
│   ├── domain/               # 清洗、指标、输入与质量规则
│   └── adapters/             # GitHub、存储、图表、报告和桌面持久化
│       └── desktop/           # SQLite、worker、受控证据工作区
├── src/                       # React 单仓库桌面界面与 API client
├── src-tauri/                 # Tauri 外壳、sidecar 生命周期与原生保存桥接
├── package.json               # 前端与 Tauri 开发命令
├── requirements.txt          # 运行依赖
├── requirements-dev.txt      # 测试与代码检查依赖
├── README.md
├── CONTRIBUTING.md
├── docs/
│   ├── requirements.md
│   ├── data-definitions.md
│   ├── next-iteration.md      # 当前状态与近期增量唯一入口
│   ├── architecture.md
│   └── decisions/
├── data/
│   ├── raw/                   # API 原始数据，不提交仓库
│   └── processed/             # 处理后的 CSV，不提交仓库
├── output/                    # 图表与单仓库报告，不提交仓库
├── pytest.ini
└── tests/                     # 固定响应与离线自动化测试
```

说明：CLI 的 MVP 主链路与内部图形闭环已经实现；HTTP、React、Tauri 和开发环境 sidecar
已于 2026-09-26 完成目标机产品验收，但安装包与分发环境 sidecar 尚未交付。历史验收证据见
`docs/acceptance.md`，当前状态以 `docs/next-iteration.md` 为准。
