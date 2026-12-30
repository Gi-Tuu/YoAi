import { useState } from "react";
import type { CanvasNode } from "./canvasPresets";

export type ViewState = { x: number; y: number; z: number };

export function CanvasMinimap(props: {
  nodes: CanvasNode[];
  selected: string[];
  view: ViewState;
  stageW: number;
  stageH: number;
  onCenterWorld: (wx: number, wy: number) => void;
}) {
  const { nodes, selected, view, stageW, stageH, onCenterWorld } = props;
  const W = 192, H = 130;
  const vx0 = -view.x / view.z, vy0 = -view.y / view.z;
  const vw = stageW / view.z, vh = stageH / view.z;

  const body = nodes.filter((n) => n.type !== "group");
  const ptsX: number[] = [vx0, vx0 + vw];
  const ptsY: number[] = [vy0, vy0 + vh];
  for (const n of body) {
    ptsX.push(n.x, n.x + n.w);
    ptsY.push(n.y, n.y + n.h);
  }
  const pad = 90;
  const minX = Math.min(...ptsX) - pad, maxX = Math.max(...ptsX) + pad;
  const minY = Math.min(...ptsY) - pad, maxY = Math.max(...ptsY) + pad;
  const spanX = Math.max(600, maxX - minX), spanY = Math.max(600, maxY - minY);
  const scale = Math.min((W - 12) / spanX, (H - 12) / spanY);
  const ox = (W - spanX * scale) / 2 - minX * scale;
  const oy = (H - spanY * scale) / 2 - minY * scale;

  const colorOf = (n: CanvasNode) => {
    if (selected.includes(n.id)) return "#f5b93c";
    if (n.type === "image") return "#3eb88c";
    if (n.type === "model3d") return "#e88945";
    if (n.type === "video") return "#a774f0";
    if (n.type === "prompt") return "#5b8cf0";
    return "#8a94a6";
  };

  const handleJump = (e: React.PointerEvent<SVGSVGElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const sx = ((e.clientX - rect.left) / rect.width) * W;
    const sy = ((e.clientY - rect.top) / rect.height) * H;
    const wx = (sx - ox) / scale, wy = (sy - oy) / scale;
    onCenterWorld(wx, wy);
  };

  return (
    <div className="cv-minimap" title="小地图：点击跳转视角（拖空白平移，Shift+拖空白框选）">
      <svg width="100%" height="100%" viewBox={`0 0 ${W} ${H}`}
        style={{ cursor: "crosshair", display: "block" }}
        onMouseDown={(e) => e.stopPropagation()}
        onPointerDown={(e) => {
          e.stopPropagation();
          e.currentTarget.setPointerCapture(e.pointerId);
          handleJump(e);
        }}
        onPointerMove={(e) => { if (e.buttons & 1) handleJump(e); }}>
        {nodes.filter((n) => n.type === "group").map((g) => (
          <rect key={g.id} x={g.x * scale + ox} y={g.y * scale + oy} width={Math.max(2, g.w * scale)} height={Math.max(2, g.h * scale)}
            fill="rgba(91,130,220,0.16)" stroke="rgba(91,130,220,0.5)" strokeWidth={0.6} rx={1.5} />
        ))}
        {body.map((n) => (
          <rect key={n.id} x={n.x * scale + ox} y={n.y * scale + oy} width={Math.max(2, n.w * scale)} height={Math.max(2, n.h * scale)}
            fill={colorOf(n)} fillOpacity={0.85} rx={1} />
        ))}
        <rect x={vx0 * scale + ox} y={vy0 * scale + oy} width={vw * scale} height={vh * scale}
          fill="rgba(255,255,255,0.12)" stroke="currentColor" strokeWidth={1.2} />
      </svg>
    </div>
  );
}

export function CanvasSearchBar(props: {
  query: string;
  onQueryChange: (q: string) => void;
  total: number;
  currentIndex: number;
  onPrev: () => void;
  onNext: () => void;
  onClose: () => void;
}) {
  const { query, onQueryChange, total, currentIndex, onPrev, onNext, onClose } = props;
  return (
    <div className="cv-searchbar" onMouseDown={(e) => e.stopPropagation()}>
      <span style={{ fontSize: 13, opacity: 0.7 }}>🔍</span>
      <input
        autoFocus
        value={query}
        placeholder="搜索卡片标题、提示词、备注…（回车跳下一个）"
        onChange={(e) => onQueryChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter") { e.preventDefault(); if (e.shiftKey) onPrev(); else onNext(); }
          if (e.key === "Escape") { e.preventDefault(); onClose(); }
          e.stopPropagation();
        }}
      />
      <span className="cv-search-count">{query.trim() ? (total ? `${currentIndex + 1}/${total}` : "0/0") : ""}</span>
      <button className="cv-btn ghost" title="上一个 (Shift+Enter)" disabled={!total} onClick={onPrev}>↑</button>
      <button className="cv-btn ghost" title="下一个 (Enter)" disabled={!total} onClick={onNext}>↓</button>
      <button className="cv-btn ghost" title="关闭 (Esc)" onClick={onClose}>×</button>
    </div>
  );
}

