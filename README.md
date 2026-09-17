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

MVP 已于 2026-09-03 获得用户验收通过，基线标签为 `v0.1`。
当前不足与后续顺序见 [简明改进清单](docs/known-limitations.md)。
后续开发分支已增加一键运行入口；未发布变更见 [版本记录](CHANGELOG.md)，
不覆盖 `v0.1` 的原有行为。

2026-09-04 起按模块化单体维护：业务规则、应用用例、网络/存储/展示适配器与
命令行分离，图形界面将复用应用服务。见 [当前架构](docs/architecture.md) 与
[前端选型](docs/frontend-options.md)。用户已确认 React + TypeScript + Vite、FastAPI
以及 Tauri 2 桌面外壳；前端、接口服务和桌面安装包尚未实现。

项目已在 2026-08-14 完成 **MVP 需求基线和技术设计**。公开仓库数据采集、
原始 JSON、分页、限流、缓存、采集清单、数据清洗、处理后 CSV、核心统计、
两张图表和中文 Markdown 事实报告已经实现并通过离线测试。已确认的产品与统计
口径记录在需求、数据定义和 ADR 中；代码实现不得静默偏离这些文档。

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

## 文档导航

- [产品需求](docs/requirements.md)
- [数据口径](docs/data-definitions.md)
- [MVP 技术设计](docs/technical-design.md)
- [当前模块化架构](docs/architecture.md)
- [前端技术与交付形态](docs/frontend-options.md)
- [Web 与桌面共享技术栈决策](docs/decisions/0004-shared-web-desktop-stack.md)
- [Tauri 2 桌面外壳决策](docs/decisions/0005-tauri-desktop-shell.md)
- [桌面预览版产品基线](docs/decisions/0006-desktop-preview-product-baseline.md)
- [桌面预览版设计规格](docs/superpowers/specs/2026-09-06-desktop-preview-design.md)
- [MVP 验收记录](docs/acceptance.md)
- [当前不足与改进顺序](docs/known-limitations.md)
- [下一维护迭代与验收](docs/next-iteration.md)
- [版本记录](CHANGELOG.md)
- [初始产品范围](docs/decisions/0001-initial-product-scope.md)
- [MVP 统计与交付口径](docs/decisions/0002-mvp-statistics-and-delivery.md)
- [后续路线图](docs/roadmap.md)
- [开发约定](CONTRIBUTING.md)

## 项目结构

```text
RepoBrief/
├── repobrief.py               # 一键采集与分析（开发分支新增）
├── collect.py                 # 旧采集入口与兼容导出
├── analyze.py                 # 旧分析入口与兼容导出
├── repobrief/                 # 可复用 Python 包
│   ├── runtime.py            # 本地适配器装配
│   ├── cli/                  # 命令行交互
│   ├── application/          # 用例、请求、结果、进度事件
│   ├── domain/               # 清洗、指标、输入与质量规则
│   └── adapters/             # GitHub、存储、图表和报告
├── requirements.txt          # 运行依赖
├── requirements-dev.txt      # 测试与代码检查依赖
├── README.md
├── CONTRIBUTING.md
├── docs/
│   ├── requirements.md
│   ├── data-definitions.md
│   ├── technical-design.md
│   ├── roadmap.md
│   └── decisions/
├── data/
│   ├── raw/                   # API 原始数据，不提交仓库
│   └── processed/             # 处理后的 CSV，不提交仓库
├── output/                    # 图表与单仓库报告，不提交仓库
├── pytest.ini
└── tests/                     # 固定响应与离线自动化测试
```

说明：MVP 主链路已经实现。运行与开发直接依赖已按 2026-08-14 的双仓库真实
验收环境锁定为精确版本；验收证据见 `docs/acceptance.md`。
