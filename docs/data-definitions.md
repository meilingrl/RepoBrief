# 数据口径与解释边界

- 文档状态：已冻结
- 最近更新：2026-08-14
- 决策依据：ADR-0001、ADR-0002

本文档定义 RepoBrief 的统计对象。实现代码、CSV 字段、图表和报告必须与本文档
保持一致。

## 1. 可追溯链路

所有最终数字必须遵循同一条链路：

```text
GitHub API 原始 JSON
→ 明确的清洗与排除规则
→ 处理后 CSV
→ 可测试的统计函数
→ 图表数据与报告事实
```

报告生成阶段不得重新请求 GitHub API。图表和报告不得复制一套与统计函数不同
的计算逻辑。

## 2. 通用采集字段

采集清单至少按数据集记录：

| 字段 | 含义 |
|---|---|
| `repository` | 规范化的 `owner/repo` 标识 |
| `branch` | Commit 数据使用的分支；非 Commit 数据可为空 |
| `collector_version` | 用于判断缓存兼容性的采集器版本 |
| `collected_at` | 原始请求完成或缓存最初生成的 UTC 时间 |
| `data_source` | `api` 或 `cache` |
| `requested_from` | 请求开始日对应的 UTC 时间 |
| `requested_to_exclusive` | 请求结束日后一天的 UTC 00:00 |
| `actual_from` | 已获取记录中用于范围判断字段的最早 UTC 时间；无记录时为空 |
| `actual_to` | 已获取记录中用于范围判断字段的最晚 UTC 时间；无记录时为空 |
| `records` | 实际保存的记录数；仅在状态不是 `unavailable` 时使用 |
| `pages_fetched` | 已完成请求的页数 |
| `completeness` | `complete`、`partial` 或 `unavailable` |
| `limitation_note` | 不完整、不可用或特殊排除的原因 |

数据集至少分为 `repository`、`commits`、`latest_commit`、`open_issues`、
`closed_issues` 和 `releases`，不得仅用一个全局状态覆盖它们。

时间统一保存为带 `Z` 或 `+00:00` 的 ISO 8601 UTC 格式。CSV 中的未知值保持
为空，不得写成 `0`、空字符串含义的伪值或虚构日期。

## 3. 时间范围

- 命令行日期格式为 `YYYY-MM-DD`。
- 默认结束日为采集时的 UTC 日期。
- 默认开始日为结束日向前推 12 个日历月的同一日期；若该日期不存在，使用
  对应月份最后一天。
- 开始边界包含，结束日后的 UTC 00:00 不包含。
- 月份分组使用 UTC 自然月 `YYYY-MM`。
- GitHub 返回的时间先解析为带时区时间，再转换为 UTC。

仓库元数据中的 `private` 必须明确为 `False` 才能继续。字段缺失或为 `True` 时
停止采集；可选 Token 能够访问仓库不改变 MVP 仅支持公开仓库的范围。

## 4. Commit

### 4.1 范围与日期

- 分析范围和月份使用 `commit.committer.date`。
- `commit.author.date` 同时保存为 `author_date`，但不决定范围归属。
- 范围内最近提交来自处理后的 Commit 数据。
- 所选分支最新提交通过独立的单条查询获得，不受分析范围限制。
- 两个“最近提交”必须在 CSV 或采集清单及报告中使用不同字段名和标签。

### 4.2 Merge commit

当 Commit 的 `parents` 数组长度大于 1 时，`is_merge` 为 `True`。不得仅凭
Commit message 是否以 `Merge` 开头判断。

Merge commit 保留在总数、月度数量和贡献者分布中，同时单独报告数量和占比。

### 4.3 机器人

满足任一条件时，`is_bot` 为 `True`：

1. GitHub API 返回的作者或提交者 actor `type` 为 `Bot`；
2. 作者或提交者 GitHub login（忽略大小写）以 `[bot]` 结尾。

每条机器人记录保存 `bot_reason`。姓名、提交信息或普通邮箱中出现 `bot` 不足以
单独判定机器人。无法获得 actor 时按未识别处理，而不是把未知身份算作机器人。

机器人提交保留在总数中，同时单独报告数量和占比。

### 4.4 贡献者身份

贡献者使用 Commit 作者身份，而不是提交者身份。`contributor_key` 依次取：

1. `login:<lowercase GitHub login>`；
2. `email:<trimmed lowercase email>`；
3. `name:<trimmed, collapsed-whitespace, lowercase name>`；
4. 三者都缺失时为空，显示为“身份不可用”。

系统不进行模糊姓名匹配，不猜测两个邮箱或姓名属于同一人。身份不可用记录仍
保留在 Commit 总数中，但贡献者分布应单独显示“身份不可用”。

### 4.5 Commit message 工作类型

分类只检查 Commit message 第一行，先去除首尾空白并转为小写。每条提交只能
获得一个标签，确保各类别数量之和等于 Commit 总数。

先识别开头的 Conventional Commit 形式 `type(scope)!:` 或 `type:`；若没有
识别到，再使用完整单词边界关键词。固定顺序如下：

