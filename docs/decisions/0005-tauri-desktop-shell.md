# ADR-0005：桌面外壳采用 Tauri 2

- 日期：2026-09-04
- 状态：已由用户确认
- 决策：Tauri 2 + React 前端 + 受管理的 Python/FastAPI sidecar
- 前置决策：ADR-0003、ADR-0004
- 后续决策：ADR-0006 已确认 Apple Silicon macOS 的本地受邀预览边界
- 尚未确认：可信正式发布、在线部署、账户体系与其他平台顺序

## 决策

1. RepoBrief 的桌面安装包采用 **Tauri 2**，不再并行维护 Electron 或 pywebview 外壳。
2. React + TypeScript + Vite 的界面代码保持 Web 可复用；桌面专属能力放入独立适配层，
   不渗入业务组件和 Python 核心。
3. Tauri 负责窗口、菜单、文件选择、应用生命周期和启动/停止 Python
   sidecar，不复制仓库分析业务规则。
4. Python/FastAPI 作为随应用分发的受管理 sidecar，继续调用现有应用服务。默认通过
   仅监听 loopback 的临时端口提供类型化 HTTP 接口；若未来引入 Tauri IPC，必须通过
   适配层并另行记录契约和安全决策。
5. 正式安装包不得要求用户预装 Python、Rust、Node.js 或通过终端启动服务。

## 质量与安全要求

- sidecar 使用随机可用端口和每次启动生成的会话凭据，只监听 loopback；限制来源、
  请求范围和产物访问路径，凭据不得写入日志或前端持久存储。
- Tauri 启动失败、后端未就绪、异常退出和版本不匹配必须显示可理解的错误并可恢复；
  退出应用后不得遗留 Python 进程。
- Python、pandas、Matplotlib、字体及其本地依赖必须按目标系统和 CPU 架构打包验证，
  不能把“使用系统 WebView”等同于整个安装包天然轻量。
- Tauri capabilities 采用最小权限；文件选择、打开报告和导出只能通过显式允许的命令。
- 受邀预览版验证未签名安装、卸载和 Apple Silicon macOS 冒烟；签名、公证、更新、
  回滚以及其他平台 WebView 差异属于可信正式发布前的独立门槛。支持矩阵只记录
  实际通过验收的平台。

## 影响

该决策减少了桌面运行时数量，并保留 Web 前端复用能力，代价是引入 Rust/Tauri
工具链、系统 WebView 差异和 Python sidecar 的分平台打包工作。Electron 保留为历史
比较对象，而不是同时开发的备用实现；只有实际打包验证发现阻断性问题时才重新评审。

## 下一步

先建立最小 Tauri 2 壳与后端健康检查，贯通“启动应用 → 创建任务 → 查看进度 →
阅读报告 → 导出产物 → 正常退出”，再做未签名预览打包与 Apple Silicon 安装验收。
可信正式发布另行完成签名、公证和更新验证。
本决策不表示桌面安装包或 FastAPI 服务已经实现。当前状态以
`docs/next-iteration.md` 为准。
