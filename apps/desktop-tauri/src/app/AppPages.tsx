import type { ReactNode } from "react";
import type { PageId } from "../components/PagePulse";
import type { ProjectInfo, SessionInfo, SnapshotMsg } from "../types/ipc";
import { ipc } from "../lib/ipc";
import { useEffect } from "react";
import { GoalsPage } from "../components/GoalsPage";
import { ProjectSpace } from "../components/ProjectSpace";
import { createLazyPage } from "../lib/lazyPage";

const businessMod = createLazyPage(() => import("../components/BusinessPage").then(m => ({ default: m.BusinessPage })));
const canvasMod = createLazyPage(() => import("../components/CanvasPage").then(m => ({ default: m.CanvasPage })));
const commsMod = createLazyPage(() => import("../components/CommsPage").then(m => ({ default: m.CommsPage })));
const galaxyMod = createLazyPage(() => import("../components/GalaxyPage").then(m => ({ default: m.GalaxyPage })));
const knowledgeMod = createLazyPage(() => import("../components/KnowledgePage").then(m => ({ default: m.KnowledgePage })));
const schedulerMod = createLazyPage(() => import("../components/SchedulerPage").then(m => ({ default: m.SchedulerPage })));
const BusinessPage = businessMod.View;
const CanvasPage = canvasMod.View;
const CommsPage = commsMod.View;
const GalaxyPage = galaxyMod.View;
const KnowledgePage = knowledgeMod.View;
const SchedulerPage = schedulerMod.View;

type Props = {
  businessTarget?:string;
  page: PageId;
  snap: SnapshotMsg | null;
  project: ProjectInfo | undefined;
  sessions: SessionInfo[];
  theme: "dark" | "light";
  motion: boolean;
  busy: boolean;
  ready: boolean;
  goalTarget: string | undefined;
  archiveTarget: string | undefined;
  jobTarget: string | undefined;
  navFlags: { weak: number; schedulerOff: boolean };
  pulseLayer: ReactNode;
  enterSession: (id: string, source?: HTMLElement, create?: () => Promise<void>) => void;
  setSpace: (id: string) => void;
  navigate: (next: PageId) => void;
  focusJob: (id: string) => void;
  setArchiveTarget: (id: string | undefined) => void;
  editSession: (kind: "rename" | "delete", session: SessionInfo) => void;
};

export function AppPages({
  businessTarget, page, snap, project, sessions, theme, motion, busy, ready,
  goalTarget, archiveTarget, jobTarget, navFlags, pulseLayer,
  enterSession, setSpace, navigate, focusJob, setArchiveTarget, editSession,
}: Props) {
  // 首屏渲染完成后并行预热次级页面分包，首次点击时多数已就绪（已就绪则直接同步渲染）
  useEffect(() => {
    void Promise.allSettled([
      businessMod.preload(), canvasMod.preload(), commsMod.preload(),
      galaxyMod.preload(), knowledgeMod.preload(), schedulerMod.preload(),
    ]);
  }, []);

  return (
    <>
      {page === "project" && project && (
        <ProjectSpace key={project.id} project={project} sessions={sessions}
          dark={theme === "dark"} motion={motion} busy={busy || !ready} current={snap?.current_id}
          enter={enterSession} create={source => enterSession("new", source, () => ipc.newSessionInProject(project.id))}
          edit={(kind, s) => editSession(kind, s)} />
      )}
      {page === "comms" && <CommsPage />}
      {page === "goals" && (
        <GoalsPage snap={snap} target={goalTarget} motion={motion} dark={theme === "dark"}
          open={(kind, id) => {
            if (kind === "project") { setSpace(id); navigate("project"); }
            else if (kind === "session") enterSession(id);
            else { navigate("schedule"); focusJob(id); }
          }} />
      )}
      {page === "knowledge" && (
        <KnowledgePage dark={theme === "dark"} motion={motion} sessions={sessions}
          openSession={sid => enterSession(sid)} />
      )}
      {page === "galaxy" && (
        <GalaxyPage target={archiveTarget} onLocated={() => setArchiveTarget(undefined)}
          dark={theme === "dark"} weak={navFlags.weak} />
      )}
      {page === "schedule" && (
        <SchedulerPage initialJob={jobTarget} onOpenSession={sid => enterSession(sid)} />
      )}
      {page === "business" && (
        <BusinessPage initialTask={businessTarget} projects={snap?.projects ?? []} onOpenSession={sid => enterSession(sid)} />
      )}
      {page === "canvas" && <CanvasPage dark={theme === "dark"} motion={motion} />}
      {pulseLayer}
    </>
  );
}