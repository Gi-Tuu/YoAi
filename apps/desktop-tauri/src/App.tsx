import { usePagePulse, type PageId } from "./components/PagePulse";
import { FinalAnswer } from "./components/FinalAnswer";
import { OrbitScroll } from "./components/OrbitScroll";
import { WorkScene } from "./components/ChatDetails";
import { SettingsGear, SettingsPage } from "./components/SettingsPage";
import { UpdateBanner } from "./components/UpdateBanner";
import { useUpdater } from "./lib/useUpdater";
import { readAutoCheckUpdate, writeAutoCheckUpdate } from "./lib/updater";
import { prepareFlight } from "./lib/letterFlight";
import dayLogo from "./assets/yoai-day.png";
import nightLogo from "./assets/yoai-night.png";
import { Landscape } from "./components/Landscape";
/** YoAi 下一代桌面工作台（Tauri + React）。
 *  完整对齐旧 PySide6 端能力：会话管理（切换/新建/重命名/删除）、
 *  个人事实/长期目标/本轮记忆侧栏、错误可见（部分失败）、
 *  模型 chip、纸墨主题切换、通讯页、星球系页。
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { DragEvent as ReactDragEvent } from "react";
import { flushSync } from "react-dom";
import { ipc } from "./lib/ipc";
import { CONVERSATION_DRAG_MIME, hasDroppableText, readDroppedText } from "./lib/dropText";
import { useTaskStream, type RunState } from "./hooks/useTaskStream";
import { ProcessPanel, formatDuration } from "./components/ProcessPanel";
import { ComposerEditor, type ComposerEditorHandle } from "./components/ComposerEditor";
import { Markdown } from "./components/Markdown";
import { usePanelHost } from "./lib/panels";
import { ToolDock } from "./components/ToolDock";
import { ProjectPanel } from "./components/ProjectPanel";
import { Artifacts, Changes } from "./components/FileChanges";
import { shrinkWindow, restoreWindow } from "./lib/capsuleWindow";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { WindowControls } from "./components/WindowControls";
import { InkSun } from "./components/InkSun";
import { CommsPage } from "./components/CommsPage";
import { GalaxyPage } from "./components/GalaxyPage";
import { BoundaryPage } from "./components/BoundaryPage";
import { UsagePage } from "./components/UsagePage";
import { McpPage } from "./components/McpPage";
import { SkillPage } from "./components/SkillPage";
import { MetaPage } from "./components/MetaPage";
import { SchedulerPage } from "./components/SchedulerPage";
import { ModelConfigPage } from "./components/ModelConfigPage";
import { InterruptedBanner } from "./components/InterruptedBanner";
import { ModalConfirm, ModalInput } from "./components/Dialog";
import { MessageActions } from "./components/MessageActions";
import { SendStopControls } from "./components/SendStopControls";
import { matchSlashCommands } from "./lib/commands";
import { open as openFile, save as saveFile } from "@tauri-apps/plugin-dialog";
import type { AttachmentInfo, CheckpointItem, InterruptedTurn, RuntimeMsg, SnapshotMsg, ThinkingRecord, PermissionLevel } from "./types/ipc";

const newId = (p: string) => `${p}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;

const messageClock = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});

/** 左侧底栏的星点：分层抖动撒点，避免模运算排成一条斜线。 */
const HORIZON_STARS = (() => {
  let seed = 0x5eed1234;
  const next = () => ((seed = (seed * 1664525 + 1013904223) >>> 0) / 4294967296);
  const cols = 5, rows = 5;
  const cells: [number, number][] = [];
  for (let r = 0; r < rows; r++) for (let c = 0; c < cols; c++) cells.push([c, r]);
  for (let i = cells.length - 1; i > 0; i--) {
    const j = Math.floor(next() * (i + 1));
    [cells[i], cells[j]] = [cells[j]!, cells[i]!];
  }
  return cells.slice(0, 23).map(([c, r]) => ({
    left: `${((c + 0.08 + next() * 0.84) / cols * 100).toFixed(2)}%`,
    top: `${((0.03 + (r + 0.08 + next() * 0.84) / rows * 0.6) * 100).toFixed(2)}%`,
    animationDelay: `${(-next() * 42).toFixed(2)}s`,
  }));
})();

function SidebarClock() {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const tick = () => setNow(new Date());
    const timer = window.setInterval(tick, 1000);
    document.addEventListener("visibilitychange", tick);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", tick);
    };
  }, []);
  const time = now.toTimeString().slice(0, 8);
  return <time className="sidebar-clock" dateTime={time} title={now.toLocaleDateString("zh-CN")}>
    {time.slice(0, 5)}<small>{time.slice(5)}</small>
  </time>;
}

function MessageTime({ at }: { at?: string | number }) {
  if (at === undefined) return null;
  const date = new Date(at);
  if (!Number.isFinite(date.getTime())) return null;
  return <time className="run-time" dateTime={date.toISOString()}
               title={date.toLocaleString("zh-CN")}>{messageClock.format(date)}</time>;
}

function UserMessage({ text, at, idx, onCopy, onShare, onEdit, onRetract, onFeedback }: {
  text: string; at?: string | number; idx?: number;
  onCopy: (text: string) => void; onShare: (text: string) => void;
  onEdit?: (index: number, text: string) => void;
  onRetract?: (index: number) => void;
  onFeedback: (kind: string, text: string) => void;
}) {
  return <div className="user-turn">
    <MessageTime at={at} />
    <div className="user-msg">{text}</div>
    <MessageActions role="user" onCopy={() => onCopy(text)} onShare={() => onShare(text)}
      onEdit={onEdit ? () => onEdit(idx ?? -1, text) : undefined}
      onRetract={onRetract && idx !== undefined ? () => onRetract(idx) : undefined}
      onFeedback={(kind) => onFeedback(kind, text)} />
  </div>;
}

/** 旧端 _clean_final_text 已在 runtime 完成；这里只兜底空文本。 */
/** 从持久化记录里匹配本轮：优先按提问文本，再按完成时间取最接近的一条。 */
function findThinkingRecord(log: ThinkingRecord[] | undefined, input?: string, at?: string) {
  const needle = input?.trim();
  if (!needle || !log?.length) return undefined;
  const matches = log.filter(t => t.input && t.input.trim() === needle);
  if (!matches.length) return undefined;
  const target = at ? Date.parse(at) : NaN;
  if (Number.isFinite(target)) {
    let best = matches[matches.length - 1];
    let diff = Infinity;
    for (const row of matches) {
      const ts = Date.parse(row.at);
      if (!Number.isFinite(ts)) continue;
      const gap = Math.abs(ts - target);
      if (gap < diff) { diff = gap; best = row; }
    }
    return best;
  }
  return matches[matches.length - 1];
}

/** 历史消息：带可展开的 thinking 和用时（从 YoAi 侧持久化记录取回）。 */
function HistoryRun({ text, thinking, durationMs, at, idx, canRegenerate, onCopy, onShare, onRegenerate, onFeedback }: {
  text: string; thinking?: ThinkingRecord; durationMs?: number; at?: string; idx?: number; canRegenerate?: boolean;
  onCopy: (text: string) => void; onShare: (text: string) => void;
  onRegenerate: (index: number, text: string) => void;
  onFeedback: (kind: string, text: string) => void;
}) {
  const [open, setOpen] = useState(false);
  return (
    <article className="chat-run history-run">
      <header className="run-head"><span className="who">YoAi</span><MessageTime at={at} /></header>
      {(durationMs != null || thinking?.text?.trim()) && (
        <div className="history-think">
          <div className="process-head">
            {durationMs != null && (
              <span className="process-toggle">用时 {formatDuration(durationMs)} ›</span>
            )}
            {thinking?.text?.trim() && (
              <button type="button" className="think-link" onClick={() => setOpen((v) => !v)}>
                {open ? "▾ 收起思考过程" : `▸ 查看思考过程（${thinking.text.length} 字）`}
              </button>
            )}
          </div>
          {open && thinking?.text?.trim() && <div className="think-block">[思考] {thinking.text}</div>}
        </div>
      )}
      <div className="final-answer"><Markdown text={text} /></div>
      <MessageActions role="assistant" onCopy={() => onCopy(text)} onShare={() => onShare(text)}
        onRegenerate={idx === undefined || !canRegenerate ? undefined : () => onRegenerate(idx, text)}
        onFeedback={(kind) => onFeedback(kind, text)} />
    </article>
  );
}

