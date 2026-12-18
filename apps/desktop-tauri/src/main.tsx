import { QueueContext } from "./components/Queue";
import { queueFromPanel } from "./lib/panels";
import React from "react";
import ReactDOM from "react-dom/client";
import { panelId } from "./lib/panels";
import { ToolDock } from "./components/ToolDock";
import { usePanelPacket } from "./components/DesktopPanel";
import App from "./App";
import { OverlayBar, OverlayHighlightWindow } from "./components/OverlayBar";
import "./styles/app.css";
import "./styles/landscape.css";
import { installOrbitRails } from "./lib/orbitRails";
import { installWindowMotion } from "./lib/windowMotion";

const overlay = new URLSearchParams(window.location.search).get("overlay");

if (overlay === "bar" || overlay === "highlight") {
  document.documentElement.classList.add("overlay-root");
  document.body.classList.add("overlay-root");
}

function PanelRoot() {
  const props = usePanelPacket();
  return <QueueContext.Provider value={props.queue?{...props.queue,act:queueFromPanel}:null}>
    <ToolDock {...props} />
  </QueueContext.Provider>;
}

function Root() {
  if (panelId) return <PanelRoot />;
  if (overlay === "bar") return <OverlayBar />;
  if (overlay === "highlight") return <OverlayHighlightWindow />;
  return <App />;
}

if (!panelId && !overlay && "__TAURI_INTERNALS__" in window) installWindowMotion();

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <Root />
  </React.StrictMode>,
);

if (overlay !== "highlight") {
  const dispose = installOrbitRails();
  import.meta.hot?.dispose(dispose);
}
