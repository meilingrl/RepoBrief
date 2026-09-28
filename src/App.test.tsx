import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "./App";
import { ApiError, type DesktopApi, type DesktopTask } from "./api";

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
    expect(api.getReport).toHaveBeenCalledWith(completedTask.id);
  });

  it("restores a durable terminal task when the task view is opened again", async () => {
    sessionStorage.setItem("repobrief.latestTaskId", completedTask.id);
    const api = completedApi();

    render(<App api={api} />);

    expect(await screen.findByText("数据完整性：complete")).toBeTruthy();
    expect(api.getTask).toHaveBeenCalledWith(completedTask.id);
  });

  it("shows the sidecar's input failure without inventing a task state", async () => {
    const user = userEvent.setup();
    const api = {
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
