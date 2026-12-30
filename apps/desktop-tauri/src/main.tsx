import { migrateNotes } from "./lib/notesExtension";
import { FloatingControls } from "./components/FloatingControls";
import React from "react";
import { Suspense, lazy } from "react";
import ReactDOM from "react-dom/client";
import { panelId } from "./lib/panels";
import App from "./App";
import { OverlayBar, OverlayHighlightWindow } from "./components/OverlayBar";

// 独立拆出面板窗口才用到的子树按需分包；主窗口不加载 CommsPage/ToolDock/DesktopPanel 入口代码
const LazyPanelRoot = lazy(() => import("./PanelRoot").then(m => ({ default: m.PanelRoot })));
import "./styles/app.css";
import "./styles/landscape.css";
import "./styles/sceneState.css";
import "./styles/reading.css";
import { installOrbitRails } from "./lib/orbitRails";
import { installWindowMotion } from "./lib/windowMotion";

const overlay = new URLSearchParams(window.location.search).get("overlay");

if (overlay === "bar" || overlay === "highlight") {
  document.documentElement.classList.add("overlay-root");
  document.body.classList.add("overlay-root");
}

function Root() {
  if (panelId) return <Suspense fallback={null}><LazyPanelRoot /></Suspense>;
  if (overlay === "bar") return <OverlayBar />;
  if (overlay === "highlight") return <OverlayHighlightWindow />;
  return <App />;
}

if (!panelId && !overlay && "__TAURI_INTERNALS__" in window) {
  installWindowMotion();
  void migrateNotes().catch(console.error);
}

function syncSceneVisibility() {
  document.documentElement.toggleAttribute("data-scene-sleep", document.hidden);
}
document.addEventListener("visibilitychange", syncSceneVisibility);
syncSceneVisibility();

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    {!overlay&&<FloatingControls/>}
    <Root />
  </React.StrictMode>,
);

if (overlay !== "highlight") {
  const dispose = installOrbitRails();
  import.meta.hot?.dispose(dispose);
}
