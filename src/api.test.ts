import { describe, expect, it, vi } from "vitest";

import { invoke } from "@tauri-apps/api/core";
import { createDesktopApi } from "./api";

vi.mock("@tauri-apps/api/core", () => ({
  invoke: vi.fn(),
}));

describe("createDesktopApi", () => {
  it("submits the public repository through the session-scoped task contract", async () => {
    const fetchRequest = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          id: "a1ec32ea-6332-4171-a73d-a6850d637471",
          repository: "owner/repo",
          state: "running",
          created_at: "2026-09-20T08:00:00Z",
          updated_at: "2026-09-20T08:00:00Z",
          snapshot_id: null,
          error: null,
          events: [],
        }),
        { status: 201, headers: { "Content-Type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetchRequest);
    const api = createDesktopApi({
      baseUrl: "http://127.0.0.1:43120",
      sessionToken: "private-desktop-session",
    });

    await api.submitTask("owner/repo");

    expect(fetchRequest).toHaveBeenCalledWith(
      "http://127.0.0.1:43120/api/v1/tasks",
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-RepoBrief-Session": "private-desktop-session",
        },
        body: JSON.stringify({ repository: "owner/repo" }),
      },
    );
  });

  it("discovers persisted tasks through the authenticated list route", async () => {
    const fetchRequest = vi.fn().mockResolvedValue(new Response(
      JSON.stringify({ tasks: [] }),
      { headers: { "Content-Type": "application/json" } },
    ));
    vi.stubGlobal("fetch", fetchRequest);
    const api = createDesktopApi({
      baseUrl: "http://127.0.0.1:43120/",
      sessionToken: "private-desktop-session",
    });

    expect(await api.listTasks()).toEqual({ tasks: [] });
    expect(fetchRequest).toHaveBeenCalledWith(
      "http://127.0.0.1:43120/api/v1/tasks",
      { headers: {
        "Content-Type": "application/json",
        "X-RepoBrief-Session": "private-desktop-session",
      } },
    );
  });

  it("reads an application/json report artifact without consuming its response body twice", async () => {
    const fetchRequest = vi.fn().mockResolvedValue(
      new Response('{"score":1}', {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchRequest);
    const api = createDesktopApi({
      baseUrl: "http://127.0.0.1:43120",
      sessionToken: "private-desktop-session",
    });

    const artifact = await api.readReportArtifact(
      "task-123",
      "metrics.json",
    );

    expect(await artifact.text()).toBe('{"score":1}');
    expect(fetchRequest).toHaveBeenCalledWith(
      "http://127.0.0.1:43120/api/v1/tasks/task-123/report-artifact?artifact=metrics.json",
      {
        headers: {
          "Content-Type": "application/json",
          "X-RepoBrief-Session": "private-desktop-session",
        },
      },
    );
  });

  it("sends only the controlled artifact name and bytes to the native save bridge", async () => {
    vi.mocked(invoke).mockResolvedValueOnce(true);
    const api = createDesktopApi({
      baseUrl: "http://127.0.0.1:43120",
      sessionToken: "private-desktop-session",
    });
    const content = new Uint8Array([123, 125]);

    await api.saveReportArtifact("metrics.json", content);

    expect(invoke).toHaveBeenCalledWith("save_report_artifact", {
      filename: "metrics.json",
      content: [123, 125],
    });
  });
});
