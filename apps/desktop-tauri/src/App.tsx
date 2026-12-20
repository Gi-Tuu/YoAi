import {correctionIntent} from "./components/memoryMatching";
import { ProjectSpace } from "./components/ProjectSpace";
import { Palette, focusMessage, type Action as SearchAction } from "./components/Palette";
import { useToasts } from "./components/Notice";
import { QueueContext, type QueueAction, flyPaper } from "./components/Queue";
import { usePagePulse, type PageId } from "./components/PagePulse";
import { isWorkspace, savedPins, pinKey, type Destination } from "./lib/sidebar";
import { UpdateScene,useArrival } from "./components/UpdateScene";
import { useUpdater } from "./lib/useUpdater";
import { readAutoCheckUpdate, writeAutoCheckUpdate } from "./lib/updater";
import { prepareFlight } from "./lib/letterFlight";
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
import { useTaskStream } from "./hooks/useTaskStream";
import { MiniComposer } from "./components/MiniComposer";
import type { ComposerEditorHandle } from "./components/ComposerEditor";
import { usePanelHost,fileMime,takeWorkFile } from "./lib/panels";
import { DeliveryContext, type Delivery } from "./components/FileChanges";
import { shrinkWindow, restoreWindow } from "./lib/capsuleWindow";
import { Capsule } from "./components/Capsule";
import { WindowControls } from "./components/WindowControls";
import { InkSun } from "./components/InkSun";
import { CommsPage } from "./components/CommsPage";
import { GalaxyPage } from "./components/GalaxyPage";
import { SchedulerPage } from "./components/SchedulerPage";
import { BusinessPage } from "./components/BusinessPage";
import { SettingsPage } from "./components/SettingsPage";
import { useMemoryFlight } from "./components/memoryFlight";
import { GoalsPage } from "./components/GoalsPage";
import { KnowledgePage } from "./components/KnowledgePage";
import { ModalConfirm, ModalInput } from "./components/Dialog";
import { matchSlashCommands } from "./lib/commands";
import { ShareStudio } from "./components/ShareStudio";
import type { Entry } from "./lib/folio";
import { open as openFile } from "@tauri-apps/plugin-dialog";
import type { AttachmentInfo, CheckpointItem, InterruptedTurn, ModelFingerprintEventMsg, RuntimeMsg, SnapshotMsg, PermissionLevel } from "./types/ipc";
import { AppSidebar } from "./app/AppSidebar";
import { ComposerPanel } from "./app/ComposerPanel";
import { ChatLayout } from "./app/ChatLayout";
import { HORIZON_STARS } from "./app/chrome";
import { useTheme } from "./app/useTheme";
import { loadPendingQueue, savePendingQueue, type QueuedMessage } from "./app/pendingQueue";
const newId = (p: string) => `${p}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;


export default function App() {
  const [msgs, setMsgs] = useState<RuntimeMsg[]>([]);
  const [revealId, setRevealId] = useState("");
  const [motion,setMotion] = useState(() => localStorage.getItem("yoai-chat-motion") !== "off");
  useEffect(()=>{document.documentElement.dataset.taskMotion=String(motion)},[motion]);
  const [fixing,setFixing]=useState("");
  const bypassFix=useRef("");
  const [input, setInput] = useState("");
  const [pending, setPending] = useState<QueuedMessage[]>(() => loadPendingQueue());
  const [queueSlot,setQueueSlot] = useState<HTMLDivElement|null>(null);
  const [paused,setPaused] = useState(false);
  const [queueBurst, setQueueBurst] = useState(0);
  const [editingQueuedId, setEditingQueuedId] = useState<string | null>(null);
  const [editingQueuedText, setEditingQueuedText] = useState("");
  const [fileTransfers,transfer]=useState(0);
  const [readingFile,reading]=useState("");
  const [fileHover,hoverFile]=useState(false);
  const attachmentTail=useRef(Promise.resolve());
  const enqueueFiles=useCallback((files:{name:string;load:()=>Promise<void>}[])=>{
    if(!files.length)return Promise.resolve();
    transfer(n=>n+1);
    const batch=attachmentTail.current.then(async()=>{
      const failed:string[]=[];
      for(const [i,file] of files.entries()){
        reading("正在添加 "+(i+1)+"/"+files.length+" · "+file.name);
        try{await file.load()}catch(e){failed.push(file.name+" · "+String(e))}
      }
      if(failed.length)setErr("添加失败："+failed.join("；"));
    }).finally(()=>{reading("");transfer(n=>n-1)});
    attachmentTail.current=batch;
    return batch;
  },[]);
  const addFiles=useCallback((files:File[])=>enqueueFiles(files.map(file=>({
    name:file.name,load:()=>ipc.dropAttachment(file)
  }))),[enqueueFiles]);
  const attachmentsRef = useRef<AttachmentInfo[]>([]);
  const [composerDropActive, setComposerDropActive] = useState(false);
  const [ready, setReady] = useState(false);
  const updater = useUpdater();
  const autoUpdateCheckedRef = useRef(false);
  const [autoCheckUpdate, setAutoCheckUpdate] = useState(readAutoCheckUpdate);
  const [err, setErr] = useState("");
  const [toasts,setToast]=useToasts();
  const [modelAlert, setModelAlert] = useState("");   // 定时指纹检测漂移/失败提醒（全页面可见）
  const [showJumpBottom, setShowJumpBottom] = useState(false);
  const [navFlags, setNavFlags] = useState({ weak: 0, schedulerOff: false });   // 导航徽标：薄弱边界数 / 定时是否被关闭
  const [floating, setFloating] = useState(false);
  const arrival=useArrival(ready&&!floating);
  const updating=updater.state.phase==="installing"||updater.state.phase==="downloading";
  const savedWindow = useRef<Awaited<ReturnType<typeof shrinkWindow>> | null>(null);
  const changingWindow = useRef(false);
  const [space,setSpace]=useState("");
  const [page, setPage] = useState<PageId>("chat");
  const [panelCovered, setPanelCovered] = useState(false);   // 对话被放大的工作面板盖住
  const [archiveTarget,setArchiveTarget]=useState<string>();
  const [settingsTarget,setSettingsTarget]=useState<Destination|null>(null);
  const settingsOpen=settingsTarget!==null;
  const { begin: pulse, layer: pulseLayer } = usePagePulse();
  const [pins,setPins]=useState(savedPins);
  const togglePin=useCallback((id:Destination)=>{
    setPins(old=>old.includes(id)?old.filter(item=>item!==id):[...old,id]);
  },[]);
  useEffect(()=>{localStorage.setItem(pinKey,JSON.stringify(pins))},[pins]);
  const [snap, setSnap] = useState<SnapshotMsg | null>(null);
  useEffect(()=>{setFixing("");bypassFix.current=""},[snap?.current_id]);
  const recovery = useRef<{id:string; resend?:string} | null>(null);
  const [link, setLink] = useState<"waiting"|"queued"|"joined"|"failed"|null>(null);
  useEffect(() => {
    if (link !== "joined" && link !== "failed") return;
    const timer = window.setTimeout(() => setLink(null), link === "joined" ? 1800 : 4200);
    return () => clearTimeout(timer);
  }, [link]);
  const [interrupted, setInterrupted] = useState<InterruptedTurn[]>([]);   // S5-2 上次被打断的轮次
  const [checkpoints, setCheckpoints] = useState<CheckpointItem[]>([]);   // 失败/超时断点，可继续执行
  const [permission, setPermission] = useState<{
    level: PermissionLevel; description: string; defaultLevel: PermissionLevel;
  }>({ level: "smart", description: "", defaultLevel: "smart" });
  const [modelMenuOpen, setModelMenuOpen] = useState(false);
  const [commandPulse, setCommandPulse] = useState(0);
  const [commandTabPulling, setCommandTabPulling] = useState(false);
  const commandPullTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [dialog, setDialog] = useState<
    | { kind: "rename"; sessionId: string; initial: string }
    | { kind: "delete"; sessionId: string; name: string }
    | { kind: "edit"; index: number; initial: string }
    | null
  >(null);
  const [theme, applyTheme] = useTheme();
  const themeTransitioningRef = useRef(false);
  const settingsTurn=useRef(0);
  function openSettings(target:Destination|null,after?:()=>void){
    const id=++settingsTurn.current;
    const commit=()=>{
      if(id!==settingsTurn.current)return;
      setSettingsTarget(target);
      after?.();
    };
    const doc=document as Document & {startViewTransition?:(fn:()=>void)=>{finished:Promise<void>}};
    if(!motion||!doc.startViewTransition||window.matchMedia?.("(prefers-reduced-motion: reduce)").matches){
      commit();
      return;
    }
    const root=doc.documentElement;
    const launcher=document.querySelector(".settings-gear")?.getBoundingClientRect();
    root.style.setProperty("--launcher-x",(launcher?launcher.left+launcher.width/2:80)+"px");
    root.style.setProperty("--launcher-y",(launcher?launcher.top+launcher.height/2:innerHeight-80)+"px");
    root.dataset.settingsTurn=target?"open":"close";
    const cleanup=()=>{if(settingsTurn.current===id)delete root.dataset.settingsTurn};
    try{
      const transition=doc.startViewTransition(()=>flushSync(commit));
      void transition.finished.then(cleanup,cleanup);
    }catch{cleanup();commit()}
  }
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
  const { runs, activeRunId, beginRun, resetRuns } = useTaskStream(msgs);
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
  const railScrollRef = useRef<HTMLDivElement>(null);
  const chatScrollRef = useRef<HTMLDivElement | null>(null);
  const contextBarRef = useRef<HTMLButtonElement>(null);
  const composerRef = useRef<ComposerEditorHandle | null>(null);
  const miniActiveRef = useRef(false);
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

  // 悬浮简化输入条用纯文本 textarea：删掉附件标记时同步移除 runtime 附件。
  const onMiniComposerChange = useCallback((text: string) => {
    setInput(text);
    attachmentsRef.current = attachmentsRef.current.filter((a) => text.includes(`[附件：${a.name}]`));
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
      if(m.type==="search.results")return;
      const pending = recovery.current;
      if (pending && m.type === "status" && m.run_id === pending.id) {
        if (m.state === "queued") setLink("queued");
        else {
          recovery.current = null;
          const started = m.state === "running" || m.state === "done";
          setLink(started ? "joined" : "failed");
          if (started && pending.resend)
            void ipc.dismissInterrupted(pending.resend).catch(e => setErr(String(e)));
        }
      }
      if (m.type === "final" && m.text) setRevealId(m.run_id);
      setMsgs((prev) => [...prev, m]);
      if (m.type === "ready") {
        setReady(true);
        // 导航徽标：握手后拉一次边界与定时状态，之后随 runtime 推送更新
        void ipc.getBoundary().catch(() => {});
        void ipc.getScheduleState().catch(() => {});
        void ipc.getBusinessState().catch(() => {});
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
        if (miniActiveRef.current || !composerRef.current) {
          setInput((prev) => {
            const sep = prev && !/\s$/.test(prev) ? " " : "";
            return `${prev}${sep}[附件：${m.attachment.name}]`;
          });
        } else {
          composerRef.current?.insertAttachment(m.attachment);
        }
      }
      if (m.type === "message.updated") {
        setToast(m.kind === "retract" ? "已撤回该提问及其回答" :
          m.kind === "edit" ? "已按编辑内容重新生成" : "已重新生成回答");
      }
      if (m.type === "share.exported") {
        setToast(`已导出到 ${m.path}`);
      }
      if (m.type === "error" && !("ticket" in m) && ["file", "message", "share", "browser", "project"].includes(m.stage)) {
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
      if (m.type === "model.fingerprint_event") {
        const ev = m as ModelFingerprintEventMsg;
        if (ev.alert) setModelAlert(`定时指纹检测提醒：${ev.fingerprint.message}`);
        else setToast(`定时指纹检测完成：${ev.fingerprint.message}`);
      }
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
      if (event.key === "Escape" && !document.querySelector(".fc-panel,.modal-overlay")) {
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
          setPaused(false);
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

  // 放大某个工作面板时会盖住对话区与主输入框，此时记录“对话被覆盖”，交给悬浮简化输入条接管。
  useEffect(() => {
    if (page !== "chat" || floating) { setPanelCovered(false); return; }
    const workspace = document.querySelector<HTMLElement>(".main-col > .chat-layout .workspace");
    if (!workspace) { setPanelCovered(false); return; }
    const sync = () => setPanelCovered(!!workspace.querySelector('.ws-panel[data-max="true"]:not([hidden])'));
    sync();
    if (typeof MutationObserver === "undefined") return;
    const observer = new MutationObserver(sync);
    observer.observe(workspace, {
      subtree: true, childList: true, attributes: true, attributeFilter: ["data-max", "hidden"],
    });
    return () => observer.disconnect();
  }, [page, floating]);

  const startTurn = useCallback((value: string, animate = true, origin?:DOMRect) => {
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
      if (target && origin && motion) flyPaper(origin,target,value);
    });
    return ipc.startTask(taskId, runId, value).catch(error => {
      setErr(String(error));
      setMsgs(prev => [...prev, { v: 1, type: "status", task_id: taskId, run_id: runId,
        seq: -1, state: "failed", detail: String(error) }]);
    });
  }, [beginRun, scrollToBottom, motion]);

  const send = useCallback(() => {
    const text = input.trim();
    if (!text || !ready || fileTransfers) return;
    if(!floating&&page==="chat"&&!attachmentsRef.current.length&&correctionIntent(text)&&bypassFix.current!==text){
      setFixing(text);return;
    }
    bypassFix.current="";
    // 斜杠指令走纯文本通道：不拼附件块，runtime 直接执行
    const slash = text.startsWith("/");
    if(slash&&attachmentsRef.current.length){
      setToast("指令不能携带附件，请改为普通任务或移除附件。");
      return;
    }
    const attachmentBlock = slash ? "" : attachmentsRef.current.map((a) =>
      `[附件：${a.name}]\n${a.content.trim() || "(二进制附件，已登记到本地，内容未抽取)"}`
    ).join("\n\n");
    const payload = !slash && attachmentBlock ? `${text}\n\n${attachmentBlock}` : text;
    if (working || pending.length) {
      const origin = motion ? document.querySelector(".composer-editor")?.getBoundingClientRect() : null;
      if(origin) requestAnimationFrame(()=>{
        const dest=document.querySelector<HTMLElement>(".paper-head");
        if(dest) flyPaper(origin,dest,text);
      });
      setPending(prev => [...prev, { id: newId("q"), text, payload }]);
      if (busy) setQueueBurst(n => n + 1);
    } else {
      void startTurn(payload, true);
    }
    composerRef.current?.clear();
    attachmentsRef.current = [];
    setInput("");
  }, [input, ready, working, busy, startTurn, pending.length, motion,fileTransfers,floating,page]);

  const dispatchQueued = useCallback((item:QueuedMessage, interrupt=false) => {
    const row = document.querySelector<HTMLElement>(`[data-queue-id="${item.id}"]`);
    const origin = (row?.offsetWidth ? row : document.querySelector(".paper-head"))?.getBoundingClientRect();
    setPending(prev=>prev.filter(q=>q.id!==item.id));
    void startTurn(item.payload,false,origin).then(()=>{
      if(interrupt && runningRun) void ipc.cancelTask(runningRun.taskId,runningRun.runId).catch(e=>setErr(String(e)));
    });
  },[runningRun,startTurn]);

  // 待发送队列落盘：每次增删改/排序/出队后同步写 localStorage。
  useEffect(()=>{ savePendingQueue(pending); },[pending]);

  // 只有主窗负责出队。编辑期间冻结自动发送，附件原文不进入独立窗口。
  // 必须等 runtime 握手完成（ready）再出队，避免把恢复出来的排队消息发进未就绪的通道。
  useEffect(()=>{
    if(!ready || !pending[0] || working || paused || editingQueuedId) return;
    dispatchQueued(pending[0]);
  },[ready,working,paused,editingQueuedId,pending,dispatchQueued]);
  const queueView=useMemo(()=>({
    items:pending.map(({id,text})=>({id,text})),paused,editing:editingQueuedId,draft:editingQueuedText,motion
  }),[pending,paused,editingQueuedId,editingQueuedText,motion]);
  const queueAction=(action:QueueAction)=>{
    if(action.kind==="pause"){setPaused(action.value);return;}
    const item=pending.find(q=>q.id===action.id);
    if(!item)return;
    switch(action.kind){
      case "move":
        setPending(prev=>{
          const next=prev.filter(q=>q.id!==item.id);
          next.splice(Math.max(0,action.to),0,item);
          return next;
        });return;
      case "edit": setEditingQueuedId(item.id);setEditingQueuedText(item.text);return;
      case "draft": if(editingQueuedId===item.id)setEditingQueuedText(action.text);return;
      case "save":{
        const text=action.text.trim();
        if(!text || editingQueuedId!==item.id)return;
        setPending(prev=>prev.map(q=>q.id===item.id?{...q,text,payload:text+q.payload.slice(q.text.length)}:q));
        break;
      }
      case "remove":setPending(prev=>prev.filter(q=>q.id!==item.id));break;
      case "now":dispatchQueued(item,true);break;
    }
    if(action.kind==="remove" && pending.length===1)setPaused(false);
    if(editingQueuedId===item.id){setEditingQueuedId(null);setEditingQueuedText("");}
  };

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
    const types=Array.from(e.dataTransfer.types);
    const fileDrag=types.includes("Files")||types.includes(fileMime);
    if(!fileDrag&&!hasDroppableText(e.dataTransfer))return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
    hoverFile(fileDrag);
    setComposerDropActive(true);
  }, []);

  const onComposerDragLeave = useCallback((e: ReactDragEvent<HTMLDivElement>) => {
    if (e.currentTarget.contains(e.relatedTarget as Node | null)) return;
    setComposerDropActive(false);
  }, []);

  const onComposerDrop = useCallback((e: ReactDragEvent<HTMLDivElement>) => {
    const types=Array.from(e.dataTransfer.types);
    const fileDrag=types.includes("Files")||types.includes(fileMime);
    if(!fileDrag&&!hasDroppableText(e.dataTransfer))return;
    e.preventDefault();
    setComposerDropActive(false);
    const files=Array.from(e.dataTransfer.files??[]);
    if(files.length){void addFiles(files);return}
    const token=e.dataTransfer.getData(fileMime);
    if(token){
      const file=takeWorkFile(token);
      if(file){
        void enqueueFiles([{name:file.path,load:()=>ipc.prepareAttachment(file.path,file.root)}]);
      }
      else setErr("文件拖动已失效，请重新拖入。");
      return;
    }
    if(fileDrag){setErr("未能读取文件，请拖入单个或多个文件。");return}
    const dropped = readDroppedText(e.dataTransfer);
    if (!dropped.trim()) return;
    insertComposerText(dropped);
  }, [insertComposerText,addFiles,enqueueFiles]);

  const recover = useCallback((item: InterruptedTurn | CheckpointItem) => {
    if (!ready || recovery.current || item.session_id !== snap?.current_id) return;
    const taskId = newId("t"), runId = newId("r");
    const restart = "input" in item;
    if (restart && item.truncated) return;
    recovery.current = {id:runId, resend:restart ? item.run_id : undefined};
    setLink("waiting");
    beginRun(taskId, runId, restart ? item.input : "继续执行：" + item.input_preview);
    setMsgs([]);
    stickBottomRef.current = true;
    requestAnimationFrame(() => scrollToBottom(true));
    const request = restart ? ipc.startTask(taskId, runId, item.input)
      : ipc.resumeCheckpoint(taskId, runId, item.run_id);
    void request.catch(error => {
      if (recovery.current?.id !== runId) return;
      recovery.current = null;
      setLink("failed");
      setErr(String(error));
      setMsgs(prev => [...prev, { v: 1, type: "status", task_id: taskId, run_id: runId,
        seq: -1, state: "failed", detail: String(error) }]);
    });
  }, [ready, snap?.current_id, beginRun, scrollToBottom]);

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

  const [sharing, setSharing] = useState<{rows:Entry[];only?:number} | null>(null);

  const pickAttachment = useCallback(async () => {
    try {
      setErr("");
      const picked = await openFile({
        multiple: true, title: "选择附件",
        filters: [{ name: "常用文件", extensions: ["txt", "md", "py", "js", "ts", "json", "csv", "html", "css", "yml", "yaml", "toml", "log", "pdf", "png", "jpg", "jpeg", "gif"] }],
      });
      const paths = Array.isArray(picked) ? picked : picked ? [picked] : [];
      await enqueueFiles(paths.filter((path):path is string=>typeof path==="string").map(path=>({
        name:path.split(/[\\/]/).pop()||path,load:()=>ipc.prepareAttachment(path)
      })));
    } catch (e) { setErr(`添加附件失败：${String(e)}`); }
  }, [enqueueFiles]);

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
  const shareConversation = (only?:number) => {
    const rows:Entry[]=history.filter(h=>h.role==="user"||h.role==="assistant");
    for(const run of runList){
      rows.push({role:"user",text:run.input,at:new Date(run.startedAt).toLocaleString()});
      if(run.finalText&&run.state==="done")rows.push({role:"assistant",text:run.finalText,
        at:run.endedAt?new Date(run.endedAt).toLocaleString():undefined});
    }
    if(!rows.length)return setToast("还没有可分享的消息");
    setSharing({rows,only});
  };
  const assistantByUser=useMemo(()=>{
    const indices=new Map<number,number>();
    let user:number|undefined;
    for(const h of snap?.history??[]){
      if(h.role==="user")user=h.idx;
      else if(user!=null&&h.idx!=null)indices.set(user,h.idx);
    }
    return indices;
  },[snap?.history]);
  const lastUser = [...history].reverse().find(row => row.role === "user");
  const lastAssistantIdx = history.reduce((acc, row, i) => (row.role === "assistant" ? i : acc), -1);
  const sessions = snap?.sessions ?? [];
  useMemoryFlight(snap?.current_id,theme==="dark",motion && page==="chat" && !floating && !settingsOpen);
  const project=snap?.projects?.find(p=>p.id===space);
  useEffect(()=>{
    if(page==="project"&&snap?.projects&&!project)setPage("chat");
  },[page,project,snap?.projects]);
  const projectName = (id?: string) => snap?.projects?.find(p => p.id === id)?.name;

  const [goalTarget,focusGoal]=useState<string>();
  const [jobTarget,focusJob]=useState<string>();
  const navigate = (next: PageId, source?: HTMLElement) => {
    if(next==="goals")focusGoal(undefined);
    if(next==="schedule")focusJob(undefined);
    if (page === "chat" && next !== "chat") saveChatScroll();
    if (page !== next) pulse(next, source);
    setPage(next);
  };
  const enterSession = (id: string, source?: HTMLElement, request = () => ipc.switchSession(id)) => {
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

  const [delivery,setDelivery]=useState<Delivery|null>(null);
  const files=useMemo(()=>{
    const all=[...snap?.artifacts??[],...snap?.changes??[],...runList.flatMap(r=>r.fileChanges)];
    return [...new Map(all.filter(r=>r.session_id===snap?.current_id).map(r=>[r.id,r])).values()];
  },[snap,runList]);
  const archived=useMemo(()=>{
    const live=new Set(runList.flatMap(r=>r.fileChanges.map(c=>c.id)));
    const groups=new Map<string,typeof files>();
    for(const item of files){
      if(live.has(item.id))continue;
      if(!groups.has(item.run_id))groups.set(item.run_id,[]);
      groups.get(item.run_id)!.push(item);
    }
    return [...groups];
  },[files,runList]);
  const choose=(run:string)=>setDelivery({
    run,session:snap?.current_id??"",name:sessions.find(s=>s.id===snap?.current_id)?.name||"当前会话",
    motion,records:files.filter(r=>r.run_id===run)
  });
  useLayoutEffect(()=>{
    if(!delivery)return;
    const readonly=delivery.session!==snap?.current_id;
    const records=readonly?delivery.records:files.filter(r=>r.run_id===delivery.run);
    if(delivery.readonly!==readonly||motion!==delivery.motion||records.length!==delivery.records.length||
       records.some((r,i)=>r!==delivery.records[i]))setDelivery({...delivery,records,readonly,motion});
  },[delivery,files,snap?.current_id,motion]);
  function revert(session:string,id:string){
    if(!session||session!==snap?.current_id||!files.some(r=>r.id===id))return;
    void ipc.revertFile(session,id).catch(e=>setErr(String(e)));
  }
  function answerApproval(id:string,allow:boolean,seq:number) {
    const run = runs.get(id);
    if (run?.approval?.seq !== seq) return;
    void ipc.replyApproval(run.taskId,id,allow,seq).catch(e=>setErr(String(e)));
  }
  usePanelHost({delivery,revert,snap,ready,theme,runs,queue:queueView,queueAction,run:runTerminalCommand,answer:answerApproval,error:setErr,
    returned:()=>{ setPage("chat"); if(floating) void setCapsuleMode(false); }});
  const awaitingApproval = runList.some(run=>run.approval);
  function restoreFromBall(){
    if(awaitingApproval){
      setSettingsTarget(null);
      setPage("chat");
      stickBottomRef.current=true;
    }
    void setCapsuleMode(false);
  }
  useEffect(()=>{
    if (!awaitingApproval || floating || settingsOpen || page!=="chat") return;
    const frame=requestAnimationFrame(()=>chatScrollRef.current?.querySelector(".permit")?.scrollIntoView?.({block:"nearest"}));
    return ()=>cancelAnimationFrame(frame);
  },[awaitingApproval,floating,settingsOpen,page]);

  // 只在对话页被放大的右侧工作面板盖住时，才用底部悬浮条接管主输入框。
  const showMiniComposer = page === "chat" && panelCovered && !settingsOpen && !floating;
  miniActiveRef.current = showMiniComposer;
  useEffect(() => {
    if (!showMiniComposer) return;
    const focused = document.activeElement;
    if (focused instanceof HTMLElement && focused.closest(".chat-col .composer")) focused.blur();
  }, [showMiniComposer]);

  const [finding,find]=useState(false);
  const [jump,jumpTo]=useState<Extract<SearchAction,{kind:"chat"}>|null>(null);
  const [tool,launch]=useState("");
  const [settingsKey,rekey]=useState(0);
  useEffect(()=>{
    function key(event:KeyboardEvent){
      if(event.isComposing||event.repeat||!(event.ctrlKey||event.metaKey)||event.code!=="KeyK")return;
      if(document.querySelector("dialog[open],.modal-overlay,.fc-panel"))return;
      event.preventDefault();event.stopImmediatePropagation();
      find(old=>!old);
    }
    window.addEventListener("keydown",key,true);
    return ()=>window.removeEventListener("keydown",key,true);
  },[]);
  useEffect(()=>{if(awaitingApproval)find(false)},[awaitingApproval]);
  useEffect(()=>{
    if(!tool||floating||settingsOpen||page!=="chat")return;
    window.dispatchEvent(new CustomEvent("yoai:open-tool",{detail:tool}));
    launch("");
  },[tool,floating,settingsOpen,page]);
  useEffect(()=>{
    if(!jump)return;
    const timeout=setTimeout(()=>jumpTo(null),7000);
    if(floating||settingsOpen||page!=="chat"||snap?.current_id!==jump.sid)return ()=>clearTimeout(timeout);
    const frame=requestAnimationFrame(()=>{
      const log=chatScrollRef.current;
      if(!log)return;
      const target=log.querySelector<HTMLElement>('[data-history="'+jump.idx+'"]');
      if(target){
        stickBottomRef.current=false;
        focusMessage(log,target,jump.query??"",motion);
      }else setErr("这条消息已更新，请重新搜索。");
      jumpTo(null);
    });
    return ()=>{clearTimeout(timeout);cancelAnimationFrame(frame)};
  },[jump,floating,settingsOpen,page,snap?.current_id,motion]);
  async function chooseResult(a:SearchAction){
    find(false);
    if(a.kind==="theme"){applyTheme(theme==="dark"?"light":"dark");return}
    if(floating){await setCapsuleMode(false);if(savedWindow.current)return}
    if(a.kind==="page"&&!isWorkspace(a.id)){
      if(settingsOpen)rekey(n=>n+1);
      openSettings(a.id);return;
    }
    const go=()=>{
      if(a.kind==="page"&&isWorkspace(a.id))navigate(a.id);
      if(a.kind==="new")enterSession("new",undefined,()=>ipc.createSession("新会话"));
      if(a.kind==="chat"){
        if(a.idx!=null)jumpTo(a);
        enterSession(a.sid);
      }
      if(a.kind==="goal"){navigate("goals");focusGoal(a.id)}
      else if(a.kind==="tool"){navigate("chat");launch(a.id)}
    };
    if(settingsOpen)openSettings(null,go);else go();
  }
  const finder=finding?<Palette snap={snap} busy={!ready||working||pending.length>0} compact={floating}
    close={()=>find(false)} choose={chooseResult} motion={motion}/>:null;

  if (floating) return <><Capsule approval={awaitingApproval} searching={finding} onSearch={()=>find(true)} state={active?.state??"idle"} steps={active?.events.length??0}
    ready={ready} error={err} motion={motion} queued={pending.length} input={input}
    attachments={attachmentsRef.current} editor={composerRef} change={onComposerChange}
    send={send} cancel={cancel} restore={restoreFromBall} attach={pickAttachment}/>{finder}</>;

  const horizon = (<div className="toc-colophon">
          <div aria-hidden="true" className={theme === "dark" ? "horizon-stars" : "horizon-geese"}>
            {theme === "dark"
              ? HORIZON_STARS.map((star, i) =>
                  <i key={i} style={{ left: star.left, top: star.top, animationDelay: star.animationDelay }} />)
              : [[62,14,18],[43,24,14],[27,16,10]].map(([left,top,width],i) =>
                  <svg key={i} viewBox="0 0 28 14" width={width} style={{left:left+"%",top:top+"%"}}>
                    <path style={{animationDelay:-i*.64+"s"}} d="M0 1Q8 2 14 9Q20 2 28 5Q19 5 15 13Q13 14 12 11Q9 5 0 1"/>
                  </svg>)}
          </div>
          <InkSun dark={theme === "dark"} onToggle={toggleThemeFromSun} />
        </div>);
  const windowControls = <WindowControls onError={setErr} onFloat={() => void setCapsuleMode(true)} />;
  return (
    <div className="app-shell" data-launch-ready={ready || !!err}
         data-panel-covered={panelCovered ? "true" : undefined}>
      {finder}
      {sharing&&<ShareStudio messages={sharing.rows} only={sharing.only} dark={theme==="dark"} close={path=>{
        setSharing(null);
        if(path)setToast("已导出到 "+path);
      }}/> }
      {(updating?(settingsOpen||page!=="chat"):!!arrival)&&<div className="us-floating">
        <UpdateScene state={updating?updater.state:{phase:"latest",arrival}} motion={motion} dark={theme==="dark"}/>
      </div>}
      <AppSidebar
        settingsOpen={settingsOpen}
        theme={theme}
        railScrollRef={railScrollRef}
        page={page}
        space={space}
        setSpace={setSpace}
        pulse={pulse}
        navigate={navigate}
        find={find}
        snap={snap}
        sessions={sessions}
        ready={ready}
        busy={busy}
        setErr={setErr}
        enterSession={enterSession}
        sessionLabel={sessionLabel}
        setDialog={setDialog}
        pins={pins}
        setPins={setPins}
        navFlags={navFlags}
        offlineDemo={offlineDemo}
        openSettings={openSettings}
        horizon={horizon}
      />

      <div className="main-col" {...(settingsOpen?{inert:""}:{})}>
        <div className="window-drag-strip" data-tauri-drag-region aria-hidden="true" />
        {!settingsOpen&&windowControls}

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

        {modelAlert && (
          <div className="model-alert-bar" role="alert">
            <span>⚠ {modelAlert}</span>
            <button type="button" onClick={() => { setModelAlert(""); openSettings("model"); }}>
              查看模型
            </button>
            <button type="button" aria-label="关闭模型提醒" onClick={() => setModelAlert("")}>×</button>
          </div>
        )}

        {page === "chat" && (
          <DeliveryContext.Provider value={{view:delivery,choose,revert}}>
          <QueueContext.Provider value={{...queueView,act:queueAction,slot:queueSlot}}>
          <ChatLayout
            chatScrollRef={chatScrollRef}
            composerRef={composerRef}
            snap={snap}
            theme={theme}
            motion={motion}
            settingsOpen={settingsOpen}
            finding={finding}
            ready={ready}
            busy={busy}
            page={page}
            working={working}
            revealId={revealId}
            link={link}
            interrupted={interrupted}
            checkpoints={checkpoints}
            offlineDemo={offlineDemo}
            updating={updating}
            fixing={fixing}
            input={input}
            toasts={toasts}
            bypassFix={bypassFix}
            history={history}
            lastUser={lastUser}
            lastAssistantIdx={lastAssistantIdx}
            assistantByUser={assistantByUser}
            archived={archived}
            sessions={sessions}
            runs={runs}
            runList={runList}
            updater={updater}
            onChatScroll={onChatScroll}
            onChatDragStart={onChatDragStart}
            copyText={copyText}
            shareConversation={shareConversation}
            startEdit={startEdit}
            retract={retract}
            recordFeedback={recordFeedback}
            regenerate={regenerate}
            finishReveal={finishReveal}
            scrollToBottom={scrollToBottom}
            answerApproval={answerApproval}
            enterSession={enterSession}
            navigate={navigate}
            focusGoal={focusGoal}
            runTerminalCommand={runTerminalCommand}
            projectName={projectName}
            sessionLabel={sessionLabel}
            recover={recover}
            setErr={setErr}
            setSharing={setSharing}
            setInput={setInput}
            setToast={setToast}
            setFixing={setFixing}
          >
              <ComposerPanel
                motion={motion}
                working={working}
                revealId={revealId}
                theme={theme}
                busy={busy}
                ready={ready}
                fileTransfers={fileTransfers}
                input={input}
                dropActive={composerDropActive}
                fileHover={fileHover}
                readingFile={readingFile}
                queueBurst={queueBurst}
                percent={percent}
                contextLabel={contextLabel}
                contextBarRef={contextBarRef}
                modelMenuOpen={modelMenuOpen}
                setModelMenuOpen={setModelMenuOpen}
                modelOptions={modelOptions}
                snap={snap}
                agentMode={agentMode}
                agentModes={agentModes}
                permission={permission}
                composerRef={composerRef}
                attachments={attachmentsRef.current}
                commandMatches={commandMatches}
                commandTabPulling={commandTabPulling}
                commandPulse={commandPulse}
                setQueueSlot={setQueueSlot}
                showJumpBottom={showJumpBottom}
                setErr={setErr}
                onDragOver={onComposerDragOver}
                onDragLeave={onComposerDragLeave}
                onDrop={onComposerDrop}
                onPickAttachment={pickAttachment}
                onShareConversation={() => shareConversation()}
                onOpenCommandPalette={openCommandPalette}
                onComposerChange={onComposerChange}
                onFiles={addFiles}
                onSend={send}
                onCancel={cancel}
                onScrollToBottom={scrollToBottom}
              />
          </ChatLayout>
          </QueueContext.Provider>
          </DeliveryContext.Provider>
        )}

        {page==="project"&&project&&<ProjectSpace key={project.id} project={project} sessions={sessions}
          dark={theme==="dark"} motion={motion} busy={busy||!ready} current={snap?.current_id}
          enter={enterSession} create={source=>enterSession("new",source,()=>ipc.newSessionInProject(project.id))}
          edit={(kind,s)=>setDialog(kind==="rename"?{kind,sessionId:s.id,initial:s.name}:{kind,sessionId:s.id,name:s.name})}/>}
        {page === "comms" && <CommsPage />}
        {page==="goals"&&<GoalsPage snap={snap} target={goalTarget} motion={motion} dark={theme==="dark"} open={(kind,id)=>{if(kind==="project"){setSpace(id);navigate("project")}else if(kind==="session")enterSession(id);else{navigate("schedule");focusJob(id)}}}/>}
        {page === "knowledge" && <KnowledgePage dark={theme==="dark"} motion={motion} sessions={sessions} openSession={sid=>enterSession(sid)} />}
        {page === "galaxy" && <GalaxyPage target={archiveTarget} onLocated={()=>setArchiveTarget(undefined)} dark={theme==="dark"} weak={navFlags.weak} />}
        {page === "schedule" && (
          <SchedulerPage initialJob={jobTarget} onOpenSession={sid => enterSession(sid)} />
        )}
        {page === "business" && (
          <BusinessPage projects={snap?.projects ?? []} onOpenSession={sid => enterSession(sid)} />
        )}
        {pulseLayer}
      </div>

      {showMiniComposer && (
        <MiniComposer
          value={input}
          onChange={onMiniComposerChange}
          onSend={send}
          onStop={cancel}
          onAttach={() => { void pickAttachment(); }}
          busy={busy}
          ready={ready}
          motion={motion}
          queueBurst={queueBurst}
        />
      )}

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
        <SettingsPage key={settingsKey} horizon={horizon} windowControls={windowControls}
          onLocate={id=>openSettings(null,()=>{setArchiveTarget(id);setPage("galaxy")})}
          initialTarget={settingsTarget} pins={pins} onTogglePin={togglePin}
          theme={theme} onTheme={applyTheme}
          motion={motion} onMotion={next=>{
            setMotion(next);
            localStorage.setItem("yoai-chat-motion",next?"on":"off");
          }}
          onSession={sid=>openSettings(null,()=>enterSession(sid))}
          onClose={()=>openSettings(null)}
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
