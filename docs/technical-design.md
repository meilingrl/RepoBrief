# RepoBrief MVP 技术设计

> 历史基线说明：本文保留 MVP 的设计依据，不是当前文件结构或实施清单。2026-09-04
> 起，代码组织与入口边界以 `architecture.md` 和 ADR-0003 为准；当前状态与近期增量
> 以 `next-iteration.md` 为准。统计口径、MVP 快照 schema 和数据完整性原则未改变。

- 文档状态：可实施
- 版本：1
- 日期：2026-08-14
- 上游依据：`docs/requirements.md`、`docs/data-definitions.md`、ADR-0001、
  ADR-0002

## 1. 设计目标

本设计把已冻结需求转换为可测试的程序边界，持续维护以下追溯链路：

```text
GitHub REST API
→ 分页原始 JSON 与采集清单
→ pandas 清洗后的 CSV
→ 公共指标对象与 metrics.json
→ 两张图和中文 Markdown 事实报告
```

设计优先保证统计正确、失败可见和初学者可读。MVP 不引入 Web 框架、数据库、
Docker、异步网络库、插件系统或复杂配置框架。

## 2. 运行入口与代码边界

MVP 保留两个直接运行的 Python 文件，不为了架构感提前拆成多层包：

| 文件 | 职责 | 禁止事项 |
|---|---|---|
| `collect.py` | CLI、输入与日期解析、GitHub 请求、分页、重试、原始 JSON、缓存和采集清单 | 不导入 pandas，不计算报告指标，不生成图表 |
| `analyze.py` | 读取采集清单、清洗 DataFrame、保存 CSV、计算指标、生成图表和报告 | 不导入 requests，不访问网络，不修改原始 JSON |

每个阶段使用清楚的独立函数。函数增长到难以理解时才考虑拆包；拆包不得改变
上述依赖方向。

## 3. 命令行接口

### 3.1 采集

```bash
python collect.py OWNER/REPO \
  [--from YYYY-MM-DD] \
  [--to YYYY-MM-DD] \
  [--branch NAME] \
  [--max-pages 100] \
  [--refresh] \
  [--data-dir data]
```

- 仓库位置参数接受 `owner/repo` 或标准 GitHub 仓库主页 URL。
- `--from` 和 `--to` 必须同时符合数据口径中的 UTC 日期规则；省略时使用最近
  12 个日历月。
- `--branch` 省略时使用仓库元数据中的 `default_branch`。
- `--max-pages` 必须是正整数，默认 100，分别作用于每个分页数据集。
- `--refresh` 跳过缓存并创建新快照。
- `--data-dir` 主要供测试和非默认工作目录使用。
- Token 只读取环境变量 `GITHUB_TOKEN`，没有命令行 Token 参数。

成功或部分成功时，程序最后一行打印机器可读的采集选择文件路径，例如：

```text
data/raw/latest.json
```

### 3.2 分析

```bash
python analyze.py \
  [--selection data/raw/latest.json] \
  [--processed-dir data/processed] \
  [--output-dir output]
```

- 默认读取最近一次采集选择文件，也允许显式指定，确保旧快照可复算。
- 输出目录由采集快照 ID 隔离，避免不同仓库或快照互相覆盖。
- 成功生成报告后打印 `report.md` 的实际路径。

### 3.3 退出码

| 退出码 | 含义 |
|---:|---|
| `0` | 已生成采集清单或事实报告；其中可以包含明确标注的部分/不可用数据 |
| `2` | 命令行输入、日期范围或仓库格式无效 |
| `3` | 仓库不存在或不可访问、仓库为私有、显式分支无效等致命前置错误 |
| `4` | 本地文件、缓存、清单或输出损坏，无法安全继续 |

单个 Commit、Issue 或 Release 数据集失败不是致命前置错误。只要仓库和分支
上下文已经确定，就写出清单，让分析阶段生成不完整但诚实的报告。

## 4. 输入规范化与安全边界

### 4.1 仓库输入

- `owner/repo` 必须恰好包含两个非空片段；允许字母、数字、点、下划线和连字符。
- URL 只接受 `https://github.com/owner/repo`，可带结尾 `/` 或 `.git`。
- URL 不接受用户名密码、非默认端口、查询参数、fragment 或第三段路径。
- `.`、`..` 和路径分隔符不得进入本地目录名。
- GitHub 返回仓库重定向时，以元数据 `full_name` 作为规范仓库名，同时保存原始
  输入用于审计。

