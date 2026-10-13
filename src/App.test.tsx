import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "./App";
import { ApiError, type DesktopApi, type DesktopTask, type DesktopTaskSummary, type DesktopReport } from "./api";

const completedTask: DesktopTask = {
  id: "a1ec32ea-6332-4171-a73d-a6850d637471",
  repository: "owner/repo",
  state: "completed",
  created_at: "2026-09-20T08:00:00Z",
  updated_at: "2026-09-20T08:02:00Z",
  snapshot_id: "b1ec32ea-6332-4171-a73d-a6850d637471",
  error: null,
  events: [
    {
      phase: "collecting",
      occurred_at: "2026-09-20T08:00:20Z",
      message: null,
    },
    {
      phase: "completed",
      occurred_at: "2026-09-20T08:02:00Z",
      message: null,
    },
  ],
};

function completedApi() {
  return {
    listTasks: vi.fn().mockResolvedValue({ tasks: [] }),
    submitTask: vi.fn().mockResolvedValue(completedTask),
    getTask: vi.fn().mockResolvedValue(completedTask),
    getReport: vi.fn().mockResolvedValue({
      task_id: completedTask.id,
      snapshot_id: completedTask.snapshot_id,
      integrity: "verified",
      markdown: "# 事实报告\n\n数据完整性：complete",
    }),
    health: vi.fn().mockResolvedValue(undefined),
    readReportArtifact: vi.fn().mockResolvedValue(new Blob(["artifact"])),
    saveReportArtifact: vi.fn().mockResolvedValue(true),
  } satisfies DesktopApi;
}

afterEach(() => {
  sessionStorage.clear();
  vi.useRealTimers();
});

