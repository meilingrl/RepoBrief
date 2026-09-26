import { invoke } from "@tauri-apps/api/core";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./App";
import { createDesktopApi, type DesktopSession } from "./api";
import "./styles.css";

function startupError(reason: unknown): string {
  if (reason instanceof Error && reason.message) {
    return reason.message;
  }
  if (typeof reason === "string" && reason) {
    return reason;
  }
  return "无法启动本机分析服务。";
}

async function bootstrap() {
  const root = createRoot(document.getElementById("root")!);
  try {
    const session = await invoke<DesktopSession>("desktop_session");
    root.render(
      <StrictMode>
        <App api={createDesktopApi(session)} />
      </StrictMode>,
    );
  } catch (reason) {
    root.render(
      <main className="startup-failure">
        <p className="eyebrow">启动失败</p>
        <h1>RepoBrief 无法连接本机分析服务</h1>
        <p role="alert">{startupError(reason)}</p>
      </main>,
    );
  }
}

void bootstrap();