### 4.2 公开仓库检查

第一步调用仓库元数据接口。只有 `private` 明确为 `false` 才继续；Token 能访问
私有仓库不构成采集授权。`default_branch` 或 `full_name` 缺失属于致命元数据
错误。

### 4.3 Token

Token 只在内存中的 `Authorization: Bearer ...` 请求头出现。日志、异常文本、
缓存键、请求 URL、JSON、清单和测试快照都不得包含请求头。对异常使用程序自己
构造的安全描述，不直接输出可能含敏感信息的完整 requests 对象。

## 5. GitHub REST 客户端

### 5.1 固定请求头与超时

所有请求使用：

```text
Accept: application/vnd.github+json
X-GitHub-Api-Version: 2026-03-10
User-Agent: RepoBrief/0.1.0
```

连接超时为 10 秒，读取超时为 30 秒。使用一个 `requests.Session` 复用连接。
API 版本和采集器版本进入缓存键与采集清单。

### 5.2 请求函数

`request_json()` 只负责一次逻辑请求：

1. 发出 GET；
2. 处理超时、网络异常、HTTP 状态和 JSON 解码；
3. 根据规则等待并重试；
4. 返回 JSON、状态码和允许保存的响应头；
5. 永不返回或记录认证头。

允许保存的响应头仅包括 `Link`、`Retry-After`、`X-RateLimit-Limit`、
`X-RateLimit-Remaining`、`X-RateLimit-Reset`、`X-RateLimit-Used`、
`X-RateLimit-Resource`、`X-GitHub-Request-Id`、`Deprecation` 和 `Sunset`。

### 5.3 重试与限流

- 连接错误、读取超时、HTTP 429 和 HTTP 5xx 最多重试 3 次。
- 没有更具体限流头时，等待 1、2、4 秒。
- 有 `Retry-After` 时优先按该值等待。
- `X-RateLimit-Remaining: 0` 时按 `X-RateLimit-Reset` 计算 UTC 等待时间。
- 单次所需等待超过 60 秒时不等待，当前数据集停止。
- HTTP 403 只有在出现限流头或 GitHub 明确的限流信息时才按限流处理；普通
  403 不重试。
- Retry-After 或重置等待完成后仍计入一次重试，不允许无限循环。

等待函数作为参数注入，测试中使用假的 `sleep`，不实际等待。

### 5.4 分页函数

`fetch_pages()` 每次请求 `per_page=100`，保存本页后只跟随响应 `Link` 头中
`rel="next"` 的 URL。它不自行猜测总页数，也不因一页不足 100 条之外的任何
启发式条件跳页。

停止原因枚举为：

- `no_next_link`：正常完成；
- `max_pages_reached`：有下一页但达到上限，状态为 `partial`；
- `request_failed`：第一页失败为 `unavailable`，后续页失败为 `partial`；
- `invalid_response`：JSON 类型不符合端点约定，按已保存页数决定
  `unavailable` 或 `partial`。

每个成功响应立即原样写入一个页面 JSON。写入采用同目录临时文件后原子替换，
避免中断时出现看似有效的半个 JSON 文件。

## 6. API 端点与数据集

| 数据集 | 端点与参数 | 后处理与完成条件 |
|---|---|---|
| `repository` | `GET /repos/{owner}/{repo}` | 验证 `private == false`，记录规范 `full_name` 和 `default_branch` |
| `latest_commit` | `GET /repos/{owner}/{repo}/commits?sha={branch}&per_page=1` | 数组第一条；空仓库允许完整零记录 |
| `commits` | 同一 commits 端点，另加 `since`、`until`、`per_page=100` | 仍按 `committer.date` 精确执行半开区间过滤 |
| `open_issues` | `GET /repos/{owner}/{repo}/issues?state=open&sort=created&direction=desc` | 拉取全部页；清洗时排除含 `pull_request` 的记录 |
| `closed_issues` | issues 端点，`state=closed&sort=updated&direction=desc&since={from-1s}` | 清洗时按 `closed_at` 精确执行半开区间过滤并排除 PR |
| `releases` | `GET /repos/{owner}/{repo}/releases?per_page=100` | 拉取全部页后按 `published_at` 过滤；排除 Draft，区分 Pre-release |

