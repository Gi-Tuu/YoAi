import type { Dispatch, ReactNode, SetStateAction } from "react";
import dayLogo from "../assets/yoai-day.png";
import nightLogo from "../assets/yoai-night.png";
import { Landscape } from "../components/Landscape";
import { OrbitScroll } from "../components/OrbitScroll";
import type { PageId } from "../components/PagePulse";
import { ProjectPanel, Shortcuts } from "../components/ProjectPanel";
import { SettingsGear } from "../components/SettingsPage";
import { isWorkspace, type Destination } from "../lib/sidebar";
import type { SnapshotMsg } from "../types/ipc";
import { SidebarClock } from "./chrome";

import { ModeSwitch } from "./DisplayMode";
export interface AppSidebarProps {
  chooseMode:(calm:boolean)=>void;
  settingsOpen: boolean;
  theme: "light" | "dark";
  railScrollRef: { current: HTMLDivElement | null };
  page: PageId;
  space: string;
  setSpace: Dispatch<SetStateAction<string>>;
  pulse: (id: PageId, source?: HTMLElement) => unknown;
  navigate: (next: PageId, source?: HTMLElement) => void;
  find: Dispatch<SetStateAction<boolean>>;
  snap: SnapshotMsg | null;
  sessions: SnapshotMsg["sessions"];
  ready: boolean;
  busy: boolean;
  setErr: (message: string) => void;
  enterSession: (id: string, source?: HTMLElement, request?: () => Promise<void>) => void;
  sessionLabel: (session: { name: string; created_at?: string }) => string;
  setDialog: (dialog:
    | { kind: "rename"; sessionId: string; initial: string }
    | { kind: "delete"; sessionId: string; name: string }
    | { kind: "edit"; index: number; initial: string }
    | null) => void;
  pins: Destination[];
  setPins: Dispatch<SetStateAction<Destination[]>>;
  navFlags: { weak: number; schedulerOff: boolean };
  offlineDemo: boolean;
  openSettings: (target: Destination | null) => void;
  horizon: ReactNode;
}

export function AppSidebar({ chooseMode,
  settingsOpen, theme, railScrollRef, page, space, setSpace, pulse, navigate, find, snap, sessions, ready, busy,
  setErr, enterSession, sessionLabel, setDialog, pins, setPins, navFlags, offlineDemo, openSettings, horizon,
}: AppSidebarProps) {
  return (
    <nav className="toc" aria-label="目录" {...(settingsOpen ? { inert: "" } : {})}>
      <div className="toc-masthead">
        <Landscape dark={theme === "dark"} />
        <img className="brand-mark" src={theme === "dark" ? nightLogo : dayLogo}
             width="48" height="48" alt="YoAi" draggable={false} />
        <SidebarClock />
      </div>

      <ModeSwitch choose={chooseMode}/>
      <div className="rail-scroll">
        <div id="rail-list" className="rail-viewport" ref={railScrollRef}>
        <div className="toc-body">
        <ProjectPanel space={page === "project" ? space : undefined} onSpace={(id, source) => {
          if (page === "project" && id !== space) pulse("project", source);
          setSpace(id); navigate("project", source);
        }} onSearch={() => find(true)} projects={snap?.projects ?? []} sessions={sessions}
          currentSessionId={snap?.current_id ?? ""} ready={ready} busy={busy}
          onError={setErr} onNew={(source, request) => enterSession("new", source, request)}
          onPick={enterSession} sessionLabel={sessionLabel}
          onEdit={(kind, s) => setDialog(kind === "rename"
            ? { kind, sessionId: s.id, initial: s.name }
            : { kind, sessionId: s.id, name: s.name })}>
          {page !== "chat" && <button className="rail-link" onClick={e => navigate("chat", e.currentTarget)}>← 返回对话</button>}
          <Shortcuts home={navigate} pins={pins} reorder={setPins} page={page} weak={navFlags.weak} schedulerOff={navFlags.schedulerOff}
            offlineDemo={offlineDemo} go={(id, source) => isWorkspace(id) ? navigate(id, source) : openSettings(id)} />
        </ProjectPanel>
        </div>
        </div>
        <OrbitScroll viewport={railScrollRef} controls="rail-list" label="侧栏滚动条" />
      </div>
      <SettingsGear onClick={() => openSettings("general")} />
      {horizon}
    </nav>
  );
}