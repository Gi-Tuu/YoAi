import {todayCards} from "./app/TodayWindows";
import { CommsPage } from "./components/CommsPage";
import { migrateNotes } from "./lib/notesExtension";
import { DeliveryContext } from "./components/FileChanges";
import { FloatingControls } from "./components/FloatingControls";
import { QueueContext } from "./components/Queue";
import { queueFromPanel, revertFromPanel } from "./lib/panels";
import React from "react";
import ReactDOM from "react-dom/client";
import { panelId } from "./lib/panels";
import { ToolDock } from "./components/ToolDock";
import { DesktopPanel,usePanelPacket } from "./components/DesktopPanel";
import App from "./App";
import { OverlayBar, OverlayHighlightWindow } from "./components/OverlayBar";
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

function PanelRoot() {
  const props = usePanelPacket();
  if(panelId.startsWith("today-"))return <DesktopPanel card={todayCards(props).find(c=>c.id===panelId)!}/>;
  if(panelId.startsWith("comm-")) return <CommsPage/>;
  return <QueueContext.Provider value={props.queue?{...props.queue,act:queueFromPanel}:null}>
    <DeliveryContext.Provider value={{view:props.delivery??null,revert:revertFromPanel}}>
      <ToolDock {...props} />
    </DeliveryContext.Provider>
  </QueueContext.Provider>;
}

function Root() {
  if (panelId) return <PanelRoot />;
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