GitHub 的 `since` 文档口径是“更新时间之后”，因此它只作为减少响应量的服务器
过滤条件，不能代替 RepoBrief 对 `committer.date` 或 `closed_at` 的本地过滤。
为了实现开始边界包含，传给服务器的 `since` 比实际开始边界早 1 秒。

Release 列表不包含只有 Git tag、没有 GitHub Release 的记录。Draft 是否出现在
结果中还受 Token 对仓库的 push 权限影响。无论 API 返回什么，RepoBrief 都在
清洗阶段排除 `draft == true` 并在限制说明中陈述 GitHub Releases 的范围。

若 commits 端点返回 HTTP 409 且消息明确表示 Git 仓库为空，`latest_commit`
和 `commits` 记为 `complete`、记录数 `0`；其他 409 按不可恢复错误处理。

## 7. 快照、缓存与文件布局

### 7.1 标识

- `collector_version`：代码版本，例如 `0.1.0`。
- `manifest_schema_version`：采集清单结构版本，MVP 为 `1`。
- `request_key`：以下规范 JSON 的 SHA-256 前 12 位：规范仓库、分支选择器
  （`@default` 或显式名称）、请求起止时间、`max_pages`、collector version、
  manifest schema version 和 GitHub API version。
- `snapshot_id`：UTC 完成时间 `YYYYMMDDTHHMMSSZ`；同秒冲突时追加短随机后缀。
- `analysis_id`：每次分析开始的 UTC 时间 `YYYYMMDDTHHMMSSZ`；同秒冲突时追加
  短随机后缀。同一原始快照重复分析会得到不同目录，不覆盖旧报告。

### 7.2 原始目录

```text
data/raw/
├── latest.json
└── owner__repo/
    └── request-key/
        └── snapshot-id/
            ├── manifest.json
            ├── repository.json
            ├── latest_commit.json
            ├── commits/page-0001.json
            ├── open_issues/page-0001.json
            ├── closed_issues/page-0001.json
            └── releases/page-0001.json
```

路径只使用规范化并转义后的 owner/repo、哈希和程序生成的 snapshot ID，不使用
原始 URL 或 branch 直接拼接路径。

### 7.3 缓存规则

默认只复用一个所有必需数据集均为 `complete` 的完整快照，不跨快照拼接数据，
从而保持一致的 `collected_at`。部分和不可用快照保留用于审计，但不自动复用。

`--refresh` 总是创建新快照。缓存命中时不复制或修改原始快照，而是更新
`latest.json`：

```json
{
  "selection_schema_version": 1,
  "selected_at": "2026-08-14T12:00:00Z",
  "data_source": "cache",
  "manifest": "owner__repo/request-key/snapshot-id/manifest.json"
}
```

实时采集时 `data_source` 为 `api`。`manifest` 必须是相对于 `data/raw/` 的安全
路径。分析阶段同时读取 selection 和 manifest，因此能在不修改原始采集时间的
情况下说明本次使用了缓存。

## 8. 采集清单

采集开始时先写状态为 `in_progress` 的清单，之后每完成一个数据集就原子更新。
正常退出或可处理错误后，顶层状态改为 `complete` 或 `partial`。意外中断留下的
`in_progress` 快照不参与自动缓存。

顶层至少包含：

```json
{
  "manifest_schema_version": 1,
  "collector_version": "0.1.0",
  "github_api_version": "2026-03-10",
  "requested_repository": "owner/repo",
  "repository": "owner/repo",
  "branch_selector": "@default",
  "branch": "main",
  "requested_from": "2025-08-14T00:00:00Z",
  "requested_to_exclusive": "2026-08-15T00:00:00Z",
  "started_at": "2026-08-14T11:59:00Z",
  "collected_at": "2026-08-14T12:00:00Z",
  "status": "complete",
  "datasets": {}
}
```

每个 dataset 遵守 `docs/data-definitions.md` 的通用字段，并增加：

- `endpoint` 和不含秘密的初始查询参数；
- `files`：相对路径、页码、获取时间、HTTP 状态、SHA-256 和允许保存的响应头；
- `stop_reason`；
- `excluded_counts`，采集阶段不知道时为空对象；
- `errors`：安全的错误类别与说明，不含请求认证头。

记录数表示原始 API 记录数。PR、Draft、范围外记录和字段缺失的排除数量在分析
元数据中记录，不能反向修改原始清单。

## 9. 清洗与处理后数据

