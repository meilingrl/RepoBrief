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

## 计划中的处理流程

```mermaid
flowchart LR
    A["输入 GitHub 仓库"] --> B["GitHub API"]
    B --> C["保存原始 JSON 与采集清单"]
    C --> D["pandas 清洗"]
    D --> E["处理后 CSV"]
    E --> F["公共统计函数"]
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

## 文档导航

- [产品需求](docs/requirements.md)
- [数据口径](docs/data-definitions.md)
- [MVP 技术设计](docs/technical-design.md)
- [初始产品范围](docs/decisions/0001-initial-product-scope.md)
- [MVP 统计与交付口径](docs/decisions/0002-mvp-statistics-and-delivery.md)
- [后续路线图](docs/roadmap.md)
- [开发约定](CONTRIBUTING.md)

## 计划中的项目结构

```text
RepoBrief/
├── collect.py                 # 获取 GitHub 数据
├── analyze.py                 # 清洗、统计、图表和事实报告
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

说明：MVP 主链路已经实现。现有依赖范围是首轮实现的候选约束，真实仓库验收后
会改为已经验证的精确版本。
