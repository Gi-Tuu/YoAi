import { useState, type ReactNode } from "react";
import { open } from "@tauri-apps/plugin-dialog";
import { ipc } from "../lib/ipc";
import type { ProjectInfo, SessionInfo } from "../types/ipc";

interface Props {
  projects: ProjectInfo[];
  sessions: SessionInfo[];
  currentSessionId: string;
  ready: boolean;
  busy: boolean;
  onError: (message: string) => void;
  renderSession?: (session: SessionInfo) => ReactNode;
  onNew?: (source: HTMLElement, request: () => Promise<void>) => void;
}

export function ProjectPanel({ projects, sessions, currentSessionId, ready, busy, onError, renderSession, onNew }: Props) {
  const [query, setQuery] = useState("");
  const key = query.trim().toLowerCase();
  const current = sessions.find(s => s.id === currentSessionId);
  const projectOf = (s: SessionInfo) => s.mode === "project" || !!s.project_id;
  const active = projects.find(p => p.id === current?.project_id);
  const known = new Set(projects.map(p => p.id));
  const create = (source: HTMLElement, request: () => Promise<void>) => {
    if (onNew) onNew(source, request);
    else void request().catch(e => onError(String(e)));
  };
  const pickFolder = async (source: HTMLElement) => {
    try {
      const path = await open({ directory: true, multiple: false, title: "选择项目文件夹" });
      if (typeof path !== "string" || !path) return;
      const name = path.split(/[\\/]/).filter(Boolean).pop() || "项目";
      create(source, () => ipc.createProject(name, path, name + " · 会话"));
    } catch (error) { onError(String(error)); }
  };

  function group(label: string, rows: SessionInfo[], project?: ProjectInfo) {
    const shown = label.toLowerCase().includes(key) ? rows : rows.filter(s => s.name.toLowerCase().includes(key));
    if (key && !shown.length) return null;
    const selected = rows.some(s => s.id === currentSessionId);
    return <section key={project?.id ?? label} className="session-group" aria-label={label}>
      <details open={!!key || selected || !project || projects.length <= 3}>
        <summary title={project?.path}>
          {project && <svg width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
            <path d="M2 5V3h6l2 3h8v10H2Z" />
          </svg>}
          <strong>{label}</strong><small>{shown.length}</small>
        </summary>
        {project && <div className="folder-location" title={project.path}>{project.path}</div>}
        <ul className="session-list">
          {shown.map(s => renderSession ? renderSession(s) : <li key={s.id}>{s.name}</li>)}
          {!shown.length && <li className="session-empty">暂无会话</li>}
        </ul>
      </details>
      {project && <div className="folder-actions">
        <button title={"在「" + label + "」中创建会话"} disabled={!ready || busy}
          onClick={e => create(e.currentTarget, () => ipc.newSessionInProject(project.id))}>＋ 会话</button>
        <button className="ghost" title="删除项目定义，保留会话" aria-label={"移除项目 " + label} disabled={!ready || busy}
          onClick={() => void ipc.deleteProject(project.id).catch(e => onError(String(e)))}>×</button>
      </div>}
    </section>;
  }

  const ordinary = sessions.filter(s => !projectOf(s));
  const missing = sessions.filter(s => projectOf(s) && !known.has(s.project_id ?? ""));
  const folders = projects.map(p => group(p.name, sessions.filter(s => s.project_id === p.id), p));
  const normal = group("普通会话", ordinary);
  const orphan = missing.length ? group("项目未关联", missing) : null;
  return <>
    <header>
      <strong>会话</strong>
      <button disabled={!ready || busy} onClick={e => create(e.currentTarget, () => ipc.createSession("新会话"))}>＋ 新建普通会话</button>
      <button disabled={!ready || busy} onClick={e => void pickFolder(e.currentTarget)}>＋ 创建项目</button>
    </header>
    <input className="session-search" type="search" aria-label="搜索会话或项目" placeholder="搜索会话或项目"
      value={query} onChange={e => setQuery(e.target.value)} />
    {active && <div className="project-current" title={active.path}>当前：{active.name}</div>}
    <div className="session-groups">
      {!projects.length && !key && <div className="folder-caption">暂无项目 · 普通会话使用沙箱</div>}
      {folders.some(Boolean) && <div className="folder-caption">项目会话</div>}
      {folders}{orphan}{normal}
      {!folders.some(Boolean) && !orphan && !normal && <p className="session-empty">没有匹配的会话</p>}
    </div>
  </>;
}
