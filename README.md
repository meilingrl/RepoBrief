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

项目已在 2026-08-14 完成 **MVP 需求基线冻结**，即将进入技术设计阶段，
尚未开始实现数据采集和分析代码。已确认的产品与统计口径记录在需求、数据
定义和 ADR 中；代码实现不得静默偏离这些文档。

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
├── analyze.py                 # 清洗、统计和可视化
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
└── tests/
```

说明：`collect.py` 和 `analyze.py` 会在进入实现阶段时创建；当前文档不会假装
这些功能已经完成。现有依赖范围是首轮实现的候选约束，真实仓库验收后会改为
已经验证的精确版本。