| 优先级 | 标签 | Conventional type / 关键词 |
|---:|---|---|
| 1 | `revert` | `revert`；`revert`、`rollback` |
| 2 | `dependency` | `deps`；`dependabot`、`dependency`、`dependencies`、`bump` |
| 3 | `fix` | `fix`、`bugfix`、`hotfix`；`fix`、`fixed`、`bug`、`hotfix`、`regression` |
| 4 | `feature` | `feat`、`feature`；`add`、`implement`、`introduce`、`feature` |
| 5 | `docs` | `docs`、`doc`；`docs`、`documentation`、`readme` |
| 6 | `test` | `test`、`tests`；`test`、`tests`、`spec`、`coverage` |
| 7 | `refactor` | `refactor`；`refactor`、`cleanup`、`restructure` |
| 8 | `performance` | `perf`、`performance`；`performance`、`optimize`、`optimization` |
| 9 | `build_ci` | `build`、`ci`、`cd`；`build`、`workflow`、`pipeline` |
| 10 | `maintenance` | `chore`、`style`；`chore`、`maintenance`、`style`、`format`、`lint` |
| 11 | `other` | 没有匹配到以上规则，或 message 缺失 |

“最常见工作类型”只表示此启发式规则对提交标题的分类结果，不代表实际工作量。
报告必须显示 `other` 数量和占比。

### 4.6 Commit 处理后字段

Commit CSV 至少包含：`repository`、`branch`、`sha`、`message_subject`、
`author_name`、`author_email`、`author_login`、`author_date`、`committer_date`、
`contributor_key`、`is_merge`、`is_bot`、`bot_reason`、`work_type`。

## 5. Issue

GitHub Issue API 结果中出现 `pull_request` 字段的记录是 Pull Request，必须在
清洗阶段排除，并在 `analysis-metadata.json` 中记录排除数量。原始采集清单和
页面 JSON 不得被分析阶段反向修改。

### 5.1 采集集合

```text
采集时全部当前 Open Issue（不限制 created_at）
+
closed_at 位于分析范围内的 Closed Issue
```

Open 与 Closed 是两个独立数据集和 CSV。Open Issue 的 `state` 必须在采集时
为 `open`；Closed Issue 的范围判断字段是 `closed_at`。

### 5.2 Open Issue 年龄

年龄为 `collected_at - created_at` 的完整天数，向下取整。`created_at` 缺失、
无法解析或晚于 `collected_at` 时年龄不可用，不得填零。

年龄图使用固定分组：

- `0–29 days`；
- `30–89 days`；
- `90–179 days`；
- `180–364 days`；
- `365+ days`；
- `unknown`（只在存在不可用年龄时显示）。

中位数只使用可用年龄，并同时报告可用与不可用数量。分组表示时间长度，不代表
处理是否及时。

### 5.3 评论数量

只有 API 字段 `comments` 明确等于整数 `0` 时，才计入“无评论 Open Issue”。
字段缺失或无法解析时为未知，不得算作零。第一版不请求评论详情，也不计算首次
外部响应时间。

### 5.4 Issue 处理后字段

Issue CSV 至少包含：`repository`、`number`、`title`、`state`、`created_at`、
`closed_at`、`comments`、`author_login`、`html_url`。Open Issue CSV 另含
`age_days` 和 `age_bucket`。

## 6. Release

- 范围判断使用 `published_at`，不使用 `created_at`。
- `draft == True` 的记录不进入处理后 Release CSV 或指标；若 API 返回，则保留
  在原始页面 JSON，并在 `analysis-metadata.json` 中记录排除数量。
- `prerelease == True` 标记为 `prerelease`，否则为 `stable`；两类都保留并
  分别统计。
- 相邻发布间隔按 `published_at` 升序排列后计算，单位为天。
- 少于两个可用发布时间时，发布间隔为不可计算，不显示为零。
- Release CSV 至少包含 `repository`、`id`、`tag_name`、`name`、
  `published_at`、`release_type`、`html_url`。

GitHub Release 不一定等于项目的全部实际发布。缺少记录不能推出项目没有发布。

## 7. 数据完整性与指标传播

| 状态 | 含义 | 报告表达 |
|---|---|---|
| `complete` | 在声明口径内完成采集 | 显示统计值，包括真实 `0` |
| `partial` | 只获得部分记录 | 显示“已获取部分数据”及覆盖范围；指标明确为部分值 |
| `unavailable` | 无法获得该类数据 | 显示“不可用”及原因，不显示 `0` |

指标状态继承其所有输入数据集中最弱的状态。一个指标依赖多个数据集时，只要任一
必需输入不可用，该指标就不可用；任一输入为部分数据时，指标不得标为完整。

报告顶部显示所有数据集的完整性摘要；受影响指标旁再次显示状态和原因。

## 8. 缓存

缓存键至少包含 `repository`、`branch`、`requested_from`、
`requested_to_exclusive` 和 `collector_version`。只有状态为 `complete` 的对应
数据集可以默认复用。`--refresh` 跳过所有匹配缓存。