`analyze.py` 先验证 selection、manifest、相对路径、文件存在性和 SHA-256，再
读取 JSON。路径逃逸、哈希不匹配或 JSON 损坏属于退出码 4，不用剩余文件猜测。

清洗函数分别为：

- `clean_commits(raw_items, context)`；
- `clean_issues(raw_items, state, context)`；
- `clean_releases(raw_items, context)`。

它们只返回 DataFrame 和质量问题列表，不写文件、不生成图表。字段规则完全来自
`docs/data-definitions.md`。原始字段缺失使用 pandas 的缺失值，不使用零或空日期
代替。

输出布局：

```text
data/processed/owner__repo/snapshot-id/analysis-id/
├── commits.csv
├── open_issues.csv
├── closed_issues.csv
├── releases.csv
├── metrics.json
└── analysis-metadata.json

output/owner__repo/snapshot-id/analysis-id/
├── commits_by_month.png
├── open_issue_age_distribution.png
└── report.md
```

CSV 使用 UTF-8、固定列顺序、`index=False`，时间为 UTC ISO 8601。即使数据集
完整且为零记录，也写出带表头的空 CSV。数据集不可用时同样写表头，但
`analysis-metadata.json` 和报告必须标记不可用，避免把空文件解释为零值。

分析先写带 `.tmp-` 前缀的 analysis 目录，所有必需文件成功后再原子改名为最终
analysis ID。因为每次分析使用新 ID，不需要删除或覆盖旧结果。预期的数据不可用
不算分析失败；无法读取输入、无法保存或统计内部错误才阻止发布最终目录。

## 10. 完整性与质量降级

采集清单描述传输完整性，分析元数据描述字段与清洗质量。最终有效状态取两者中
较弱者：

1. 采集 `unavailable` → 有效 `unavailable`；
2. 采集 `partial` → 有效至少为 `partial`；
3. 采集 `complete`，但核心范围字段缺失或无法解析 → 有效 `partial`；
4. 非核心展示字段缺失不降级整个数据集，但相关指标单独降级并显示原因。

核心字段包括：

- Commit：`sha`、`commit.committer.date`；
- Open Issue：`number`、`state`、`created_at`；
- Closed Issue：`number`、`state`、`closed_at`；
- Release：`id`、`published_at`、`draft`、`prerelease`。

`analysis-metadata.json` 记录原始行数、范围外数量、PR/Draft 排除数量、输出行数、
字段缺失数量、有效完整性和 CSV SHA-256。报告顶部与指标旁都读取这一状态。

## 11. 指标、图表与报告

每个核心指标使用独立纯函数或小函数组，输入为清洗后的 DataFrame 和有效状态，
返回 JSON 可序列化的值、单位、状态和限制说明。统一的 `build_metrics()` 组合这些
函数并写 `metrics.json`。

图表和报告都消费同一个内存指标对象；`metrics.json` 是其可审计副本。不得在
报告模板中再次 groupby 或计算比例。

图表规则：

- Matplotlib 使用非交互 `Agg` 后端；
- 月度图包含请求范围内的所有月份和真实零值；
- Issue 年龄图使用固定 bucket；
- 必需数据 `unavailable` 时不生成虚假空图，报告显示不可用原因；
- 图标题、坐标和图例使用中性中文，必要时配置可用中文字体回退；字体缺失不得
  导致数据分析失败。

报告按固定章节生成：

1. 仓库、分支、请求范围、采集时间和缓存状态；
2. 数据完整性摘要；
3. Commit 事实；
4. Issue 事实；
5. GitHub Releases 事实；
6. 图表；
7. CSV 与指标追溯表；
8. 数据限制与解释边界。

报告值使用“不可用”“部分数据”“不适用”和数字 `0` 四种不同表达。报告只链接
本次快照的相对文件，不引用机器绝对路径。

## 12. 测试设计

### 12.1 原则

- 自动化测试默认不访问 GitHub。
- HTTP 测试使用伪 Session/Response 和固定 JSON fixture。
- 时间函数与 sleep 函数可注入，测试结果不依赖当前日期或真实等待。
- `tmp_path` 隔离缓存、CSV 和报告。
- 每个新增指标覆盖正常、完整零值、字段缺失和上游部分数据。

### 12.2 测试文件

