import { Play, RefreshCw, ShieldCheck } from "lucide-react";
import {
  type ComponentPropsWithoutRef,
  type ReactNode,
  FormEvent,
  useCallback,
  useEffect,
  useState,
  useRef,
} from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import {
  ApiError,
  type DesktopApi,
  type DesktopReport,
  type DesktopReportStatus,
  type DesktopTaskSummary,
  type DesktopTask,
  type DesktopTaskPhase,
  type DesktopTaskState,
  type ReportArtifactName,
} from "./api";

const ACTIVE_STATES = new Set<DesktopTaskState>(["validating", "running"]);
const SERVICE_POLL_INTERVAL_MS = 5_000;

const stateLabels: Record<DesktopTaskState, string> = {
  validating: "正在校验",
  running: "正在分析",
  completed: "分析完成",
  partial: "部分完成",
  failed: "分析失败",
  cancelled: "已取消",
  interrupted: "已中断",
};

const reportStatusLabels: Record<DesktopReportStatus, string> = {
  available: "报告可用",
  not_published: "尚未发布报告",
  missing: "报告缺失",
  invalid: "报告校验失败",
};

type HistoryState =
  | { status: "loading" | "empty" }
  | { status: "error"; message: string }
  | { status: "ready"; tasks: DesktopTaskSummary[] };

interface TaskSelection {
  id: string;
  repository: string;
  state: DesktopTaskState;
  generation: number;
  reportStatus: DesktopReportStatus | null;
}

const phaseLabels: Record<DesktopTaskPhase, string> = {
  validating: "校验输入与运行条件",
  running: "已启动分析",
  collecting: "正在采集公开数据",
  collected: "已完成数据采集",
  analyzing: "正在整理事实",
  publishing: "正在发布快照",
  completed: "分析完成",
  partial: "部分完成",
  failed: "分析失败",
  cancelled: "已取消",
  interrupted: "已中断",
};

function displayTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return new Intl.DateTimeFormat("zh-CN", {
    dateStyle: "medium",
    timeStyle: "medium",
  }).format(date);
}

function displayError(error: unknown): string {
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return "本机分析服务未返回可用结果。";
}

function serviceUnavailable(error: unknown): boolean {
  return error instanceof ApiError && error.status === 0;
}

const REPORT_ARTIFACT_NAMES = new Set<ReportArtifactName>([
  "commits_by_month.png",
  "open_issue_age_distribution.png",
  "commits.csv",
  "open_issues.csv",
  "closed_issues.csv",
  "releases.csv",
  "metrics.json",
  "analysis-metadata.json",
]);

function reportArtifactName(
  value: string | undefined,
): ReportArtifactName | null {
  if (
    !value ||
    value.startsWith("/") ||
    value.startsWith("#") ||
    value.includes("\\") ||
    value.includes("://") ||
    value.includes("?") ||
    value.includes("#")
  ) {
    return null;
  }
  const name = value.split("/").at(-1);
  return name && REPORT_ARTIFACT_NAMES.has(name as ReportArtifactName)
    ? (name as ReportArtifactName)
    : null;
}

function isNativeSaveArtifact(name: ReportArtifactName): boolean {
  return name === "metrics.json" || name === "analysis-metadata.json";
}

async function blobToDataUrl(artifact: Blob): Promise<string> {
  const bytes = new Uint8Array(await artifact.arrayBuffer());
  let binary = "";
  const chunkSize = 0x8000;
  for (let offset = 0; offset < bytes.length; offset += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + chunkSize));
  }
  return `data:${artifact.type || "application/octet-stream"};base64,${btoa(binary)}`;
}

interface ReportArtifactProps {
  api: DesktopApi;
  taskId: string;
}

function ReportImage({
  api,
  taskId,
  src,
  alt,
  ...props
}: ReportArtifactProps & ComponentPropsWithoutRef<"img">) {
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const artifact = reportArtifactName(src);

  useEffect(() => {
    if (!artifact) {
      return undefined;
    }
    let cancelled = false;
    setUrl(null);
    setError(null);
    void api
      .readReportArtifact(taskId, artifact)
      .then(async (artifact) => {
        const dataUrl = await blobToDataUrl(artifact);
        if (!cancelled) {
          setUrl(dataUrl);
        }
      })
      .catch((reason: unknown) => {
        if (!cancelled) {
          setError(displayError(reason));
        }
      });
    return () => {
      cancelled = true;
    };
  }, [api, artifact, taskId]);

  if (!artifact) {
    return <span className="report-asset-error">不支持的报告图表。</span>;
  }
  if (error) {
    return <span className="report-asset-error">无法读取图表：{error}</span>;
  }
  if (!url) {
    return <span className="loading-message">正在读取图表。</span>;
  }
  return <img src={url} alt={alt} {...props} />;
}