function ChatRun({ run, revealing, finish, follow, canRegenerate, onApproval, onCopy, onShare, onRegenerate, onFeedback, onRevertChange }: {
  run: RunState; revealing: boolean; finish: () => void; follow: () => void; canRegenerate?: boolean; onApproval: (runId: string, allow: boolean) => void;
  onCopy: (text: string) => void; onShare: (text: string) => void;
  onRegenerate: (index: number, text: string) => void;
  onFeedback: (kind: string, text: string) => void;
  onRevertChange?: (changeId: string) => void;
}) {
  // 静默失败修复（对齐旧端 _task_had_error）：报错后的"完成"必须标出来
  const hadError = run.events.some((e) =>
    e.name === "error" || e.name === "permission_denied" || e.name === "budget_exceeded");
  const stateText = run.state === "done" && hadError ? "部分失败"
    : run.state === "queued" ? "排队中" : run.state;

  return (
    <article className="chat-run">
      <header className="run-head">
        <span className="who">YoAi</span>
        <span className="state" data-state={hadError && run.state === "done" ? "failed" : run.state}>
          {stateText}
        </span>
        <MessageTime at={run.endedAt ?? run.startedAt} />
        {run.evidenceRecorded && (
          <span className="evidence-mark" title={`本轮已计入证据（${run.evidenceId}）`}>证据✓</span>
        )}
      </header>

      {run.state === "queued"
        ? <div className="queued-wait">排队中，等上一条完成后自动发送</div>
        : <ProcessPanel key={run.runId} events={run.events} thinking={run.thinking}
                        live={run.endedAt == null && !run.finalText}
                        elapsed={run.endedAt == null ? undefined : run.endedAt - run.startedAt} />}

      {/* 产物（新建文件）与文件改动（+X/-Y，可开展行级 diff）*/}
      <Artifacts records={run.fileChanges.filter((c) => c.action === "create")}
                 onRevert={onRevertChange} />
      <Changes records={run.fileChanges.filter((c) => c.action === "patch" || c.action === "patch_text")}
               onRevert={onRevertChange} />

      {/* 错误必须进正文（旧端静默失败修复语义） */}
      {run.events.filter((e) => e.name === "error" || e.name === "permission_denied" || e.name === "budget_exceeded")
        .map((e) => (
          <div key={`err-${e.seq}`} className="run-error">
            ⚠️ {String(e.data.error ?? e.data.reason ?? e.data.message ?? "执行出错")}
          </div>
        ))}

      {/* 多模型编排：自动故障转移时在对话里直接给出提示 */}
      {run.events.filter((e) => e.name === "model_failover").map((e) => {
        const d = e.data;
        const role = String(d.role_label ?? "主对话");
        const from = String(d.from_name ?? d.from_id ?? "主供应商");
        const to = String(d.to_name ?? d.to_id ?? "备用供应商");
        const reason = String(d.reason ?? d.status ?? "");
        return (
          <div key={`failover-${e.seq}`} className="run-failover" role="status">
            ↪ {role}：{from} 调用失败，已自动切到 {to}{reason ? `（${reason}）` : ""}
          </div>
        );
      })}

      {run.finalText && <FinalAnswer text={run.finalText} revealing={revealing} finish={finish} follow={follow} />}
      {!revealing && run.finalText && (
        <MessageActions role="assistant" onCopy={() => onCopy(run.finalText)}
          onShare={() => onShare(run.finalText)}
          onRegenerate={canRegenerate ? () => onRegenerate(-1, run.input) : undefined}
          onFeedback={(kind) => onFeedback(kind, run.input)} />
      )}

      {run.approval && (
        <div className="approval-box">
          <p>{run.approval.question} <code>{run.approval.tool}</code></p>
          {run.approval.detail && <pre className="approval-detail">{run.approval.detail}</pre>}
          <div>
            <button onClick={() => onApproval(run.runId, true)}>允许执行</button>
            <button onClick={() => onApproval(run.runId, false)}>拒绝</button>
          </div>
        </div>
      )}
    </article>
  );
}

function useTheme() {
  const [theme, setTheme] = useState<"light" | "dark">(
    () => (localStorage.getItem("yoai-theme") as "light" | "dark") || "light");
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);
  const applyTheme = useCallback((next: "light" | "dark") => {
    document.documentElement.dataset.theme = next;
    localStorage.setItem("yoai-theme", next);
    setTheme(next);
  }, []);
  return [theme, applyTheme] as const;
}


/** 目录页：功能按「卷」归档，新功能进卷内，不再往侧栏加一条。 */
const VOLUMES: { id: string; name: string; items: { id: PageId; label: string; hint: string }[] }[] = [
  { id: "gao", name: "会话与任务", items: [
    { id: "chat", label: "对话", hint: "我的对话" },
    { id: "usage", label: "用量", hint: "运行观察与成本" },
  ] },
  { id: "ji", name: "记忆与进化", items: [
    { id: "galaxy", label: "星球", hint: "进化谱系" },
    { id: "meta", label: "元策略", hint: "元策略" },
    { id: "boundary", label: "边界", hint: "能力边界看板" },
  ] },
  { id: "qi", name: "工具与模型", items: [
    { id: "mcp", label: "MCP", hint: "MCP 扩展" },
    { id: "skill", label: "技能", hint: "技能包" },
    { id: "model", label: "模型", hint: "模型配置" },
  ] },
  { id: "xu", name: "自动化与通讯", items: [
    { id: "schedule", label: "定时", hint: "定时任务" },
    { id: "comms", label: "通讯", hint: "通讯" },
  ] },
];

/** 默认只展开「卷一」，其余折叠成一行索引（条目仍在、仍可点）。 */
const DEFAULT_FOLD: Record<string, boolean> = { ji: true, qi: true, xu: true };

function useFold() {
  const [folded, setFolded] = useState<Record<string, boolean>>(() => {
    try {
      const saved = JSON.parse(localStorage.getItem("yoai-toc-fold") ?? "null");
      if (saved && typeof saved === "object") return saved as Record<string, boolean>;
    } catch { /* 坏值回落默认 */ }
    return DEFAULT_FOLD;
  });
  useEffect(() => { localStorage.setItem("yoai-toc-fold", JSON.stringify(folded)); }, [folded]);
  const toggle = useCallback((id: string) => setFolded((prev) => ({ ...prev, [id]: !prev[id] })), []);
  return [folded, toggle] as const;
}

interface QueuedMessage {
  id: string;
  text: string;
  payload: string;
}