复用缓存不能修改原始 `collected_at`。报告必须显示 `data_source=cache`，避免将
旧快照误认作本次实时采集。

## 9. 核心指标计算

所有计数均以对应处理后 CSV 的行数或布尔列求和获得，不得从报告模板重新计算。
占比只有在分母大于零且输入数据可用时计算；完整数据集中的零行可以报告计数
`0`，但占比和中位数显示“不适用”，不得伪造为 `0%` 或 `0 days`。

| 指标 | 输入与计算 | 零值、缺失与不完整处理 |
|---|---|---|
| 每月提交数量 | Commit CSV 按 `committer_date` 的 UTC `YYYY-MM` 分组计数；请求范围内无记录的月份补真实 `0` | Commit `partial` 时仅显示已获取数量并标注部分数据；`unavailable` 时不作图 |
| 有提交月份数量 | 每月提交数量中大于 `0` 的月份数 | 完整且无提交时为 `0` |
| 提交较频繁月份 | 每月提交数量的最大值及所有并列月份 | 无提交时表述“分析期内提交记录为 0”，不选月份 |
| 分析期内最近提交 | `committer_date` 最大值 | 完整但无提交时为“不适用”；部分数据时标注只代表已获取记录 |
| 分支最新提交 | `latest_commit` 查询的 `committer_date` | 查询不可用时为“不可用”，不从范围数据猜测 |
| Merge 数量与占比 | `is_merge == True` 数量；除以 Commit 总数 | 总数为 0 时数量为 `0`、占比“不适用” |
| 机器人数量与占比 | `is_bot == True` 数量；除以 Commit 总数 | 只表示按规则识别到的机器人；总数为 0 时占比“不适用” |
| 贡献者分布 | 按 `contributor_key` 分组计数并除以 Commit 总数，身份缺失单列 | 不丢弃身份缺失提交；部分数据时所有占比均标注部分数据 |
| 工作类型分布 | 按 `work_type` 分组计数并除以 Commit 总数 | message 缺失进入 `other`；总数为 0 时各类别计数为 `0`、占比“不适用” |
| Open Issue 数量 | Open Issue CSV 行数 | 完整且无记录时为 `0` |
| Closed Issue 数量 | Closed Issue CSV 行数 | 只表示 `closed_at` 在范围内的 Issue；完整且无记录时为 `0` |
| Open Issue 年龄分布 | 可用 `age_days` 按固定 bucket 计数，不可用年龄进入 `unknown` | Open Issue 数据不可用时不作图；部分时明确为已获取记录分布 |
| Open Issue 年龄中位数 | 可用 `age_days` 的中位数 | 无可用年龄时为“不适用”，并报告不可用年龄数 |
| 无评论 Open Issue 数量 | `comments` 明确为整数 `0` 的行数 | 缺失评论数不进入分子，并单列未知数量 |
| Release 数量 | 非 Draft Release CSV 行数，并按 `release_type` 分组 | 完整且无记录时为 `0`，文字限定为 GitHub Releases |
| 最近 Release | `published_at` 最大值 | 无 Release 时为“不适用”，不得推断项目未发布 |
| Release 间隔 | `published_at` 升序后相邻时间差（天），并报告列表与中位数 | 少于 2 条可用时间时为“不适用”，不显示 `0 days` |

报告中的中性事实示例：

- “2026-03 观测到 42 条提交记录，为分析期内并列最高月份之一。”
- “按本报告规则识别的机器人提交为 18 条，占已获取提交的 12.5%。”
- “Open Issue 年龄中位数为 97 天；3 条记录因创建时间缺失未参与中位数。”
- “分析范围内未获取到 GitHub Releases 记录。”

不得将上述事实改写为工作量、贡献价值、维护效率、健康程度、人员风险或采用
建议。

## 10. 图表来源

- `commits_by_month.png` 只使用“每月提交数量”统计结果，横轴包含请求范围内
  所有 UTC 月份，包括完整采集后确认的零提交月份。
- `open_issue_age_distribution.png` 只使用 Open Issue 年龄 bucket 统计结果；
  `unknown` 仅在存在不可用年龄时显示。
- 任一图所需数据集为 `unavailable` 时仍生成报告，但不伪造空图；报告在原图
  位置显示不可用原因。

## 11. 已知限制

- GitHub API 的分页、限流、网络和权限可能造成数据不完整。
- 默认分支不能代表所有分支的开发活动。
- 同一个人可能使用多个姓名、邮箱或 GitHub 身份，本项目不进行模糊合并。
- Merge commit 和机器人识别依赖可获取的 GitHub 字段，仍可能与项目自己的
  定义不同。
- Commit message 是自由文本，单标签关键词分类可能无法识别或分错类别。
- 提交次数无法反映修改规模、难度或质量。
- Issue 数量会受到项目规模、用户数量和管理习惯影响。
- 项目可能在 GitHub 之外处理反馈或发布软件。
- 仓库迁移、历史重写、Squash merge 和删除记录会改变统计结果。