function ReportLink({
  api,
  taskId,
  href,
  children,
  ...props
}: ReportArtifactProps & ComponentPropsWithoutRef<"a"> & { children?: ReactNode }) {
  const [error, setError] = useState<string | null>(null);

  const artifact = reportArtifactName(href);
  if (!artifact) {
    return <span>{children}</span>;
  }
  const artifactName = artifact;

  async function downloadArtifact() {
    setError(null);
    try {
      const content = await api.readReportArtifact(taskId, artifactName);
      if (isNativeSaveArtifact(artifactName)) {
        await api.saveReportArtifact(
          artifactName,
          new Uint8Array(await content.arrayBuffer()),
        );
        return;
      }
      if (typeof URL.createObjectURL !== "function") {
        throw new ApiError(0, "当前窗口无法下载报告产物。");
      }
      const url = URL.createObjectURL(content);
      const download = document.createElement("a");
      download.href = url;
      download.download = artifactName;
      download.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 0);
    } catch (reason) {
      setError(displayError(reason));
    }
  }

  return (
    <>
      <a
        href={href}
        {...props}
        onClick={(event) => {
          event.preventDefault();
          void downloadArtifact();
        }}
      >
        {children}
      </a>
      {error ? <span className="report-asset-error">无法读取产物：{error}</span> : null}
    </>
  );
}

interface AppProps {
  api: DesktopApi;
}