describe("App", () => {
  it("renders the published fact report after submitting one public repository", async () => {
    const user = userEvent.setup();
    const api = completedApi();

    render(<App api={api} />);

    await user.type(
      screen.getByLabelText("公开 GitHub 仓库"),
      "owner/repo",
    );
    await user.click(screen.getByRole("button", { name: "开始分析" }));

    expect(await screen.findByText("数据完整性：complete")).toBeTruthy();
    expect(api.submitTask).toHaveBeenCalledWith("owner/repo");
    expect(api.listTasks).toHaveBeenCalledTimes(2);
    expect(screen.getByRole("heading", { name: "owner/repo" })).toBeTruthy();
    expect(api.getReport).toHaveBeenCalledWith(completedTask.id);
  });

  it("discovers history without session storage and opens a verified report", async () => {
    sessionStorage.clear();
    const api = historyApi();
    render(<App api={api} />);

    await userEvent.click(await screen.findByRole("button", { name: /^owner\/repo/ }));

    expect(await screen.findByText("旧报告正文")).toBeTruthy();
    expect(api.listTasks).toHaveBeenCalled();
    expect(api.getTask).toHaveBeenCalledWith(completedTask.id);
    expect(api.getReport).toHaveBeenCalledWith(completedTask.id);
    expect(screen.getByRole("button", { name: /^owner\/second/ })).toBeTruthy();
  });

  it("shows the sidecar's input failure without inventing a task state", async () => {
    const user = userEvent.setup();
    const api = {
      listTasks: vi.fn().mockResolvedValue({ tasks: [] }),
      submitTask: vi.fn().mockRejectedValue(new ApiError(422, "仓库格式无效")),
      getTask: vi.fn(),
      getReport: vi.fn(),
      health: vi.fn(),
      readReportArtifact: vi.fn(),
      saveReportArtifact: vi.fn(),
    };

    render(<App api={api} />);

    await user.type(screen.getByLabelText("公开 GitHub 仓库"), "private/path");
    await user.click(screen.getByRole("button", { name: "开始分析" }));

    expect((await screen.findByRole("alert")).textContent).toContain("仓库格式无效");
    expect(screen.queryByText("分析完成")).toBeNull();
  });

  it("shows the local service as unavailable when its health probe fails", async () => {
    const api = completedApi();
    api.health = vi.fn().mockRejectedValue(new ApiError(0, "无法连接到本机分析服务。"));

    render(<App api={api} />);

    expect(await screen.findByText("本机服务不可用")).toBeTruthy();
    expect(api.health).toHaveBeenCalled();
  });

  it("loads report-relative images and trace links through the scoped artifact client", async () => {
    const api = completedApi();
    api.getReport = vi.fn().mockResolvedValue({
      task_id: completedTask.id,
      snapshot_id: completedTask.snapshot_id,
      integrity: "verified",
      markdown:
        "![每月 Commit](commits_by_month.png)\n\n" +
        "[metrics](../../../processed/snapshot/run-1/metrics.json)",
    });

    render(<App api={api} />);
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("公开 GitHub 仓库"), "owner/repo");
    await user.click(screen.getByRole("button", { name: "开始分析" }));

    await waitFor(() => {
      expect(api.readReportArtifact).toHaveBeenCalledWith(
        completedTask.id,
        "commits_by_month.png",
      );
    });
    await user.click(screen.getByRole("link", { name: "metrics" }));
    await waitFor(() => {
      expect(api.readReportArtifact).toHaveBeenCalledWith(
        completedTask.id,
        "metrics.json",
      );
    });
  });

  it("renders GFM report tables without creating links for untrusted destinations", async () => {
    const api = completedApi();
    api.getReport = vi.fn().mockResolvedValue({
      task_id: completedTask.id,
      snapshot_id: completedTask.snapshot_id,
      integrity: "verified",
      markdown:
        "| 项目 | 值 |\n|---|---|\n| 仓库 | owner/repo |\n\n" +
        "[外部地址](https://untrusted.example)\n\n" +
        "[未声明产物](future-secret.json)\n\n" +
        "![外部图](https://untrusted.example/image.png)",
    });

    render(<App api={api} />);
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("公开 GitHub 仓库"), "owner/repo");
    await user.click(screen.getByRole("button", { name: "开始分析" }));

    expect(await screen.findByRole("table")).toBeTruthy();
    expect(screen.getByText("外部地址")).toBeTruthy();
    expect(screen.getByText("未声明产物")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "外部地址" })).toBeNull();
    expect(screen.queryByRole("link", { name: "未声明产物" })).toBeNull();
    expect(screen.queryByRole("img", { name: "外部图" })).toBeNull();
  });

  it("renders report charts with a CSP-safe image source", async () => {
    const api = completedApi();
    api.getReport = vi.fn().mockResolvedValue({
      task_id: completedTask.id,
      snapshot_id: completedTask.snapshot_id,
      integrity: "verified",
      markdown: "![每月 Commit](commits_by_month.png)",
    });
    api.readReportArtifact = vi.fn().mockResolvedValue(
      new Blob(["png-bytes"], { type: "image/png" }),
    );

    render(<App api={api} />);
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("公开 GitHub 仓库"), "owner/repo");
    await user.click(screen.getByRole("button", { name: "开始分析" }));

    const image = await waitFor(() =>
      screen.getByRole("img", { name: "每月 Commit" }),
    );
    expect(image.getAttribute("src")).toMatch(/^data:image\/png;base64,/);
    expect(image.getAttribute("src")).not.toMatch(/^blob:/);
  });

  it("saves metrics and analysis metadata through the native save bridge", async () => {
    const user = userEvent.setup();
    const api = completedApi();
    api.getReport = vi.fn().mockResolvedValue({
      task_id: completedTask.id,
      snapshot_id: completedTask.snapshot_id,
      integrity: "verified",
      markdown:
        "[metrics.json](../../../processed/snapshot/run-1/metrics.json)\n\n" +
        "[analysis-metadata.json](../../../processed/snapshot/run-1/analysis-metadata.json)",
    });
    api.readReportArtifact = vi.fn().mockImplementation(
      async (_taskId: string, reference: string) => {
        if (reference.endsWith("metrics.json")) {
          return new Blob(['{"commits": 3}'], { type: "application/json" });
        }
        return new Blob(['{"status": "complete"}'], {
          type: "application/json",
        });
      },
    );
    const anchorClick = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => undefined);

    render(<App api={api} />);
    await user.type(screen.getByLabelText("公开 GitHub 仓库"), "owner/repo");
    await user.click(screen.getByRole("button", { name: "开始分析" }));

    await user.click(await screen.findByRole("link", { name: "metrics.json" }));
    await waitFor(() =>
      expect(api.saveReportArtifact).toHaveBeenCalledWith(
        "metrics.json",
        expect.any(Uint8Array),
      ),
    );
    const metricsBytes = api.saveReportArtifact.mock.calls[0]?.[1];
    expect(metricsBytes).toBeInstanceOf(Uint8Array);
    expect(new TextDecoder().decode(metricsBytes)).toBe('{"commits": 3}');
    expect(api.readReportArtifact).toHaveBeenCalledWith(
      completedTask.id,
      "metrics.json",
    );
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(anchorClick).not.toHaveBeenCalled();

    await user.click(screen.getByRole("link", { name: "analysis-metadata.json" }));
    await waitFor(() =>
      expect(api.saveReportArtifact).toHaveBeenCalledWith(
        "analysis-metadata.json",
        expect.any(Uint8Array),
      ),
    );
    expect(api.readReportArtifact).toHaveBeenCalledWith(
      completedTask.id,
      "analysis-metadata.json",
    );
    expect(api.saveReportArtifact).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(anchorClick).not.toHaveBeenCalled();

    anchorClick.mockRestore();
  });
});

