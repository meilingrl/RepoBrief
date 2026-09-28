# RepoBrief MVP 验收记录

> 适用范围：本文只证明 `v0.1` CLI MVP 在 2026-08-14/2026-09-03 的历史验收，
> 不证明当前桌面后端、图形应用或对外预览已经验收。当前状态见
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
