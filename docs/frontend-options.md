# 前端技术选型与交付形态

日期：2026-09-04。用户已确认 **React + TypeScript + Vite → FastAPI → 现有应用服务**，
正式决策见 [ADR-0004](decisions/0004-shared-web-desktop-stack.md)。技术路线支持 Web 和
桌面两种交付方向；桌面外壳已确定为 **Tauri 2**，见
[ADR-0005](decisions/0005-tauri-desktop-shell.md)；首批为 Apple Silicon macOS 本地受邀
预览，见 [ADR-0006](decisions/0006-desktop-preview-product-baseline.md)。在线部署仍未确认。
以下保留选型依据与备选比较；本次确认不代表已经安装前端依赖或实现 UI。当前代码
已包含部分桌面后端基础，但 FastAPI 路由、React、Tauri 和安装包仍未实现，详见
[当前状态与下一迭代](next-iteration.md)。

## 已确认的技术主线

界面层采用 **React + TypeScript + Vite**，通过独立的数据访问层调用后端。
Python 核心保留，HTTP 服务层采用 **FastAPI**。桌面软件使用 **Tauri 2** 提供外壳
和生命周期管理，并负责受限 Python sidecar 的启停；正式产品不要求用户启动终端。

React 官方将 Vite 列为从零搭建 SPA 的选项，同时提醒路由、数据获取等必须自行
组织。本项目已有 Python 后端，当前不需要 SSR；这是选 SPA 的理由，不是认为
SSR 框架不成熟。[React 官方说明](https://react.dev/learn/build-a-react-app-from-scratch)

FastAPI 基于 OpenAPI/JSON Schema，可支持前后端契约和客户端生成；它只是接口层，
不取代应用服务或后台任务管理。[FastAPI 特性](https://fastapi.tiangolo.com/features/)

## 比较：不要把界面框架与桌面外壳当成同类技术

| 候选 | 对 RepoBrief 的适用性 | 主要代价 | 建议 |
|---|---|---|---|
| React + TypeScript | 适合任务、报告、表格、详情等组件化交互；可在浏览器或桌面 WebView 中复用 | 需明确路由、数据访问和状态管理约定 | 已选定 |
| Vue 3 + TypeScript | 同样能完成这些需求；单文件组件集中模板、逻辑和样式 | 与 React 一样需要工程规范；取决于团队熟悉度 | 已评估，本次未选 |
| Tauri 2 + Web UI | 桌面安装、文件操作、本地 Python sidecar | 引入 Rust 工具链；Python 及依赖仍需分平台打包，WebView 有平台差异 | 已选定 |
| Electron + Web UI | 同为跨平台桌面路线，内嵌 Chromium 与 Node | 与 Python 组合意味着管理更多运行时；安装体积需实际测量 | 已评估，本次未选 |
| PySide6 / Qt | 可以留在 Python 技术体系内做桌面界面 | Web 复用低；若未来做网站通常需要另一套界面 | 确定长期纯桌面时再优先考虑 |

比较为项目适配判断，不是通用框架排名。未测量包体积、内存、性能，不给虚构数字。
参考：[Vue TypeScript](https://vuejs.org/guide/typescript/overview)、
[Tauri 进程模型](https://v2.tauri.app/concept/process-model/)、
[Electron 简介](https://www.electronjs.org/docs/latest/)、
[Qt for Python](https://doc.qt.io/qtforpython-6/index.html)。

Tauri 可以携带 Python 可执行 sidecar，但它不会自动解决 pandas、Matplotlib、字体、
操作系统架构、签名和更新问题。必须做实际打包验证，不能只凭“外壳轻”保证整个软件
轻量。[Tauri sidecar](https://v2.tauri.app/develop/sidecar/)

## 建议运行边界

```text
React 界面
  → 类型化数据访问层（HTTP 或 IPC，可替换）
  → Python 入口适配器
  → 应用服务 / 任务管理
  → GitHub、快照、分析、报告适配器
```

- 本机浏览器：后端同时服务静态前端，优先同源；正式交付提供启动器，不要求终端。
- 桌面：由 Tauri 2 管理受限 Python sidecar；默认复用 FastAPI HTTP 契约，
  如需改用 IPC，应独立记录决策与适配成本，不能默默维护两套业务接口。
- 在线：还需要账户、鉴权、数据隔离、持久任务、配额和运维；不是把本机端口暴露到公网。

不要让 UI 直接运行拼接 shell 命令、解析终端日志或读取任意本地路径。Token 仅由
后端/系统凭据存储管理，不能写入浏览器存储或随任务事件回传。

长任务返回任务 ID，界面订阅状态/阶段进度。采集和 pandas/Matplotlib 工作在 worker
中运行，不阻塞 GUI 或服务事件循环。不能把 FastAPI `BackgroundTasks` 当作可靠任务
队列；官方也区分轻量后处理与较重的后台计算。
[FastAPI 后台任务限制](https://fastapi.tiangolo.com/tutorial/background-tasks/)

## 前端工程约束与首批功能

按业务功能组织：任务创建、任务详情、报告、快照历史、设置；公共 UI 和数据访问单独
维护。先确定一套组件规范，避免同时混用多个组件库。由后端 schema 生成或校验
TypeScript 契约；前端不重新计算指标，未知值不得转成 0。

首批验收应覆盖：输入仓库/范围、任务进度与取消、完整/部分/失败呈现、报告阅读、
CSV 下载与快照切换。跨页面状态恢复、键盘可用性、错误提示也属于功能验收。
测试至少包括组件测试、接口契约测试、完整/部分/失败的端到端场景。

后续顺序：搭建最小 Tauri 壳 → 定 API/任务契约 → 实现最小纵向闭环 → 打包与安全验证。
不为“成熟”一次引入 SSR、微服务或多套状态管理，也不以 MVP 为由省略质量门槛。