const secondTask: DesktopTask = {
  ...completedTask,
  id: "second-task",
  repository: "owner/second",
  snapshot_id: "second-snapshot",
};

function summary(task: DesktopTask, reportStatus: DesktopTaskSummary["report_status"] = "available"): DesktopTaskSummary {
  return {
    id: task.id, repository: task.repository, state: task.state,
    created_at: task.created_at, updated_at: task.updated_at,
    error: task.error, report_status: reportStatus,
  };
}

function reportFor(task: DesktopTask, markdown: string): DesktopReport {
  return { task_id: task.id, snapshot_id: task.snapshot_id!, integrity: "verified", markdown };
}

function historyApi() {
  const api = completedApi();
  api.listTasks.mockResolvedValue({ tasks: [summary(completedTask), summary(secondTask)] });
  api.getTask.mockImplementation(async (id: string) => id === completedTask.id ? completedTask : secondTask);
  api.getReport.mockImplementation(async (id: string) => id === completedTask.id
    ? reportFor(completedTask, "旧报告正文") : reportFor(secondTask, "第二份报告正文"));
  return api;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

async function openHistory(repository: string) {
  await userEvent.click(await screen.findByRole("button", { name: (name) => name.startsWith(repository) }));
}

function expectSecondReport() {
  expect(screen.getByRole("heading", { name: "owner/second" })).toBeTruthy();
  expect(screen.getByText("第二份报告正文")).toBeTruthy();
  expect(screen.queryByText("旧报告正文")).toBeNull();
  expect(screen.queryByRole("heading", { name: "owner/repo" })).toBeNull();
}

describe("persistent history", () => {
  it("keeps loading and empty discovery distinct and ignores stale session storage", async () => {
    sessionStorage.setItem("repobrief.latestTaskId", "stale-task");
    const api = completedApi();
    const list = deferred<{ tasks: DesktopTaskSummary[] }>();
    api.listTasks.mockReturnValue(list.promise);
    render(<App api={api} />);
    expect(screen.getByText("正在读取任务历史。")).toBeTruthy();
    expect(screen.queryByText("暂无任务历史。")).toBeNull();
    await act(async () => list.resolve({ tasks: [] }));
    expect(screen.getByText("暂无任务历史。")).toBeTruthy();
    expect(api.getTask).not.toHaveBeenCalled();
  });

  it("shows discovery errors instead of an empty history", async () => {
    const api = completedApi();
    api.listTasks.mockRejectedValue(new ApiError(500, "历史读取失败"));
    render(<App api={api} />);
    expect((await screen.findByRole("alert")).textContent).toContain("历史读取失败");
    expect(screen.queryByText("暂无任务历史。")).toBeNull();
  });

  it.each([
    ["cancelled", "已取消", "用户结束了任务"],
    ["interrupted", "已中断", "分析进程意外退出"],
  ] as const)("preserves %s state and failure reason", async (state, label, error) => {
    const api = completedApi();
    const task = { ...completedTask, state, error, snapshot_id: null };
    api.listTasks.mockResolvedValue({ tasks: [summary(task, "not_published")] });
    api.getTask.mockResolvedValue(task);
    render(<App api={api} />);
    expect(await screen.findByText(label)).toBeTruthy();
    expect(screen.getByText(error)).toBeTruthy();
    expect(screen.getByText("尚未发布报告")).toBeTruthy();
    await openHistory(task.repository);
    expect(screen.getByRole("heading", { name: task.repository })).toBeTruthy();
    expect(api.getReport).not.toHaveBeenCalled();
  });

  it.each([
    ["missing", "报告缺失"], ["invalid", "报告校验失败"],
  ] as const)("does not render or read a report marked %s", async (status, label) => {
    const api = historyApi();
    api.listTasks.mockResolvedValue({ tasks: [summary(completedTask), summary(secondTask, status)] });
    render(<App api={api} />);
    await openHistory(completedTask.repository);
    expect(await screen.findByText("旧报告正文")).toBeTruthy();
    await openHistory(secondTask.repository);
    expect(await screen.findByRole("heading", { name: secondTask.repository })).toBeTruthy();
    expect(screen.getAllByText(label).length).toBeGreaterThan(0);
    expect(screen.queryByText("旧报告正文")).toBeNull();
    expect(screen.queryByText("第二份报告正文")).toBeNull();
    expect(api.getReport).not.toHaveBeenCalledWith(secondTask.id);
  });

  it("keeps the verified report through a failed detail refresh and successful retry", async () => {
    const api = historyApi();
    render(<App api={api} />);
    await openHistory(completedTask.repository);
    await screen.findByText("旧报告正文");
    expect(api.getReport).toHaveBeenCalledTimes(1);

    api.getTask.mockRejectedValueOnce(new ApiError(500, "详情暂时不可用"));
    await userEvent.click(screen.getByRole("button", { name: "刷新任务状态" }));
    expect((await screen.findByRole("alert")).textContent).toContain("详情暂时不可用");
    expect(api.getReport).toHaveBeenCalledTimes(1);

    await userEvent.click(screen.getByRole("button", { name: "刷新任务状态" }));
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(api.getTask).toHaveBeenCalledTimes(3);
    expect(api.getReport).toHaveBeenCalledTimes(1);
    expect(screen.getByText("旧报告正文")).toBeTruthy();
    expect(screen.queryByText("正在读取已验证报告。")).toBeNull();
  });

  it("distinguishes repeated repositories by accessible dates, task and report states, and failure reason", async () => {
    const api = historyApi();
    const interrupted: DesktopTask = {
      ...secondTask,
      repository: completedTask.repository,
      state: "interrupted",
      created_at: "2025-08-01T08:00:00Z",
      updated_at: "2025-08-02T08:00:00Z",
      snapshot_id: null,
      error: "分析进程意外退出",
    };
    api.listTasks.mockResolvedValue({ tasks: [summary(completedTask), summary(interrupted, "not_published")] });
    render(<App api={api} />);

    const completed = await screen.findByRole("button", {
      name: /owner\/repo\s*分析完成\s*创建：.*2026.*更新：.*2026.*报告可用/,
    });
    const stopped = screen.getByRole("button", {
      name: /owner\/repo\s*已中断\s*创建：.*2025.*更新：.*2025.*尚未发布报告\s*分析进程意外退出/,
    });
    expect(completed).not.toBe(stopped);
  });

  it("ignores A details that arrive after B details", async () => {
    const api = historyApi();
    const first = deferred<DesktopTask>();
    api.getTask.mockImplementation((id: string) => id === completedTask.id ? first.promise : Promise.resolve(secondTask));
    render(<App api={api} />);
    await openHistory(completedTask.repository);
    await openHistory(secondTask.repository);
    await screen.findByText("第二份报告正文");
    await act(async () => first.resolve(completedTask));
    expectSecondReport();
    expect(api.getReport).not.toHaveBeenCalledWith(completedTask.id);
  });

  it("ignores an in-flight A poll after selecting B", async () => {
    vi.useFakeTimers();
    const api = historyApi();
    const poll = deferred<DesktopTask>();
    const active = { ...completedTask, state: "running" as const, snapshot_id: null };
    api.listTasks.mockResolvedValue({ tasks: [summary(active, "not_published"), summary(secondTask)] });
    api.getTask.mockResolvedValueOnce(active).mockReturnValueOnce(poll.promise).mockResolvedValue(secondTask);
    render(<App api={api} />);
    await act(async () => {});
    fireEvent.click(screen.getByRole("button", { name: /^owner\/repo/ }));
    await act(async () => {});
    await act(async () => vi.advanceTimersByTime(1000));
    expect(api.getTask).toHaveBeenCalledTimes(2);
    fireEvent.click(screen.getByRole("button", { name: /^owner\/second/ }));
    await act(async () => {});
    await act(async () => poll.resolve(completedTask));
    expectSecondReport();
  });

  it("refreshes history once when the selected task first reaches a terminal state", async () => {
    vi.useFakeTimers();
    const api = historyApi();
    const active = {
      ...completedTask,
      state: "running" as const,
      updated_at: "2026-09-20T08:01:00Z",
      snapshot_id: null,
    };
    const finished = {
      ...completedTask,
      updated_at: "2026-09-20T08:03:00Z",
    };
    api.listTasks
      .mockResolvedValueOnce({
        tasks: [summary(active, "not_published"), summary(secondTask)],
      })
      .mockResolvedValue({
        tasks: [summary(secondTask), summary(finished)],
      });
    api.getTask.mockResolvedValueOnce(active).mockResolvedValue(finished);

    render(<App api={api} />);
    await act(async () => {});
    fireEvent.click(screen.getByRole("button", { name: /^owner\/repo/ }));
    await act(async () => {});
    await act(async () => vi.advanceTimersByTime(1000));
    await act(async () => {});

    expect(api.listTasks).toHaveBeenCalledTimes(2);
    const historySection = screen
      .getByRole("heading", { name: "近期任务历史" })
      .closest("section");
    expect(historySection).not.toBeNull();
    const historyRows = Array.from(
      historySection!.querySelectorAll<HTMLButtonElement>("button.history-item"),
    );
    expect(historyRows[0].textContent).toContain("owner/second");
    expect(screen.getByRole("button", {
      name: /^owner\/repo\s*分析完成.*报告可用/,
    })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "刷新任务状态" }));
    await act(async () => {});
    expect(api.listTasks).toHaveBeenCalledTimes(2);
  });

  it("ignores A report that arrives after B report", async () => {
    const api = historyApi();
    const first = deferred<DesktopReport>();
    api.getReport.mockImplementation((id: string) => id === completedTask.id ? first.promise : Promise.resolve(reportFor(secondTask, "第二份报告正文")));
    render(<App api={api} />);
    await openHistory(completedTask.repository);
    expect(api.getReport).toHaveBeenCalledWith(completedTask.id);
    await openHistory(secondTask.repository);
    await screen.findByText("第二份报告正文");
    await act(async () => first.resolve(reportFor(completedTask, "旧报告正文")));
    expectSecondReport();
  });

  it.each(["details", "report"])("clears A immediately and keeps B %s failure without old content", async (stage) => {
    const api = historyApi();
    const failure = deferred<never>();
    if (stage === "details") {
      api.getTask.mockImplementation((id: string) => id === secondTask.id ? failure.promise : Promise.resolve(completedTask));
    } else {
      api.getReport.mockImplementation((id: string) => id === secondTask.id ? failure.promise : Promise.resolve(reportFor(completedTask, "旧报告正文")));
    }
    render(<App api={api} />);
    await openHistory(completedTask.repository);
    await screen.findByText("旧报告正文");
    await openHistory(secondTask.repository);
    expect(screen.queryByText("旧报告正文")).toBeNull();
    await act(async () => failure.reject(new ApiError(500, "第二个任务读取失败")));
    expect(screen.getByRole("alert").textContent).toContain("第二个任务读取失败");
    expect(screen.queryByText("旧报告正文")).toBeNull();
    expect(screen.queryByRole("heading", { name: "owner/repo" })).toBeNull();
  });

  it("revalidates available reports and shows a 409 without the previous body", async () => {
    const api = historyApi();
    const report = deferred<DesktopReport>();
    api.getReport.mockImplementation((id: string) => id === secondTask.id ? report.promise : Promise.resolve(reportFor(completedTask, "旧报告正文")));
    render(<App api={api} />);
    await openHistory(completedTask.repository);
    await screen.findByText("旧报告正文");
    await openHistory(secondTask.repository);
    expect(api.getReport).toHaveBeenCalledWith(secondTask.id);
    await act(async () => report.reject(new ApiError(409, "快照完整性校验失败")));
    expect(screen.getByRole("heading", { name: secondTask.repository })).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toContain("快照完整性校验失败");
    expect(screen.queryByText("旧报告正文")).toBeNull();
  });
});
