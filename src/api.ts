import { invoke } from "@tauri-apps/api/core";

export type DesktopTaskState =
  | "validating"
  | "running"
  | "completed"
  | "partial"
  | "failed"
  | "cancelled"
  | "interrupted";

export type DesktopTaskPhase =
  | "validating"
  | "running"
  | "collecting"
  | "collected"
  | "analyzing"
  | "publishing"
  | "completed"
  | "partial"
  | "failed"
  | "cancelled"
  | "interrupted";

export type DesktopReportStatus = "available" | "not_published" | "missing" | "invalid";

export interface DesktopTaskSummary {
  id: string;
  repository: string;
  state: DesktopTaskState;
  created_at: string;
  updated_at: string;
  error: string | null;
  report_status: DesktopReportStatus;
}

export interface DesktopSession {
  baseUrl: string;
  sessionToken: string;
}

export interface DesktopTaskEvent {
  phase: DesktopTaskPhase;
  occurred_at: string;
  message: string | null;
}

export interface DesktopTask {
  id: string;
  repository: string;
  state: DesktopTaskState;
  created_at: string;
  updated_at: string;
  snapshot_id: string | null;
  error: string | null;
  events: DesktopTaskEvent[];
}

export interface DesktopReport {
  task_id: string;
  snapshot_id: string;
  integrity: "verified";
  markdown: string;
}

export type ReportArtifactName =
  | "commits_by_month.png"
  | "open_issue_age_distribution.png"
  | "commits.csv"
  | "open_issues.csv"
  | "closed_issues.csv"
  | "releases.csv"
  | "metrics.json"
  | "analysis-metadata.json";

export interface DesktopApi {
  health(): Promise<void>;
  listTasks(): Promise<{ tasks: DesktopTaskSummary[] }>;
  submitTask(repository: string): Promise<DesktopTask>;
  getTask(taskId: string): Promise<DesktopTask>;
  getReport(taskId: string): Promise<DesktopReport>;
  readReportArtifact(taskId: string, artifact: ReportArtifactName): Promise<Blob>;
  saveReportArtifact(filename: string, content: Uint8Array): Promise<boolean>;
}

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

async function responsePayload(response: Response): Promise<unknown> {
  const contentType = response.headers.get("Content-Type") ?? "";
  if (!contentType.includes("application/json")) {
    return null;
  }
  return response.json().catch(() => null);
}

function responseMessage(payload: unknown, fallback: string): string {
  if (
    typeof payload === "object" &&
    payload !== null &&
    "detail" in payload &&
    typeof payload.detail === "string"
  ) {
    return payload.detail;
  }
  return fallback;
}

export function createDesktopApi(session: DesktopSession): DesktopApi {
  const baseUrl = session.baseUrl.replace(/\/+$/, "");
  const headers = {
    "Content-Type": "application/json",
    "X-RepoBrief-Session": session.sessionToken,
  };

  async function request<T>(path: string, init?: RequestInit): Promise<T> {
    let response: Response;
    try {
      response = await fetch(`${baseUrl}${path}`, {
        ...init,
        headers: {
          ...headers,
          ...init?.headers,
        },
      });
    } catch {
      throw new ApiError(0, "无法连接到本机分析服务。");
    }

    const payload = await responsePayload(response);
    if (!response.ok) {
      throw new ApiError(
        response.status,
        responseMessage(payload, "本机分析服务未返回可用结果。"),
      );
    }
    return payload as T;
  }

  async function readArtifact(path: string): Promise<Blob> {
    let response: Response;
    try {
      response = await fetch(`${baseUrl}${path}`, { headers });
    } catch {
      throw new ApiError(0, "无法连接到本机分析服务。");
    }
    if (!response.ok) {
      const payload = await responsePayload(response);
      throw new ApiError(
        response.status,
        responseMessage(payload, "无法读取已验证报告产物。"),
      );
    }
    return response.blob();
  }

  return {
    health() {
      return request<void>("/health");
    },
    listTasks() {
      return request<{ tasks: DesktopTaskSummary[] }>("/api/v1/tasks");
    },
    submitTask(repository) {
      return request<DesktopTask>("/api/v1/tasks", {
        method: "POST",
        body: JSON.stringify({ repository }),
      });
    },
    getTask(taskId) {
      return request<DesktopTask>(`/api/v1/tasks/${encodeURIComponent(taskId)}`);
    },
    getReport(taskId) {
      return request<DesktopReport>(
        `/api/v1/tasks/${encodeURIComponent(taskId)}/report`,
      );
    },
    readReportArtifact(taskId, artifact) {
      return readArtifact(
        `/api/v1/tasks/${encodeURIComponent(taskId)}/report-artifact?artifact=${encodeURIComponent(artifact)}`,
      );
    },
    saveReportArtifact(filename, content) {
      return invoke<boolean>("save_report_artifact", {
        filename,
        content: Array.from(content),
      });
    },
  };
}
