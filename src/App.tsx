import { Play, RefreshCw, ShieldCheck } from "lucide-react";
import {
  type ComponentPropsWithoutRef,
  type ReactNode,
  FormEvent,
  useCallback,
  useEffect,
  useState,
} from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import {
  ApiError,
  type DesktopApi,
  type DesktopReport,
  type DesktopTask,
  type DesktopTaskPhase,
  type DesktopTaskState,
  type ReportArtifactName,
} from "./api";

const LATEST_TASK_KEY = "repobrief.latestTaskId";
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

  const refreshTask = useCallback(
    async (taskId: string) => {
      try {
        const nextTask = await api.getTask(taskId);
        setTask(nextTask);
        sessionStorage.setItem(LATEST_TASK_KEY, nextTask.id);
        setError(null);
        setServiceStatus("connected");
      } catch (reason) {
        setError(displayError(reason));
        if (serviceUnavailable(reason)) {
          setServiceStatus("unavailable");
        }
      }
    },
    [api],
  );

  useEffect(() => {
    const savedTaskId = sessionStorage.getItem(LATEST_TASK_KEY);
    if (savedTaskId) {
      void refreshTask(savedTaskId);
    }
  }, [refreshTask]);

  useEffect(() => {
    void refreshService();
    const timer = window.setInterval(() => {
      void refreshService();
    }, SERVICE_POLL_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [refreshService]);

  useEffect(() => {
    if (!task || !ACTIVE_STATES.has(task.state)) {
      return undefined;
    }
    const timer = window.setInterval(() => {
      void refreshTask(task.id);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [refreshTask, task]);

  useEffect(() => {
    if (!task?.snapshot_id) {
      setReport(null);
      setReportError(null);
      return undefined;
    }

    let cancelled = false;
    setReport(null);
    setReportError(null);
    void api
      .getReport(task.id)
      .then((nextReport) => {
        if (!cancelled) {
          setReport(nextReport);
        }
      })
      .catch((reason: unknown) => {
        if (!cancelled) {
          setReportError(displayError(reason));
        }
      });
    return () => {
      cancelled = true;
    };
  }, [api, task?.id, task?.snapshot_id]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting || (task && ACTIVE_STATES.has(task.state))) {
      return;
    }

    setSubmitting(true);
    setError(null);
    setReport(null);
    setReportError(null);
    try {
      const nextTask = await api.submitTask(repository);
      setTask(nextTask);
      sessionStorage.setItem(LATEST_TASK_KEY, nextTask.id);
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
              onClick={() => void refreshTask(task.id)}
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