export default function App() {
  const [msgs, setMsgs] = useState<RuntimeMsg[]>([]);
  const [revealId, setRevealId] = useState("");
  const [motion] = useState(() => localStorage.getItem("yoai-chat-motion") !== "off");
  const [input, setInput] = useState("");
  const [pending, setPending] = useState<QueuedMessage[]>([]);
  const [queueBurst, setQueueBurst] = useState(0);
  const [editingQueuedId, setEditingQueuedId] = useState<string | null>(null);
  const [editingQueuedText, setEditingQueuedText] = useState("");
  const attachmentsRef = useRef<AttachmentInfo[]>([]);
  const [composerDropActive, setComposerDropActive] = useState(false);
  const [ready, setReady] = useState(false);
  const updater = useUpdater();
  const autoUpdateCheckedRef = useRef(false);
  const [autoCheckUpdate, setAutoCheckUpdate] = useState(readAutoCheckUpdate);
  const [err, setErr] = useState("");
  const [toast, setToast] = useState("");   // 成功类提示：输入区上方 2.5s 自动消失，不占 error-bar
  const [showJumpBottom, setShowJumpBottom] = useState(false);
  const [navFlags, setNavFlags] = useState({ weak: 0, schedulerOff: false });   // 导航徽标：薄弱边界数 / 定时是否被关闭
  const [floating, setFloating] = useState(false);
  const savedWindow = useRef<Awaited<ReturnType<typeof shrinkWindow>> | null>(null);
  const changingWindow = useRef(false);
  const [page, setPage] = useState<PageId>("chat");
  const [settingsOpen, setSettingsOpen] = useState(false);
  const { begin: pulse, layer: pulseLayer } = usePagePulse();
  const [folded, toggleFold] = useFold();
  const [snap, setSnap] = useState<SnapshotMsg | null>(null);
  const [interrupted, setInterrupted] = useState<InterruptedTurn[]>([]);   // S5-2 上次被打断的轮次
  const [checkpoints, setCheckpoints] = useState<CheckpointItem[]>([]);   // 失败/超时断点，可继续执行
  const [permission, setPermission] = useState<{
    level: PermissionLevel; description: string; defaultLevel: PermissionLevel;
  }>({ level: "smart", description: "", defaultLevel: "smart" });
  const [modelMenuOpen, setModelMenuOpen] = useState(false);
  const [commandPulse, setCommandPulse] = useState(0);
  const [commandTabPulling, setCommandTabPulling] = useState(false);
  const commandPullTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [sessionsOpen, setSessionsOpen] = useState(false);
  const [dialog, setDialog] = useState<
    | { kind: "rename"; sessionId: string; initial: string }
    | { kind: "delete"; sessionId: string; name: string }
    | { kind: "edit"; index: number; initial: string }
    | null
  >(null);
  const [theme, applyTheme] = useTheme();
  const themeTransitioningRef = useRef(false);
  const toggleThemeFromSun = useCallback((origin: { x: number; y: number }) => {
    if (themeTransitioningRef.current) return;
    const next = theme === "light" ? "dark" : "light";
    const root = document.documentElement;
    root.style.setProperty("--theme-origin-x", `${origin.x}px`);
    root.style.setProperty("--theme-origin-y", `${origin.y}px`);
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    const switchNow = () => {
      flushSync(() => applyTheme(next));
    };
    type ViewTransitionDoc = Document & {
      startViewTransition?: (callback: () => void) => { finished: Promise<void> };
    };
    const doc = document as ViewTransitionDoc;
    if (reduce || typeof doc.startViewTransition !== "function") {
      switchNow();
      return;
    }
    try {
      themeTransitioningRef.current = true;
      const transition = doc.startViewTransition(switchNow);
      void transition.finished.finally(() => { themeTransitioningRef.current = false; });
    } catch {
      themeTransitioningRef.current = false;
      switchNow();
    }
  }, [theme, applyTheme]);
  const { runs, activeRunId, beginRun, clearApproval, resetRuns } = useTaskStream(msgs);
  const runList = useMemo(() => [...runs.values()], [runs]);
  const runningRun = runList.find((run) => run.state === "running");
  const active = runningRun ?? runs.get(activeRunId);
  const busy = !!runningRun;
  // 定稿揭字动画也是“仍在回复”的一部分：队列必须等它播完再发，
  // 否则 startTurn 会清掉 revealId，让上一条回复瞬间整段结算。
  const working = busy || !!revealId || runList.some((run) => run.state === "queued");
  // 快照增量消费 + 会话切换检测
  const procRef = useRef(0);
  const currentIdRef = useRef("");
  const chatScrollRef = useRef<HTMLDivElement | null>(null);
  const contextBarRef = useRef<HTMLButtonElement>(null);
  const composerRef = useRef<ComposerEditorHandle | null>(null);
  const commandMatches = matchSlashCommands(input);
  const stickBottomRef = useRef(true);   // 用户是否在底部（主动上滚则暂停自动跟随）
  // 每个会话离开时的滚动位置：切回会话/从别的页面回到对话时原样恢复
  const scrollMemoryRef = useRef<Record<string, { top: number; atBottom: boolean }>>({});

  // 内联附件：以编辑器 DOM 中的胶囊为准；删掉胶囊时同步移除 runtime 附件。
  const onComposerChange = useCallback((text: string, activeAttachmentIds: string[]) => {
    setInput(text);
    const active = new Set(activeAttachmentIds);
    const prev = attachmentsRef.current;
    const removed = prev.filter((a) => !active.has(a.id));
    if (removed.length === 0) return;
    attachmentsRef.current = prev.filter((a) => active.has(a.id));
    for (const a of removed) {
      void ipc.removeAttachment(a.id).catch((e) => setErr(String(e)));
    }
  }, []);

  // 滚动跟随：内容变化/切会话/发消息时滚底；用户主动上滚时不打扰
  const saveChatScroll = useCallback((sessionId = currentIdRef.current) => {
    const el = chatScrollRef.current;
    if (!el || !sessionId) return;
    scrollMemoryRef.current[sessionId] = { top: el.scrollTop, atBottom: stickBottomRef.current };
  }, []);
  const scrollToBottom = useCallback((force = false) => {
    const el = chatScrollRef.current;
    if (!el || (!force && !stickBottomRef.current)) return;
    el.scrollTop = el.scrollHeight;
    stickBottomRef.current = true;
    setShowJumpBottom(false);
    saveChatScroll();
  }, [saveChatScroll]);
  const restoreChatScroll = useCallback(() => {
    const el = chatScrollRef.current;
    if (!el) return;
    const saved = scrollMemoryRef.current[currentIdRef.current];
    if (!saved || saved.atBottom) {
      el.scrollTop = el.scrollHeight;
      stickBottomRef.current = true;
    } else {
      el.scrollTop = saved.top;
      stickBottomRef.current = false;
    }
    setShowJumpBottom(el.scrollHeight - el.scrollTop - el.clientHeight > 80);
  }, []);
  const finishReveal = useCallback(() => {
    setRevealId("");
    requestAnimationFrame(() => scrollToBottom());
  }, [scrollToBottom]);
  useEffect(() => {
    if (!motion || page !== "chat" || floating) setRevealId("");
  }, [motion, page, floating, revealId]);
  const onChatScroll = useCallback(() => {
    const el = chatScrollRef.current;
    if (!el) return;
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
    stickBottomRef.current = distance < 2;
    setShowJumpBottom(distance > 80);
    saveChatScroll();
  }, [saveChatScroll]);

  useEffect(() => {
    const off = ipc.onMessage((m) => {
      if (m.type === "final" && m.text) setRevealId(m.run_id);
      setMsgs((prev) => [...prev, m]);
      if (m.type === "ready") {
        setReady(true);
        // 导航徽标：握手后拉一次边界与定时状态，之后随 runtime 推送更新
        void ipc.getBoundary().catch(() => {});
        void ipc.getScheduleState().catch(() => {});
      }
      if (m.type === "boundary.state") {
        setNavFlags((prev) => ({ ...prev, weak: m.report.rows.filter((r) => r.status === "weak").length }));
      }
      if (m.type === "schedule.state") {
        setNavFlags((prev) => ({ ...prev, schedulerOff: m.enabled === false }));
      }
      if (m.type === "error" && (m.stage === "startup" || (m.stage === "protocol" && !m.run_id))) setErr(m.message);
      if (m.type === "attachment.ready") {
        attachmentsRef.current = [...attachmentsRef.current, m.attachment];
        composerRef.current?.insertAttachment(m.attachment);
      }
      if (m.type === "message.updated") {
        setToast(m.kind === "retract" ? "已撤回该提问及其回答" :
          m.kind === "edit" ? "已按编辑内容重新生成" : "已重新生成回答");
      }
      if (m.type === "share.exported") {
        setToast(`已导出到 ${m.path}`);
      }
      if (m.type === "error" && ["file", "message", "share", "browser", "project"].includes(m.stage)) {
        setErr(m.message);
      }
      if (m.type === "permission.state") {
        setPermission(prev => ({
          level: m.level,
          description: m.description,
          defaultLevel: m.default_level ?? prev.defaultLevel,
        }));
      }
      if (m.type === "task.interrupted") setInterrupted(m.items);
      if (m.type === "task.checkpoints") setCheckpoints(m.items);
    });
    void ipc.connect().catch((e) => setErr(String(e)));
    return () => { off(); void ipc.shutdown().catch(() => {}); };
  }, []);

  // 启动后静默检查一次更新；发现新版只弹横幅，不打断正在做的事
  useEffect(() => {
    if (!ready || !autoCheckUpdate || autoUpdateCheckedRef.current) return;
    if (typeof window === "undefined" || !("__TAURI_INTERNALS__" in window)) return;
    autoUpdateCheckedRef.current = true;
    const timer = setTimeout(() => { void updater.checkForUpdates({ silent: true }); }, 2500);
    return () => clearTimeout(timer);
  }, [ready, autoCheckUpdate, updater.checkForUpdates]);

  // 指令页签：点击时像从书页里抽出来一样轻微上提，并触发指令面板从左向右展开
  const openCommandPalette = useCallback(() => {
    setCommandPulse((n) => n + 1);
    setCommandTabPulling(true);
    if (commandPullTimerRef.current) clearTimeout(commandPullTimerRef.current);
    commandPullTimerRef.current = setTimeout(() => setCommandTabPulling(false), 360);
    composerRef.current?.setTextAndFocus("/");
  }, []);
  useEffect(() => () => {
    if (commandPullTimerRef.current) clearTimeout(commandPullTimerRef.current);
  }, []);

  // 模型选择浮层：点外部或 Esc 收起
  useEffect(() => {
    if (!modelMenuOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (!contextBarRef.current?.parentElement?.contains(event.target as Node)) setModelMenuOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setModelMenuOpen(false);
        contextBarRef.current?.focus();
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [modelMenuOpen]);

  // 成功类提示 2.5s 自动消失（已复制 / 已导出 / 已撤回 / 已重新生成）
  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => setToast(""), 2500);
    return () => clearTimeout(timer);
  }, [toast]);

  // snapshot：更新会话/侧栏数据；current_id 变化时清空 run 视图
  useEffect(() => {
    if (msgs.length < procRef.current) procRef.current = 0;
    const batch = msgs.slice(procRef.current);
    procRef.current = msgs.length;
    for (const m of batch) {
      if (m.type !== "snapshot") continue;
      if (m.current_id !== currentIdRef.current) {
        if (currentIdRef.current) {
          saveChatScroll(currentIdRef.current);
          setRevealId("");
          resetRuns();
          setPending([]);
          setEditingQueuedId(null);
          setEditingQueuedText("");
        }
        currentIdRef.current = m.current_id;
        // 位置由 layout effect 在 DOM 更新后恢复（底部或上次离开时的位置）
      }
      setSnap(m);
      requestAnimationFrame(() => scrollToBottom());
    }
  }, [msgs, resetRuns, saveChatScroll, scrollToBottom]);

  // 切换会话 / 从其他页面或胶囊模式回到对话：DOM 提交后立刻恢复该会话的滚动位置
  useLayoutEffect(() => {
    if (page !== "chat" || floating || !currentIdRef.current) return;
    restoreChatScroll();
  }, [page, floating, snap?.current_id, restoreChatScroll]);

  const startTurn = useCallback((value: string, animate = true) => {
    setRevealId("");
    const fly = animate && motion ? prepareFlight() : undefined;
    const taskId = newId("t"); const runId = newId("r");
    beginRun(taskId, runId, value);
    setMsgs([]);   // 事件数组有界：新一轮从零开始（run 视图保留，历史由 snapshot 承担）
    stickBottomRef.current = true;
    requestAnimationFrame(() => {
      scrollToBottom(true);
      const target = chatScrollRef.current?.querySelector<HTMLElement>(`[data-turn="${runId}"] .user-msg`);
      if (target) fly?.(target);
    });
    return ipc.startTask(taskId, runId, value).catch(error => {
      setErr(String(error));
      setMsgs(prev => [...prev, { v: 1, type: "status", task_id: taskId, run_id: runId,
        seq: -1, state: "failed", detail: String(error) }]);
    });
  }, [beginRun, scrollToBottom, motion]);

  const send = useCallback(() => {
    const text = input.trim();
    if (!text || !ready) return;
    // 斜杠指令走纯文本通道：不拼附件块，runtime 直接执行
    const slash = text.startsWith("/");
    const attachmentBlock = slash ? "" : attachmentsRef.current.map((a) =>
      `[附件：${a.name}]\n${a.content.trim() || "(二进制附件，已登记到本地，内容未抽取)"}`
    ).join("\n\n");
    const payload = !slash && attachmentBlock ? `${text}\n\n${attachmentBlock}` : text;
    if (working) {
      setPending(prev => [...prev, { id: newId("q"), text, payload }]);
      if (busy) setQueueBurst(n => n + 1);
    } else {
      void startTurn(payload, true);
    }
    composerRef.current?.clear();
    attachmentsRef.current = [];
    setInput("");
  }, [input, ready, working, busy, startTurn]);

  // 当前轮次结束后，自动把页签队列里的第一条真正发出去
  useEffect(() => {
    if (working || pending.length === 0) return;
    const next = pending[0]!;
    setPending(prev => prev.filter(item => item.id !== next.id));
    if (editingQueuedId === next.id) {
      setEditingQueuedId(null);
      setEditingQueuedText("");
    }
    void startTurn(next.payload, false);
  }, [working, pending, editingQueuedId, startTurn]);

  const removeQueued = useCallback((id: string) => {
    setPending(prev => prev.filter(item => item.id !== id));
    if (editingQueuedId === id) {
      setEditingQueuedId(null);
      setEditingQueuedText("");
    }
  }, [editingQueuedId]);

  const beginEditQueued = useCallback((item: QueuedMessage) => {
    setEditingQueuedId(item.id);
    setEditingQueuedText(item.text);
  }, []);

  const commitEditQueued = useCallback((id: string) => {
    const nextText = editingQueuedText.trim();
    if (nextText) {
      setPending(prev => prev.map(item => item.id === id
        ? { ...item, text: nextText, payload: nextText } : item));
    }
    setEditingQueuedId(null);
    setEditingQueuedText("");
  }, [editingQueuedText]);

  const sendQueuedNow = useCallback((id: string) => {
    const item = pending.find(q => q.id === id);
    if (!item) return;
    setPending(prev => prev.filter(q => q.id !== id));
    if (editingQueuedId === id) {
      setEditingQueuedId(null);
      setEditingQueuedText("");
    }
    const previous = runningRun;
    void startTurn(item.payload, false).then(() => {
      if (previous) {
        return ipc.cancelTask(previous.taskId, previous.runId).catch(e => setErr(String(e)));
      }
    });
  }, [pending, editingQueuedId, runningRun, startTurn]);

  // 对话文本拖拽：选中文字后拖到输入区，插入到光标处（无光标时接在末尾）
  const onChatDragStart = useCallback((e: ReactDragEvent<HTMLDivElement>) => {
    const selected = window.getSelection()?.toString() ?? "";
    if (!selected.trim()) return;
    e.dataTransfer.effectAllowed = "copy";
    e.dataTransfer.setData(CONVERSATION_DRAG_MIME, selected);
    e.dataTransfer.setData("text/plain", selected);
  }, []);

  const insertComposerText = useCallback((text: string) => {
    composerRef.current?.insertText(text);
  }, []);

  const onComposerDragOver = useCallback((e: ReactDragEvent<HTMLDivElement>) => {
    if (!hasDroppableText(e.dataTransfer)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
    setComposerDropActive(true);
  }, []);

  const onComposerDragLeave = useCallback((e: ReactDragEvent<HTMLDivElement>) => {
    if (e.currentTarget.contains(e.relatedTarget as Node | null)) return;
    setComposerDropActive(false);
  }, []);

  const onComposerDrop = useCallback((e: ReactDragEvent<HTMLDivElement>) => {
    if (!hasDroppableText(e.dataTransfer)) return;
    e.preventDefault();
    setComposerDropActive(false);
    const dropped = readDroppedText(e.dataTransfer);
    if (!dropped.trim()) return;
    insertComposerText(dropped);
  }, [insertComposerText]);

  // S5-2：被打断的轮次用同样的输入重新发送（Core 没有断点续跑，不假装从中间继续）
  const resendInterrupted = useCallback((item: InterruptedTurn) => {
    if (!ready) return;
    void ipc.dismissInterrupted(item.run_id).catch((e) => setErr(String(e)));
    const taskId = newId("t"); const runId = newId("r");
    beginRun(taskId, runId, item.input);
    setMsgs([]);
    stickBottomRef.current = true;
    requestAnimationFrame(() => scrollToBottom(true));
    void ipc.startTask(taskId, runId, item.input).catch((e) => setErr(String(e)));
  }, [ready, beginRun, scrollToBottom]);

  const resumeCheckpoint = useCallback((cp: CheckpointItem) => {
    if (!ready) return;
    const taskId = newId("t"); const runId = newId("r");
    beginRun(taskId, runId, `继续执行：${cp.input_preview}`);
    setMsgs([]);
    stickBottomRef.current = true;
    requestAnimationFrame(() => scrollToBottom(true));
    void ipc.resumeCheckpoint(taskId, runId, cp.run_id).catch((e) => setErr(String(e)));
  }, [ready, beginRun, scrollToBottom]);

  useEffect(() => {
    const frame = requestAnimationFrame(() => scrollToBottom());
    return () => cancelAnimationFrame(frame);
  }, [activeRunId, active?.state, active?.events.length, active?.finalText, scrollToBottom]);

  const cancel = useCallback(() => {
    const run = runs.get(activeRunId);
    if (run) void ipc.cancelTask(run.taskId, run.runId).catch((e) => setErr(String(e)));
  }, [runs, activeRunId]);

  // 终端面板的命令走普通任务链：shell_run 仍由权限档位决定是否弹审批，
  // 终端方格本身不绕过安全机制，只负责提交与展示结果。
  const runTerminalCommand = useCallback((input: string, runId = newId("r")) => {
    const taskId = newId("t");
    beginRun(taskId, runId, input);
    stickBottomRef.current = true;
    void ipc.startTask(taskId, runId, input).catch((e) => setErr(String(e)));
    return runId;
  }, [beginRun]);

  // ---- 消息常规操作：复制 / 分享 / 附件 / 撤回 / 编辑 / 重新生成 ----
  // RSI R0：用户动作只作为反馈信号落盘，不触发任何自动进化
  const recordFeedback = useCallback((kind: string, text: string) => {
    void ipc.recordFeedback(kind, text, "").catch((e) => setErr(String(e)));
  }, []);

  const copyText = useCallback(async (text: string) => {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const area = document.createElement("textarea");
        area.value = text; document.body.appendChild(area); area.select();
        document.execCommand("copy"); area.remove();
      }
      setToast("已复制到剪贴板");
    } catch (e) { setErr(`复制失败：${String(e)}`); }
  }, []);

  const exportText = useCallback(async (text: string, count: number, defaultName: string) => {
    try {
      const picked = await saveFile({
        defaultPath: defaultName,
        filters: [{ name: "Markdown", extensions: ["md"] }, { name: "HTML", extensions: ["html"] }],
      });
      if (!picked) return;
      const path = String(picked);
      const payload = path.toLowerCase().endsWith(".html")
        ? `<!doctype html><meta charset="utf-8"><title>YoAi 分享</title><pre>${text
            .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")}</pre>`
        : text;
      await ipc.shareExport(path, payload, count);
    } catch (e) { setErr(`导出失败：${String(e)}`); }
  }, []);

  const shareSingle = useCallback((text: string) => {
    void exportText(`# YoAi 消息\n\n${text}`, 1, "yoai-message.md");
  }, [exportText]);
  const shareConversation = useCallback(() => {
    const lines = (snap?.history ?? []).map((h) =>
      `**${h.role === "user" ? "我" : "YoAi"}**：\n\n${h.text}`);
    void exportText(lines.join("\n\n---\n\n"), lines.length, "yoai-conversation.md");
  }, [snap, exportText]);

  const pickAttachment = useCallback(async () => {
    try {
      const picked = await openFile({
        multiple: true, title: "选择附件",
        filters: [{ name: "常用文件", extensions: ["txt", "md", "py", "js", "ts", "json", "csv", "html", "css", "yml", "yaml", "toml", "log", "pdf", "png", "jpg", "jpeg", "gif"] }],
      });
      const paths = Array.isArray(picked) ? picked : picked ? [picked] : [];
      for (const path of paths) {
        if (typeof path === "string") await ipc.prepareAttachment(path);
      }
    } catch (e) { setErr(`添加附件失败：${String(e)}`); }
  }, []);

  const startEdit = useCallback((index: number, initial: string) => {
    setDialog({ kind: "edit", index, initial });
  }, []);

  const retract = useCallback((index: number) => {
    void ipc.retractMessage(index).catch((e) => setErr(String(e)));
  }, []);

  const regenerate = useCallback((index: number, input: string) => {
    const taskId = newId("t"); const runId = newId("r");
    beginRun(taskId, runId, input);
    void ipc.regenerate(index, input, taskId, runId).catch((e) => setErr(String(e)));
  }, [beginRun]);

  const usage = snap?.context_usage;
  const used = usage ? Math.min(usage.limit, usage.used + Array.from(input).length) : 0;
  const percent = usage ? Math.round(100 * used / usage.limit) : 0;
  const ctxBudget = snap?.context_budget;
  const budgetNote = ctxBudget?.window_tokens
    ? ` · 模型窗口 ${ctxBudget.window_tokens.toLocaleString()} tokens，压缩预算 ${(ctxBudget.budget_tokens ?? 0).toLocaleString()}（${ctxBudget.source ?? "default"}）`
    : "";
  const contextLabel = usage
    ? `历史与草稿约 ${used.toLocaleString()} / ${usage.limit.toLocaleString()} 字符（${percent}%）${budgetNote}`
    : (ready ? "正在读取上下文" : "未连接，暂无上下文数据");
  const agentMode = snap?.agent_mode ?? "normal";
  const agentModes = snap?.agent_modes ?? [
    { id: "normal" as const, label: "普通", desc: "按当前权限档位直接执行任务" },
    { id: "plan" as const, label: "Plan", desc: "只读调研并产出可执行计划" },
    { id: "goal" as const, label: "Goal", desc: "目标驱动持续执行直到验收" },
  ];
  const currentModeInfo = agentModes.find((m) => m.id === agentMode) ?? agentModes[0];
  const errIsRaw = /TypeError|transformCallback|__TAURI|Cannot read/i.test(err);
  const friendlyErr = errIsRaw ? "本地服务未连接，应用可能尚未完全启动，请稍候或重启应用。" : err;
  const modelOptions = snap?.model_options ?? [];
  const currentModelLabel = modelOptions.find(m => m.id === snap?.model_id)?.label ?? snap?.model ?? "";
  // 没配真实网关时 runtime 会静默降级到 DemoModel —— 必须让用户看见，别误以为是真 AI。
  // model_id 缺失时（旧版本 runtime）若只有 demo 选项，同样提示。
  const offlineDemo = ready && (
    snap?.model_id === "demo" ||
    (!snap?.model_id && modelOptions.length > 0 && modelOptions.every((m) => m.id === "demo"))
  );
  const history = useMemo(() => {
    const live = new Set(runList.map(r => r.historyIndex).filter(i => i !== undefined));
    let represented = false;
    return (snap?.history ?? []).filter(row => {
      if (row.role === "user") represented = row.idx !== undefined && live.has(row.idx);
      return !represented;
    });
  }, [runList, snap]);
  const lastUser = [...history].reverse().find(row => row.role === "user");
  const lastAssistantIdx = history.reduce((acc, row, i) => (row.role === "assistant" ? i : acc), -1);
  const sessions = snap?.sessions ?? [];
  const projectName = (id?: string) => snap?.projects?.find(p => p.id === id)?.name;
  const currentProject = projectName(sessions.find(s => s.id === snap?.current_id)?.project_id);

  const navigate = (next: PageId, source?: HTMLElement) => {
    if (page === "chat" && next !== "chat") saveChatScroll();
    if (page !== next) pulse(next, source);
    setPage(next);
  };
  const enterSession = (id: string, source?: HTMLElement, request = () => ipc.switchSession(id)) => {
    setSessionsOpen(false);
    if (id === snap?.current_id) { navigate("chat", source); return; }
    const abort = pulse("chat", source?.isConnected ? source : undefined, id, snap?.current_id);
    setPage("chat");
    void request().catch(error => { abort(); setErr(String(error)); });
  };

  const sessionLabel = useCallback((s: { name: string; created_at?: string }) => {
    if (!s.created_at) return s.name;
    const d = new Date(s.created_at);
    if (Number.isNaN(d.getTime())) return s.name;
    return `${s.name} · ${String(d.getMonth() + 1).padStart(2, "0")}月${String(d.getDate()).padStart(2, "0")}日 ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  }, []);

  const setCapsuleMode = useCallback(async (enabled: boolean) => {
    if (changingWindow.current) return;
    changingWindow.current = true;
    try {
      setErr("");
      if (enabled) {
        savedWindow.current = await shrinkWindow();
      } else if (savedWindow.current) {
        await restoreWindow(savedWindow.current);
        savedWindow.current = null;
      }
      if (enabled) saveChatScroll();
      setFloating(enabled);
    } catch (error) {
      setErr(`窗口切换失败：${String(error)}`);
    } finally {
      changingWindow.current = false;
    }
  }, [saveChatScroll]);

  usePanelHost({snap,ready,theme,runs,run:runTerminalCommand,clear:clearApproval,error:setErr,
    returned:()=>{ setPage("chat"); if(floating) void setCapsuleMode(false); }});
  const awaitingApproval = runList.some((run) => run.approval);
  useEffect(() => {
    if (floating && awaitingApproval) void setCapsuleMode(false);
  }, [awaitingApproval, floating, setCapsuleMode]);

  if (floating) {
    const labels = { running: "执行中", done: "已完成", failed: "执行失败", cancelled: "已取消" };
    const state = active?.state ?? "idle";
    const label = state in labels ? labels[state as keyof typeof labels] : "待命";
    return (
      <div className="capsule" title={err || undefined}>
        <div className="capsule-handle" title="拖动悬浮窗口" aria-hidden="true"
             onMouseDown={(event) => {
               if (event.button === 0) void getCurrentWindow().startDragging().catch((error) => setErr(String(error)));
             }}>⠿</div>
        <button className="capsule-expand" onClick={() => void setCapsuleMode(false)}
                title="恢复主窗口" aria-label="恢复主窗口">
          <span className="capsule-dot" data-state={state} />
          <span>{err ? "恢复失败，点击重试" : `YoAi · ${label}`}</span>
          {active && !err && <span className="capsule-steps">{active.events.length} 步</span>}
        </button>
      </div>
    );
  }

  return (
    <div className="app-shell">
      <nav className="toc" aria-label="目录">
        <div className="toc-masthead">
          <Landscape dark={theme === "dark"} />
          <img className="brand-mark" src={theme === "dark" ? nightLogo : dayLogo}
               width="48" height="48" alt="YoAi" draggable={false} />
          <SidebarClock />
        </div>

        <div className="toc-body">
          {VOLUMES.map((vol) => {
            const isFolded = !!folded[vol.id];
            return (
              <section key={vol.id} className={`toc-vol ${isFolded ? "is-folded" : ""}`}>
                <button type="button" className="toc-vol-head" aria-expanded={!isFolded}
                        onClick={() => toggleFold(vol.id)}>
                  <span className="vol-mark" aria-hidden="true">{isFolded ? "▸" : "▾"}</span>
                  <span className="vol-name">{vol.name}</span>
                </button>
                <div className="toc-items">
                  {vol.items.map((item) => {
                    const active = page === item.id;
                    const dot = item.id === "boundary" && navFlags.weak > 0
                      ? <span className="dot" aria-hidden="true" />
                      : item.id === "schedule" && navFlags.schedulerOff
                        ? <span className="dot warn" aria-hidden="true" />
                        : item.id === "model" && offlineDemo
                          ? <span className="dot warn" aria-hidden="true" />
                          : null;
                    const tip = item.id === "boundary" && navFlags.weak > 0
                      ? `${item.hint} · ${navFlags.weak} 项薄弱`
                      : item.id === "schedule" && navFlags.schedulerOff
                        ? `${item.hint} · 已被 YOAI_SCHEDULER=0 关闭`
                        : item.id === "model" && offlineDemo
                          ? `${item.hint} · 当前是离线演示模式`
                          : item.hint;
                    const entry = (
                      <button type="button" className="toc-entry" data-page={item.id} title={tip}
                              aria-current={active ? "page" : undefined}
                              onClick={e => navigate(item.id, e.currentTarget)}>
                        <span className="entry-name">{item.label}</span>
                        {dot}
                      </button>
                    );
                    if (item.id !== "chat") return <div key={item.id}>{entry}</div>;
                    return (
                      <div key={item.id} className="session-nav"
                           onPointerEnter={(event) => { if (event.pointerType !== "touch") setSessionsOpen(true); }}
                           onPointerLeave={(event) => { if (event.pointerType !== "touch") setSessionsOpen(false); }}
                           onBlur={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) setSessionsOpen(false); }}
                           onKeyDown={(event) => {
                             if (event.key === "Escape" && sessionsOpen) {
                               event.currentTarget.querySelector("button")?.focus();
                               setSessionsOpen(false);
                             }
                           }}>
                        <button type="button" className="toc-entry" data-page="chat" title={currentProject ? `当前项目：${currentProject}` : "我的对话"}
                                aria-current={active ? "page" : undefined}
                                aria-expanded={sessionsOpen} aria-controls="session-list-panel"
                                onClick={e => { navigate("chat", e.currentTarget); setSessionsOpen(true); }}>
                          <span className="entry-name">对话</span>
                          {currentProject && <small className="nav-project">项目 · {currentProject}</small>}
                        </button>
                        {sessionsOpen && (
                          <section id="session-list-panel" className="session-flyout" aria-label="会话">
                            <ProjectPanel projects={snap?.projects ?? []} sessions={sessions}
                              currentSessionId={snap?.current_id ?? ""} ready={ready} busy={busy}
                              onError={setErr} onNew={(source, request) => enterSession("new", source, request)}
                              renderSession={session => (
                                <li key={session.id}>
                                  <button className="session-pick" title={sessionLabel(session)}
                                          aria-current={session.id === snap?.current_id ? "true" : undefined}
                                          disabled={busy} onClick={e => enterSession(session.id, e.currentTarget)}>
                                    <span>{session.name}</span>
                                    {session.created_at && <small>{sessionLabel(session).slice(session.name.length + 3)}</small>}
                                  </button>
                                  <button className="session-icon ghost" title="重命名"
                                          aria-label={`重命名 ${session.name}`} disabled={busy} onClick={() => {
                                            setSessionsOpen(false);
                                            setDialog({ kind: "rename", sessionId: session.id, initial: session.name });
                                          }}>✎</button>
                                  <button className="session-icon ghost" title="删除"
                                          aria-label={`删除 ${session.name}`} disabled={busy} onClick={() => {
                                            setSessionsOpen(false);
                                            setDialog({ kind: "delete", sessionId: session.id, name: session.name });
                                          }}>🗑︎</button>
                                </li>
                              )} />
                          </section>
                        )}
                      </div>
                    );
                  })}
                </div>
              </section>
            );
          })}
        </div>

        <SettingsGear onClick={() => setSettingsOpen(true)} />
        <div className="toc-colophon">
          <div aria-hidden="true" className={theme === "dark" ? "horizon-stars" : "horizon-clouds"}>
            {theme === "dark"
              ? HORIZON_STARS.map((star, i) =>
                  <i key={i} style={{ left: star.left, top: star.top, animationDelay: star.animationDelay }} />)
              : Array.from({ length: 3 }, (_, i) =>
                  <i key={i} style={{ left: (i * 37 + 7) % 97 + "%", top: (i * 11 + 5) % 58 + "%",
                    animationDelay: -(i * 1.71) + "s" }} />)}
          </div>
          <InkSun dark={theme === "dark"} onToggle={toggleThemeFromSun} />
        </div>
      </nav>

      <div className="main-col">
        <div className="window-drag-strip" data-tauri-drag-region aria-hidden="true" />
        <WindowControls onError={setErr} onFloat={() => void setCapsuleMode(true)} disabled={awaitingApproval} />

        {err ? (
          <div className="error-bar" role="alert">
            <span className="err-text">⚠ {friendlyErr}</span>
            {errIsRaw && (
              <details>
                <summary>详情</summary>
                <span className="err-raw">{err}</span>
              </details>
            )}
            <button type="button" className="err-dismiss" aria-label="关闭提示" onClick={() => setErr("")}>×</button>
          </div>
        ) : !ready ? (
          <div className="boot-bar">正在连接本地运行时…</div>
        ) : null}

        {page === "chat" && (
          <main className="chat-layout">
            <div className="chat-col">
              <div className="chat-viewport">
              <div id="chat-log" className="chat-scroll" ref={chatScrollRef} onScroll={onChatScroll}
                   onDragStart={onChatDragStart}>
                <div className="chat-content">
                {/* 历史消息（当前会话持久化历史） */}
                {history.map((h, i, arr) => {
                  const latest = !runList.length && h === lastUser && h.idx !== undefined;
                  if (h.role === "user") return <UserMessage key={`h${i}`} text={h.text} at={h.at}
                    idx={h.idx} onCopy={copyText} onShare={shareSingle}
                    onEdit={latest ? startEdit : undefined} onRetract={latest ? retract : undefined} onFeedback={recordFeedback} />;
                  // 对齐 thinking：找最近一条用户提问匹配该记录的 input
                  const prevUser = [...arr.slice(0, i)].reverse().find((m) => m.role === "user");
                  const think = findThinkingRecord(snap?.thinking_log, prevUser?.text, h.at);
                  return <HistoryRun key={`h${i}`} text={h.text} thinking={think} durationMs={think?.duration_ms} at={h.at}
                    idx={h.idx} canRegenerate={!runList.length && i === lastAssistantIdx}
                    onCopy={copyText} onShare={shareSingle} onRegenerate={regenerate}
                    onFeedback={recordFeedback} />;
                })}
                {runList.length === 0 && (snap?.history ?? []).length === 0 && (
                  <div className="empty">
                    <Landscape dark={theme === "dark"} />
                    <p className="empty-title">今天想做点什么？</p>
                    <p className="empty-sub">选一个例子填入输入框，编辑后再发送。</p>
                    <div className="empty-examples">
                      {["查看你记住的关于我的事", "列出已有的定时任务", "帮我搜索一下今天值得关注的新闻"].map((example) => (
                        <button key={example} type="button" disabled={!ready}
                                onClick={() => { composerRef.current?.setTextAndFocus(example); }}>
                          {example}
                        </button>
                      ))}
                    </div>
                    {sessions.filter((s) => s.id !== snap?.current_id).length > 0 && (
                      <div className="empty-recent">
                        <span className="empty-recent-hint">最近会话</span>
                        {sessions.filter((s) => s.id !== snap?.current_id).slice(0, 3).map((session) => (
                          <button key={session.id} type="button" disabled={!ready || busy || page !== "chat"}
                                  onClick={() => enterSession(session.id)}>
                            {session.project_id && `〔${projectName(session.project_id) ?? "项目未关联"}〕`}
                            {sessionLabel(session)}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                )}
                {runList.map((run, ri) => (
                  <div key={run.runId} data-turn={run.runId}>
                    <UserMessage text={run.input} at={run.startedAt} idx={run.historyIndex}
                      onCopy={copyText} onShare={shareSingle}
                      onEdit={run === runList[runList.length - 1] && !working && run.historyIndex !== undefined ? startEdit : undefined}
                      onRetract={run === runList[runList.length - 1] && !working ? retract : undefined}
                      onFeedback={recordFeedback} />
                    <ChatRun run={run} revealing={motion && run.runId === revealId}
                             finish={finishReveal} follow={scrollToBottom}
                             canRegenerate={ri === runList.length - 1}
                             onCopy={copyText} onShare={shareSingle} onRegenerate={regenerate}
                             onFeedback={recordFeedback}
                             onRevertChange={(changeId) => {
                               void ipc.revertFile(snap?.current_id ?? "", changeId)
                                 .catch((e) => setErr(String(e)));
                             }}
                             onApproval={(runId, allow) => {
                               clearApproval(runId);   // 点了立即消失
                               void ipc.replyApproval(run.taskId, run.runId, allow)
                                 .catch((e) => setErr(String(e)));
                             }} />
                  </div>
                ))}
                </div>
              </div>
              <OrbitScroll viewport={chatScrollRef} />
              </div>

              <InterruptedBanner
                items={interrupted}
                checkpoints={checkpoints}
                currentSessionId={snap?.current_id ?? ""}
                busy={runList.some((run) => run.state === "running" || run.state === "queued")}
                onResend={resendInterrupted}
                onResume={resumeCheckpoint}
                onSwitch={sid => enterSession(sid)}
                onDismiss={(runId) => { void ipc.dismissInterrupted(runId).catch((e) => setErr(String(e))); }}
                onDismissCheckpoint={(id) => { void ipc.dismissCheckpoint(id).catch((e) => setErr(String(e))); }}
              />
              <UpdateBanner
                state={updater.state}
                onInstall={() => { void updater.installUpdate(); }}
                onDismiss={updater.dismissUpdate}
                onSkip={updater.skipVersion}
              />
              {offlineDemo && (
                <div className="offline-demo-banner" role="status" aria-label="模型配置提示">
                  <strong>离线演示模式</strong>
                  <span>当前未配置真实模型网关，回复由本地演示模型生成，不代表真实 AI 能力。请参照 .env.example 配置你自己的网关。</span>
                </div>
              )}
              {toast && <div className="toast" role="status" aria-label="操作提示">{toast}</div>}
              <div className={`composer${composerDropActive ? " drop-target" : ""}`}
                   onDragOver={onComposerDragOver}
                   onDragLeave={onComposerDragLeave}
                   onDrop={onComposerDrop}>
                {motion && <WorkScene working={working || !!revealId} dark={theme === "dark"} />}
                <div className="composer-top-row">
                  <div className="composer-tabs" role="group" aria-label="输入区工具">
                    <button type="button" className="composer-tab" title="添加附件"
                            onClick={() => void pickAttachment()}>＋ 附件</button>
                    <button type="button" className="composer-tab" title="导出当前会话"
                            onClick={shareConversation}>分享会话</button>
                    <button type="button" className={`composer-tab${commandTabPulling ? " is-pulling" : ""}`}
                            title="斜杠指令（也可直接在输入框打 /）"
                            onClick={openCommandPalette}>指令 /</button>
                  </div>
                  {pending.length > 0 && (
                    <div className="queue-tabs" role="list" aria-label="待发送队列">
                      {pending.map((item) => (
                        <div key={item.id} className="queue-tab" role="listitem">
                          {editingQueuedId === item.id ? (
                            <input className="queue-tab-edit" value={editingQueuedText} autoFocus
                                   aria-label="编辑待发送消息"
                                   onChange={(e) => setEditingQueuedText(e.target.value)}
                                   onKeyDown={(e) => {
                                     if (e.key === "Enter" && !e.nativeEvent.isComposing) {
                                       e.preventDefault();
                                       commitEditQueued(item.id);
                                     } else if (e.key === "Escape") {
                                       e.preventDefault();
                                       setEditingQueuedId(null);
                                       setEditingQueuedText("");
                                     }
                                   }} />
                          ) : (
                            <span className="queue-tab-text" title={item.text}>{item.text}</span>
                          )}
                          <div className="queue-tab-actions">
                            {editingQueuedId === item.id ? (
                              <>
                                <button type="button" onClick={() => commitEditQueued(item.id)}
                                        disabled={!editingQueuedText.trim()}>保存</button>
                                <button type="button" onClick={() => {
                                  setEditingQueuedId(null);
                                  setEditingQueuedText("");
                                }}>取消</button>
                              </>
                            ) : (
                              <>
                                <button type="button" onClick={() => removeQueued(item.id)}>删除</button>
                                <button type="button" onClick={() => beginEditQueued(item)}>编辑</button>
                                <button type="button" onClick={() => sendQueuedNow(item.id)}>立马发送</button>
                              </>
                            )}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
                {composerDropActive && (
                  <div className="composer-drop-hint" role="status">松开放入输入框</div>
                )}
                <div className="composer-field">
                  <div className="context-anchor">
                    <div className="context-shell" data-open={modelMenuOpen}>
                      <button ref={contextBarRef} type="button" className="context-bar"
                              aria-label={`上下文 ${percent}%，选择模型`}
                              aria-haspopup="dialog" aria-controls="model-panel" aria-expanded={modelMenuOpen}
                              title={`${contextLabel} · ${snap?.model ?? "模型"} · 点击选择模型`}
                              onClick={() => setModelMenuOpen((open) => !open)}>
                        <span className="context-bar-fill" style={{ height: percent + "%" }} />
                      </button>
                      <div id="model-panel" aria-hidden={!modelMenuOpen} className="model-popover" role="dialog" aria-label="选择模型">
                        <div className="model-popover-head">
                          <strong>选择模型</strong>
                          <span className="context-pct" title={contextLabel}>{usage ? `${percent}%` : "—"}</span>
                        </div>
                        <div className="model-popover-list">
                          {modelOptions.length > 0 ? modelOptions.map((model) => {
                            const selected = snap?.model_id === model.id;
                            return (
                              <button key={model.id} type="button" className="model-option"
                                      aria-pressed={selected} disabled={!ready || busy}
                                      onClick={() => {
                                        setErr("");
                                        setModelMenuOpen(false);
                                        void ipc.send({ v: 1, type: "model.select", model_id: model.id })
                                          .catch((error) => setErr(String(error)));
                                      }}>
                                <span>{model.label}</span>
                                {selected && <span className="model-option-mark" aria-hidden="true">✓</span>}
                              </button>
                            );
                          }) : (
                            <div className="model-popover-empty" title={`当前模型：${snap?.model ?? "未连接"}`}>
                              {snap?.model ?? (ready ? "未配置模型" : "未连接")}
                            </div>
                          )}
                        </div>
                        <div className="model-popover-settings">
                          <label className="perm-control mode-control" title={currentModeInfo?.desc ?? ""}>
                            <span>模式</span>
                            <select value={agentMode}
                                    data-mode={agentMode}
                                    aria-label="工作模式"
                                    disabled={!ready || busy}
                                    onChange={(e) => {
                                      setErr("");
                                      void ipc.send({ v: 1, type: "session.set_mode", mode: e.target.value as typeof agentMode })
                                        .catch((error) => setErr(String(error)));
                                    }}>
                              {agentModes.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
                            </select>
                          </label>
                          <label className="perm-control" title={permission.description}>
                            <span>权限</span>
                            <select value={permission.level}
                                    aria-label="权限"
                                    data-level={permission.level}
                                    onChange={(e) => {
                                      const level = e.target.value as PermissionLevel;
                                      void ipc.setPermission(level).catch((err) => setErr(String(err)));
                                    }}>
                              <option value="readonly">只读访问</option>
                              <option value="full">允许完全访问</option>
                              <option value="smart">智能访问</option>
                              <option value="manual">手批访问</option>
                            </select>
                          </label>
                        </div>
                      </div>
                    </div>
                  </div>
                  {commandMatches.length > 0 && (
                    <div className="command-palette" role="listbox" aria-label="斜杠指令" key={`cmd-${commandPulse}`}>
                      {commandMatches.map((c) => (
                        <button key={c.name} type="button" role="option" aria-selected={false}
                                className="command-item"
                                onMouseDown={(e) => e.preventDefault()}
                                onClick={() => {
                                  composerRef.current?.setTextAndFocus(`/${c.name}${c.takesArg ? " " : ""}`);
                                }}>
                          <code>{c.usage}</code><span>{c.desc}</span>
                        </button>
                      ))}
                    </div>
                  )}
                  <ComposerEditor ref={composerRef}
                                  empty={!input}
                                  placeholder="输入任务或/指令"
                                  onChange={onComposerChange}
                                  onKeyDown={(e) => {
                                    if (e.key === "Tab" && commandMatches.length > 0) {
                                      e.preventDefault();
                                      const first = commandMatches[0]!;
                                      composerRef.current?.setTextAndFocus(`/${first.name}${first.takesArg ? " " : ""}`);
                                      return;
                                    }
                                    if (e.key === "Enter" && e.nativeEvent.isComposing) return;
                                    if (e.key === "Enter" && !e.shiftKey) {
                                      e.preventDefault();
                                      send();
                                    } else if (e.key === "Enter" && e.shiftKey) {
                                      e.preventDefault();
                                      composerRef.current?.insertText("\n");
                                    } else if (e.key === "Escape" && input.startsWith("/")) {
                                      e.preventDefault();
                                      composerRef.current?.setTextAndFocus("");
                                    }
                                  }} />
                  <SendStopControls
                    dark={theme === "dark"}
                    busy={busy}
                    canSend={ready && !!input.trim()}
                    queueBurst={queueBurst}
                    onSend={send}
                    onStop={cancel}
                  />
                </div>
                {showJumpBottom && (
                  <button type="button" className="composer-bottom-tab" title="回到底部" aria-label="回到底部"
                          onClick={() => scrollToBottom(true)}>
                    <svg viewBox="0 0 24 24" aria-hidden="true">
                      <path d="M12 4v13m0 0l-5-5m5 5l5-5M5 21h14" fill="none" stroke="currentColor"
                            strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
                    </svg>
                  </button>
                )}
              </div>
            </div>
            <div className="right-rail">
              <ToolDock snap={snap} runs={runs} ready={ready} onRunCommand={runTerminalCommand} onError={setErr} dark={theme === "dark"} />
            </div>
          </main>
        )}

        {page === "comms" && <CommsPage />}
        {page === "galaxy" && <GalaxyPage />}
        {page === "boundary" && <BoundaryPage />}
        {page === "usage" && <UsagePage onOpenSession={sid => enterSession(sid)} />}
        {page === "mcp" && <McpPage />}
        {page === "skill" && <SkillPage />}
        {page === "meta" && <MetaPage />}
        {page === "model" && <ModelConfigPage />}
        {page === "schedule" && (
          <SchedulerPage onOpenSession={sid => enterSession(sid)} />
        )}
        {pulseLayer}
      </div>

      {dialog?.kind === "rename" && (
        <ModalInput title="重命名会话" placeholder="会话名称" initial={dialog.initial}
                    onCancel={() => setDialog(null)}
                    onOk={(name) => { void ipc.renameSession(dialog.sessionId, name); setDialog(null); }} />
      )}
      {dialog?.kind === "delete" && (
        <ModalConfirm title="删除会话" text={`从列表删除「${dialog.name}」？`}
                     detail="本地历史文件会保留。" okLabel="删除"
                     onCancel={() => setDialog(null)}
                     onOk={() => { void ipc.deleteSession(dialog.sessionId); setDialog(null); }} />
      )}
      {settingsOpen && (
        <SettingsPage
          onClose={() => setSettingsOpen(false)}
          onOpenPage={(next) => { setSettingsOpen(false); navigate(next); }}
          modelLabel={currentModelLabel}
          modelCount={modelOptions.filter(m => m.id !== "demo").length || modelOptions.length}
          offlineDemo={offlineDemo}
          schedulerOff={navFlags.schedulerOff}
          permissionLevel={permission.level}
          permissionDesc={permission.description}
          permissionDefault={permission.defaultLevel}
          onPermissionChange={(level) => {
            setErr("");
            void ipc.setPermission(level).catch(error => setErr(String(error)));
          }}
          onPermissionDefaultChange={(level) => {
            setErr("");
            void ipc.setPermissionDefault(level).catch(error => setErr(String(error)));
          }}
          updateState={updater.state}
          onCheckUpdate={() => { void updater.checkForUpdates(); }}
          onInstallUpdate={() => { void updater.installUpdate(); }}
          autoCheckUpdate={autoCheckUpdate}
          onToggleAutoCheckUpdate={(next) => {
            writeAutoCheckUpdate(next);
            if (next) autoUpdateCheckedRef.current = false;
            setAutoCheckUpdate(next);
          }}
        />
      )}
      {dialog?.kind === "edit" && (
        <ModalInput title="编辑提问" placeholder="修改后的提问" initial={dialog.initial}
                    onCancel={() => setDialog(null)}
                    onOk={(text) => {
                      if (!text.trim()) return;
                      const taskId = newId("t"); const runId = newId("r");
                      beginRun(taskId, runId, text);
                      void ipc.editMessage(dialog.index, text, taskId, runId)
                        .catch((e) => setErr(String(e)));
                      setDialog(null);
                    }} />
      )}
    </div>
  );
}