export function App({ api }: AppProps) {
  const [repository, setRepository] = useState("");
  const [history, setHistory] = useState<HistoryState>({ status: "loading" });
  const historyRequest = useRef(0);
  const selectionRef = useRef<TaskSelection | null>(null);
  const selectionGeneration = useRef(0);
  const detailRequest = useRef(0);
  const taskRef = useRef<DesktopTask | null>(null);
  const terminalHistoryRefresh = useRef<string | null>(null);
  const [selection, setSelection] = useState<TaskSelection | null>(null);
  const [task, setTask] = useState<DesktopTask | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [report, setReport] = useState<DesktopReport | null>(null);
  const [reportError, setReportError] = useState<string | null>(null);
  const [serviceStatus, setServiceStatus] = useState<
    "checking" | "connected" | "unavailable"
  >("checking");

  const refreshService = useCallback(async () => {
    try {
      await api.health();
      setServiceStatus("connected");
    } catch {
      setServiceStatus("unavailable");
    }
  }, [api]);

  const isCurrentSelection = useCallback((id: string, generation: number) => {
    return selectionRef.current?.id === id
      && selectionRef.current.generation === generation;
  }, []);

  const refreshHistory = useCallback(async () => {
    const request = ++historyRequest.current;
    setHistory({ status: "loading" });
    try {
      const result = await api.listTasks();
      if (request === historyRequest.current) {
        setHistory(result.tasks.length
          ? { status: "ready", tasks: result.tasks }
          : { status: "empty" });
      }
    } catch (reason) {
      if (request === historyRequest.current) {
        setHistory({ status: "error", message: displayError(reason) });
      }
    }
  }, [api]);

  const refreshTask = useCallback(
    async (taskId: string, generation: number) => {
      const request = ++detailRequest.current;
      try {
        const nextTask = await api.getTask(taskId);
        if (!isCurrentSelection(taskId, generation) || request !== detailRequest.current) return;
        const previousState = taskRef.current?.id === taskId
          ? taskRef.current.state
          : selectionRef.current?.state;
        const terminalRefreshKey = `${taskId}:${generation}`;
        const firstTerminalTransition = previousState !== undefined
          && ACTIVE_STATES.has(previousState)
          && !ACTIVE_STATES.has(nextTask.state)
          && terminalHistoryRefresh.current !== terminalRefreshKey;
        taskRef.current = nextTask;
        setTask(nextTask);
        setError(null);
        setServiceStatus("connected");
        if (firstTerminalTransition) {
          terminalHistoryRefresh.current = terminalRefreshKey;
          void refreshHistory();
        }
      } catch (reason) {
        if (!isCurrentSelection(taskId, generation) || request !== detailRequest.current) return;
        setError(displayError(reason));
        if (serviceUnavailable(reason)) {
          setServiceStatus("unavailable");
        }
      }
    },
    [api, isCurrentSelection, refreshHistory],
  );

  function selectTask(next: DesktopTaskSummary | DesktopTask, knownTask?: DesktopTask) {
    const nextSelection: TaskSelection = {
      id: next.id,
      repository: next.repository,
      state: next.state,
      generation: ++selectionGeneration.current,
      reportStatus: "report_status" in next ? next.report_status : null,
    };
    // Invalidate pending requests before React commits the new selection.
    selectionRef.current = nextSelection;
    setSelection(nextSelection);
    taskRef.current = knownTask ?? null;
    setTask(knownTask ?? null);
    setReport(null);
    setReportError(null);
    setError(null);
    if (!knownTask) void refreshTask(next.id, nextSelection.generation);
  }

  useEffect(() => {
    void refreshHistory();
    return () => { ++historyRequest.current; };
  }, [refreshHistory]);

  useEffect(() => () => {
    selectionRef.current = null;
  }, []);

  useEffect(() => {
    void refreshService();
    const timer = window.setInterval(() => {
      void refreshService();
    }, SERVICE_POLL_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [refreshService]);

  useEffect(() => {
    if (!task || !selection || !ACTIVE_STATES.has(task.state)) {
      return undefined;
    }
    let pending = false;
    const timer = window.setInterval(() => {
      if (pending) return;
      pending = true;
      void refreshTask(task.id, selection.generation).finally(() => { pending = false; });
    }, 1000);
    return () => window.clearInterval(timer);
  }, [refreshTask, task?.id, task?.state, selection]);

  useEffect(() => {
    if (!task?.snapshot_id || !selection) {
      return undefined;
    }
    if (selection.reportStatus === "missing" || selection.reportStatus === "invalid") {
      setReportError(reportStatusLabels[selection.reportStatus]);
      return undefined;
    }

    let cancelled = false;
    const { id, generation } = selection;
    setReport(null);
    setReportError(null);
    void api
      .getReport(task.id)
      .then((nextReport) => {
        if (!cancelled && isCurrentSelection(id, generation)) {
          setReport(nextReport);
        }
      })
      .catch((reason: unknown) => {
        if (!cancelled && isCurrentSelection(id, generation)) {
          setReport(null);
          setReportError(displayError(reason));
        }
      });
    return () => {
      cancelled = true;
    };
  }, [api, task?.id, task?.snapshot_id, selection, isCurrentSelection]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting || (task && ACTIVE_STATES.has(task.state))) {
      return;
    }

    selectionRef.current = null;
    taskRef.current = null;
    setSelection(null);
    setTask(null);
    setSubmitting(true);
    setError(null);
    setReport(null);
    setReportError(null);
    try {
      const nextTask = await api.submitTask(repository);
      selectTask(nextTask, nextTask);
      void refreshHistory();
    } catch (reason) {
      setError(displayError(reason));
      if (serviceUnavailable(reason)) {
        setServiceStatus("unavailable");
      }
    } finally {
      setSubmitting(false);
    }
  }

  const running = task !== null && ACTIVE_STATES.has(task.state);
  const serviceLabel = {
    checking: "正在检查本机服务",
    connected: "本机服务已连接",
    unavailable: "本机服务不可用",
  }[serviceStatus];

  return (
    <main className="app-shell">
      <header className="app-header">
        <div>
          <p className="eyebrow">内部分析工作区</p>
          <h1>RepoBrief</h1>
        </div>
        <div
          className={`service-status service-${serviceStatus}`}
          aria-label="本机服务状态"
        >
          <span className="status-dot" />
          {serviceLabel}
        </div>
      </header>

      <section className="input-section" aria-labelledby="analysis-title">
        <div className="section-heading">
          <div>
            <p className="eyebrow">新建分析</p>
            <h2 id="analysis-title">公开仓库</h2>
          </div>
          {task ? (
            <button
              className="icon-button"
              type="button"
              aria-label="刷新任务状态"
              title="刷新任务状态"
              onClick={() => selection && void refreshTask(task.id, selection.generation)}
            >
              <RefreshCw size={18} aria-hidden="true" />
            </button>
          ) : null}
        </div>
        <form className="repository-form" onSubmit={submit}>
          <label htmlFor="repository">公开 GitHub 仓库</label>
          <div className="form-row">
            <input
              id="repository"
              name="repository"
              value={repository}
              onChange={(event) => setRepository(event.target.value)}
              placeholder="owner/repository"
              autoComplete="off"
              disabled={running || submitting}
              required
            />
            <button className="primary-button" type="submit" disabled={running || submitting}>
              <Play size={17} aria-hidden="true" />
              {submitting ? "正在提交" : running ? "分析进行中" : "开始分析"}
            </button>
          </div>
        </form>
        {error ? (
          <p className="error-message" role="alert">
            {error}
          </p>
        ) : null}
      </section>

      <section className="history-section" aria-labelledby="history-title">
        <h2 id="history-title">近期任务历史</h2>
        <p className="history-description">最近 50 条任务，可打开详情与可用报告。</p>
        {history.status === "loading" ? <p aria-live="polite">正在读取任务历史。</p> : null}
        {history.status === "empty" ? <p>暂无任务历史。</p> : null}
        {history.status === "error" ? <p className="error-message" role="alert">{history.message}</p> : null}
        {history.status === "ready" ? (
          <ul className="history-list">
            {history.tasks.map((item) => (
              <li key={item.id}>
                <button
                  type="button"
                  className="history-item"
                  aria-pressed={selection?.id === item.id}
                  onClick={() => selectTask(item)}
                >
                  <span className="history-item-heading">
                    <strong>{item.repository}</strong>
                    <span className={`state-badge state-${item.state}`}>{stateLabels[item.state]}</span>
                  </span>
                  <span>创建：<time dateTime={item.created_at}>{displayTime(item.created_at)}</time></span>
                  <span>更新：<time dateTime={item.updated_at}>{displayTime(item.updated_at)}</time></span>
                  <span>{reportStatusLabels[item.report_status]}</span>
                  {item.error ? <span className="report-asset-error">{item.error}</span> : null}
                </button>
              </li>
            ))}
          </ul>
        ) : null}
      </section>

      {selection && !task ? (
        <section className="task-section" aria-labelledby="selected-task-title">
          <h2 id="selected-task-title">{selection.repository}</h2>
          {!error ? <p aria-live="polite">正在读取任务详情。</p> : null}
        </section>
      ) : null}

      {task ? (
        <section className="task-section" aria-labelledby="task-title">
          <div className="section-heading">
            <div>
              <p className="eyebrow">当前任务</p>
              <h2 id="task-title">{task.repository}</h2>
            </div>
            <span className={`state-badge state-${task.state}`}>{stateLabels[task.state]}</span>
          </div>

          <dl className="task-facts">
            <div>
              <dt>任务状态</dt>
              <dd>{stateLabels[task.state]}</dd>
            </div>
            <div>
              <dt>最后更新</dt>
              <dd>{displayTime(task.updated_at)}</dd>
            </div>
            <div>
              <dt>快照</dt>
              <dd>{task.snapshot_id ?? "尚未发布"}</dd>
            </div>
          </dl>

          {task.error ? (
            <p className="error-message" role="alert">
              {task.error}
            </p>
          ) : null}

          <ol className="event-list" aria-label="任务阶段">
            {task.events.map((event, index) => (
              <li key={`${event.occurred_at}-${event.phase}-${index}`}>
                <span className="event-marker" aria-hidden="true" />
                <div>
                  <strong>{phaseLabels[event.phase]}</strong>
                  <time dateTime={event.occurred_at}>{displayTime(event.occurred_at)}</time>
                  {event.message ? <p>{event.message}</p> : null}
                </div>
              </li>
            ))}
          </ol>
        </section>
      ) : null}

      {task?.snapshot_id ? (
        <section className="report-section" aria-labelledby="report-title">
          <div className="section-heading">
            <div>
              <p className="eyebrow">已验证快照</p>
              <h2 id="report-title">事实报告</h2>
            </div>
            {report ? (
              <span className="integrity-status">
                <ShieldCheck size={17} aria-hidden="true" />
                已校验
              </span>
            ) : null}
          </div>
          {reportError ? (
            <p className="error-message" role="alert">
              {reportError}
            </p>
          ) : report ? (
            <article className="report-content">
              <ReactMarkdown
                remarkPlugins={[remarkGfm]}
                components={{
                  img: (props) => (
                    <ReportImage api={api} taskId={task.id} {...props} />
                  ),
                  a: (props) => (
                    <ReportLink
                      api={api}
                      taskId={task.id}
                      {...props}
                    />
                  ),
                }}
              >
                {report.markdown}
              </ReactMarkdown>
            </article>
          ) : (
            <p className="loading-message" aria-live="polite">
              正在读取已验证报告。
            </p>
          )}
        </section>
      ) : null}
    </main>
  );
}