export type ProjectOption = { id: string; name: string; path: string };

export function CanvasExportModal(props: {
  boardTitle: string;
  selectedCount: number;
  totalCount: number;
  projects: ProjectOption[];
  busy: boolean;
  result: { ok: boolean; text: string; revealPath?: string } | null;
  onClose: () => void;
  onRun: (kind: "zip" | "project" | "memo", scope: "selected" | "all", projectId: string) => void;
  onReveal: (p: string) => void;
}) {
  const { boardTitle, selectedCount, totalCount, projects, busy, result, onClose, onRun, onReveal } = props;
  const [scope, setScope] = useState<"selected" | "all">(selectedCount > 0 ? "selected" : "all");
  const [projId, setProjId] = useState<string>(projects[0]?.id || "");

  return (
    <div className="cv-modal-mask" style={{ zIndex: 10060 }} onClick={() => { if (!busy) onClose(); }}>
      <div className="cv-export-modal" style={{ width: 560, maxWidth: "94vw", maxHeight: "88vh", overflowY: "auto", padding: 16 }}
        onClick={(e) => e.stopPropagation()} onMouseDown={(e) => e.stopPropagation()}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 12 }}>
          <strong style={{ fontSize: 15 }}>导出与归档 · {boardTitle}</strong>
          <button className="cv-btn ghost" disabled={busy} onClick={onClose}>×</button>
        </div>

        <div className="cv-export-row">
          <label style={{ display: "flex", alignItems: "center", gap: 6 }}>
            <input type="radio" checked={scope === "selected"} disabled={selectedCount === 0 || busy} onChange={() => setScope("selected")} />
            仅选中的卡片（{selectedCount} 张，分组框会自动带上组内成员）
          </label>
          <label style={{ display: "flex", alignItems: "center", gap: 6 }}>
            <input type="radio" checked={scope === "all"} disabled={busy} onChange={() => setScope("all")} />
            整张画布（{totalCount} 张非分组卡）
          </label>
        </div>

        <div className="cv-export-row" style={{ flexDirection: "column", alignItems: "stretch" }}>
          <div style={{ fontWeight: 600, marginBottom: 4 }}>1. 导出 zip 作品包</div>
          <div style={{ color: "var(--cv-dim)", fontSize: 12, marginBottom: 6 }}>
            按图片 / 视频 / 模型分类打包原文件、GLB 与 .blend 工程，附带 manifest.json 与作品说明.md（自动剔除密钥字段，只显示钥匙名称）。
          </div>
          <div><button className="cv-btn primary" disabled={busy} onClick={() => onRun("zip", scope, projId)}>{busy ? "打包中…" : "生成 zip 作品包"}</button></div>
        </div>

        <div className="cv-export-row" style={{ flexDirection: "column", alignItems: "stretch" }}>
          <div style={{ fontWeight: 600, marginBottom: 4 }}>2. 归档到项目文件夹</div>
          {projects.length ? (
            <>
              <select className="cv-select" style={{ marginBottom: 6 }} value={projId} disabled={busy} onChange={(e) => setProjId(e.target.value)}>
                {projects.map((p) => <option key={p.id} value={p.id}>{p.name} — {p.path}</option>)}
              </select>
              <div style={{ color: "var(--cv-dim)", fontSize: 12, marginBottom: 6 }}>复制到所选项目的 <code>canvas-assets/</code> 下新建独立子目录，附清单与说明，方便项目 Agent 直接读取。</div>
              <div><button className="cv-btn" disabled={busy || !projId} onClick={() => onRun("project", scope, projId)}>归档到所选项目</button></div>
            </>
          ) : (
            <div style={{ fontSize: 12, color: "var(--cv-dim)" }}>暂无已绑定文件夹的项目（可在左侧「项目」旁 + 号创建项目后再归档）。</div>
          )}
        </div>

        <div className="cv-export-row" style={{ flexDirection: "column", alignItems: "stretch" }}>
          <div style={{ fontWeight: 600, marginBottom: 4 }}>3. 存为工作台备忘录</div>
          <div style={{ color: "var(--cv-dim)", fontSize: 12, marginBottom: 6 }}>把标题、提示词、模型渠道与本地文件路径整理成备忘录，YoAi 的「工作台」原生工具随时能读到并接着改。</div>
          <div><button className="cv-btn" disabled={busy} onClick={() => onRun("memo", scope, projId)}>存入工作台备忘录</button></div>
        </div>

        {result && (
          <div style={{ marginTop: 12, padding: "10px 12px", borderRadius: 8, fontSize: 12, lineHeight: 1.6,
            background: result.ok ? "rgba(46,160,100,0.13)" : "rgba(220,60,60,0.13)",
            border: `1px solid ${result.ok ? "rgba(46,160,100,0.4)" : "rgba(220,60,60,0.4)"}` }}>
            <div style={{ wordBreak: "break-all" }}>{result.text}</div>
            {result.ok && result.revealPath && (
              <button className="cv-btn" style={{ marginTop: 6 }} onClick={() => onReveal(result.revealPath!)}>在文件管理器中打开</button>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
