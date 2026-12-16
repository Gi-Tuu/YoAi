import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import { OverlayBar, OverlayHighlightWindow } from "./components/OverlayBar";
import "./styles/app.css";

const overlay = new URLSearchParams(window.location.search).get("overlay");

if (overlay === "bar" || overlay === "highlight") {
  document.documentElement.classList.add("overlay-root");
  document.body.classList.add("overlay-root");
}

function Root() {
  if (overlay === "bar") return <OverlayBar />;
  if (overlay === "highlight") return <OverlayHighlightWindow />;
  return <App />;
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <Root />
  </React.StrictMode>,
);