```text
tests/
├── fixtures/
│   ├── commits/
│   ├── issues/
│   ├── releases/
│   └── manifests/
├── test_collect_input.py
├── test_collect_http.py
├── test_collect_cache.py
├── test_cleaning.py
├── test_metrics.py
├── test_reporting.py
└── test_end_to_end.py
```

### 12.3 必须覆盖的场景

- 两种仓库输入、非法子页面 URL、私有仓库和重定向后的规范仓库名；
- 默认和自定义日期、闰日、开始晚于结束、UTC 边界；
- 默认分支、显式分支、空仓库和无效分支；
- Link 分页正常结束、第一页失败、中途失败和 100 页上限；
- 网络错误、429、5xx、Retry-After、主限流等待超过 60 秒；
- 缓存命中、部分缓存不复用、`--refresh` 和清单哈希损坏；
- Merge、机器人、身份回退、单标签分类优先级和 `other`；
- Issue/PR 区分、年龄边界、评论零值与缺失；
- Draft 排除、Pre-release、没有 Release 和单条 Release 间隔不适用；
- 只有机器人提交、分析期无提交、没有 Issue、字段缺失；
- 从 fixture 原始 JSON 到 CSV、metrics、两张图和报告的离线端到端追溯。

## 13. 阶段实现顺序

1. 建立 `collect.py` 的输入、日期、清单和 HTTP 基础函数及测试；
2. 实现各数据集分页采集、缓存和采集异常测试；
3. 建立 `analyze.py` 的清洗函数和固定 fixture；
4. 实现核心指标及零值、缺失、部分数据测试；
5. 实现 CSV、metrics、图表和报告；
6. 完成离线端到端测试和 README 教学说明；
7. 使用两个差异明显的公开仓库真实验收；
8. 精确锁定实际验证的依赖版本，运行最终秘密与生成物检查。

每一步完成后运行对应 pytest；阶段结束运行全部 pytest 和 Ruff。不得以真实 API
运行成功代替固定 fixture 测试。

## 14. 需求追溯矩阵

| 需求 | 设计证据 | 主要测试证据 |
|---|---|---|
| FR-01 仓库 | 第 3、4、6 节 | `test_collect_input.py` |
| FR-02 时间 | 第 3、6、9 节 | `test_collect_input.py`、`test_cleaning.py` |
| FR-03 认证 | 第 4、5 节 | `test_collect_http.py`、秘密扫描 |
| FR-04 分支 | 第 3、4、6 节 | `test_collect_input.py`、`test_collect_http.py` |
| FR-05 Commit | 第 6、9、11 节 | `test_cleaning.py`、`test_metrics.py` |
| FR-06 Issue | 第 6、9、11 节 | `test_cleaning.py`、`test_metrics.py` |
| FR-07 Release | 第 6、9、11 节 | `test_cleaning.py`、`test_metrics.py` |
| FR-08 原始数据与缓存 | 第 7、8 节 | `test_collect_cache.py` |
| FR-09 数据产物 | 第 9、11 节 | `test_reporting.py`、`test_end_to_end.py` |
| FR-10 不完整数据 | 第 5、8、10 节 | 所有异常测试和 `test_reporting.py` |
| FR-11 分页重试 | 第 5 节 | `test_collect_http.py` |
| FR-12 可迁移性 | 第 3、7、9 节 | `test_end_to_end.py` 和双仓库真实验收 |

## 15. 官方接口依据

- [GitHub REST API 版本](https://docs.github.com/en/rest/about-the-rest-api/api-versions?apiVersion=2026-03-10)
- [仓库元数据端点](https://docs.github.com/en/rest/repos/repos?apiVersion=2026-03-10#get-a-repository)
- [Commit 端点](https://docs.github.com/en/rest/commits/commits?apiVersion=2026-03-10)
- [Issue 端点](https://docs.github.com/en/rest/issues/issues?apiVersion=2026-03-10)
- [Release 端点](https://docs.github.com/en/rest/releases/releases?apiVersion=2026-03-10)
- [REST API 分页](https://docs.github.com/en/rest/using-the-rest-api/using-pagination-in-the-rest-api?apiVersion=2026-03-10)
- [REST API 限流](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api?apiVersion=2026-03-10)
- [REST API 故障排查](https://docs.github.com/en/rest/using-the-rest-api/troubleshooting-the-rest-api?apiVersion=2026-03-10)

这些文档是外部接口事实来源。项目统计含义仍以 RepoBrief 的需求、ADR 和数据
口径为准。
