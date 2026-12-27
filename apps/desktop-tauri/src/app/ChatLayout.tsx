import { useMemo, useEffect, useLayoutEffect, useRef, useState } from "react";
import { matchHistory } from "../lib/historyMatch";
import type { Dispatch, ReactNode, SetStateAction } from "react";
import { createPortal } from "react-dom";
import { ChatAtlas } from "../components/ChatAtlas";
import { FileGroup } from "../components/FileChanges";
import { GoalHint } from "../components/JourneyLog";
import { InterruptedBanner } from "../components/InterruptedBanner";
import { ChatReview } from "../components/MemoryReview";
import type { PageId } from "../components/PagePulse";
import { DockActivity } from "./DisplayMode";
import { ToolDock } from "../components/ToolDock";
import { UpdateBanner } from "../components/UpdateBanner";
import { BudgetNoticeBanner } from "../components/BudgetNoticeBanner";
import { Welcome } from "../components/Welcome";
import type { ComposerEditorHandle } from "../components/ComposerEditor";
import type { RunState } from "../hooks/useTaskStream";
import { ipc } from "../lib/ipc";
import type { Entry } from "../lib/folio";
import type { useUpdater } from "../lib/useUpdater";
import type { CheckpointItem, FileChangeRecord, InterruptedTurn, SnapshotMsg } from "../types/ipc";
import { ChatRun, HistoryRun, UserMessage } from "./chatRuns";

type HistoryRow = SnapshotMsg["history"][number];

const INITIAL_VISIBLE_COUNT = 40;
const HISTORY_PAGE_STEP = 30;

export interface ChatLayoutProps {
  children: ReactNode;
  chatScrollRef: { current: HTMLDivElement | null };
  composerRef: { current: ComposerEditorHandle | null };
  snap: SnapshotMsg | null;
  theme: "light" | "dark";
  motion: boolean;
  settingsOpen: boolean;
  finding: boolean;
  ready: boolean;
  busy: boolean;
  page: PageId;
  working: boolean;
  revealId: string;
  link: "waiting" | "queued" | "joined" | "failed" | null;
  interrupted: InterruptedTurn[];
  checkpoints: CheckpointItem[];
  offlineDemo: boolean;
  updating: boolean;
  fixing: string;
  input: string;
  toasts: ReactNode;
  bypassFix: { current: string };
  history: HistoryRow[];
  lastUser: HistoryRow | undefined;
  lastAssistantIdx: number;
  assistantByUser: Map<number, number>;
  archived: [string, FileChangeRecord[]][];
  sessions: SnapshotMsg["sessions"];
  runs: Map<string, RunState>;
  runList: RunState[];
  updater: ReturnType<typeof useUpdater>;
  onChatScroll: () => void;
  onChatDragStart: React.DragEventHandler<HTMLDivElement>;
  copyText: (text: string) => void | Promise<boolean>;
  shareConversation: (only?: number) => void;
  startEdit: (index: number, initial: string) => void;
  onFork: (index: number) => void;
  retract: (index: number) => void;
  recordFeedback: (kind: string, text: string) => void;
  regenerate: (index: number, input: string) => void;
  finishReveal: () => void;
  scrollToBottom: (force?: boolean) => void;
  answerApproval: (runId: string, allow: boolean, seq: number) => void;
  enterSession: (id: string, source?: HTMLElement) => void;
  navigate: (next: PageId, source?: HTMLElement) => void;
  focusGoal: (id?: string) => void;
  runTerminalCommand: (input: string, runId?: string) => string;
  projectName: (id?: string) => string | undefined;
  sessionLabel: (session: { name: string; created_at?: string }) => string;
  recover: (item: InterruptedTurn | CheckpointItem) => void;
  setErr: (message: string) => void;
  setSharing: Dispatch<SetStateAction<{ rows: Entry[]; only?: number } | null>>;
  setInput: Dispatch<SetStateAction<string>>;
  setToast: (message: string) => void;
  setFixing: (value: string) => void;
}

export function ChatLayout(props: ChatLayoutProps) {
  const {
    children, chatScrollRef, composerRef, snap, theme, motion, settingsOpen, finding, ready, busy, page, working,
    revealId, link, interrupted, checkpoints, offlineDemo, updating, fixing, input, toasts, bypassFix, history,
    lastUser, lastAssistantIdx, assistantByUser, archived, sessions, runs, runList, updater, onChatScroll,
    onChatDragStart, copyText, shareConversation, startEdit, retract, recordFeedback, regenerate, finishReveal,
    scrollToBottom, answerApproval, enterSession, navigate, focusGoal, runTerminalCommand, projectName, onFork,
    sessionLabel, recover, setErr, setSharing, setInput, setToast, setFixing,
  } = props;

  const thinking = useMemo(() => matchHistory(history, snap?.thinking_log), [history, snap?.thinking_log]);
  const liveOffset = (i: number) => history.length + runList.slice(0, i).reduce(
    (n, r) => n + (r.finalText && r.state === "done" ? 2 : 1), 0);

  // 历史消息渲染窗口化：默认只挂载末尾 40 条，向上滚动到顶或点击顶部条时向前扩页。
  // 注意 history/thinking/lastAssistantIdx/shareConversation 均按完整数组原始下标对齐。
  const [visibleCount, setVisibleCount] = useState(INITIAL_VISIBLE_COUNT);
  const pendingAdjust = useRef<{ height: number; top: number } | null>(null);
  const lastAutoLoadAt = useRef(0);
  useEffect(() => {
    pendingAdjust.current = null;
    setVisibleCount(INITIAL_VISIBLE_COUNT);
  }, [snap?.current_id]);
  const startIdx = Math.max(0, history.length - visibleCount);
  const hiddenCount = startIdx;

  const loadEarlier = (count: number = HISTORY_PAGE_STEP) => {
    const el = chatScrollRef.current;
    if (el) pendingAdjust.current = { height: el.scrollHeight, top: el.scrollTop };
    setVisibleCount((c) => Math.min(history.length, c + count));
  };
  useLayoutEffect(() => {
    const adj = pendingAdjust.current;
    const el = chatScrollRef.current;
    if (!adj || !el) return;
    pendingAdjust.current = null;
    el.scrollTop = adj.top + (el.scrollHeight - adj.height);
  });
  const handleHistoryScroll = () => {
    onChatScroll();
    const el = chatScrollRef.current;
    if (!el || pendingAdjust.current || hiddenCount <= 0) return;
    const now = Date.now();
    if (el.scrollTop < 90 && now - lastAutoLoadAt.current > 350) {
      lastAutoLoadAt.current = now;
      loadEarlier(HISTORY_PAGE_STEP);
    }
  };

  useEffect(()=>{
    const log=chatScrollRef.current;
    const shell=log?.closest<HTMLElement>(".app-shell");
    if(!log||!shell||settingsOpen||finding)return;
    let last=0,travel=0,timeout=0;
    const reset=()=>{delete shell.dataset.reading;travel=0;clearTimeout(timeout)};
    function read(e:WheelEvent){
      if(!log||!shell||e.ctrlKey||log.scrollHeight<log.clientHeight*1.6)return;
      const now=performance.now();
      if(now-last>750)travel=0;
      last=now;
      travel+=Math.abs(e.deltaY)*(e.deltaMode?16:1);
      if(log.scrollTop+log.clientHeight>=log.scrollHeight-3&&e.deltaY>0){reset();return}
      if(travel>240)shell.dataset.reading="true";
      clearTimeout(timeout);timeout=window.setTimeout(reset,6000);
    }
    log.addEventListener("wheel",read,{passive:true});
    shell.addEventListener("pointerdown",reset);
    shell.addEventListener("keydown",reset);
    return ()=>{reset();log.removeEventListener("wheel",read);shell.removeEventListener("pointerdown",reset);shell.removeEventListener("keydown",reset)};
  },[chatScrollRef,settingsOpen,finding,snap?.current_id]);
  return (
    <main className="chat-layout">
      <div className="chat-col">
        <ChatAtlas viewport={chatScrollRef} session={snap?.current_id ?? ""} history={snap?.history}
                   dark={theme === "dark"} motion={motion} enabled={!settingsOpen && !finding} onError={setErr}>
        <div id="chat-log" className="chat-scroll" ref={chatScrollRef} onScroll={handleHistoryScroll}
             onDragStart={onChatDragStart}>
          <div className="chat-content">
          {hiddenCount > 0 && (
            <div className="history-fold-bar" data-testid="history-fold-bar">
              <span>上方已折叠 {hiddenCount} 条早期消息（当前仅加载最近 {history.length - hiddenCount} 条，减少卡顿）</span>
              <button type="button" className="ghost-btn" onClick={() => loadEarlier(HISTORY_PAGE_STEP)}>加载更早 30 条</button>
              <button type="button" className="ghost-btn" onClick={() => loadEarlier(history.length)}>全部展开</button>
            </div>
          )}
          {(() => {
            const cur = sessions.find(s => s.id === snap?.current_id);
            if (!cur || !cur.parent_session_id) return null;
            const parent = sessions.find(s => s.id === cur.parent_session_id);
            return (
              <div className="branch-banner">
                <span>当前为分支对话{parent ? ` · 分叉自「${parent.name}」` : ""}，原对话保持不变</span>
                {parent && <button type="button" className="ghost-btn" onClick={() => enterSession(parent.id)}>切回原对话</button>}
              </div>
            );
          })()}
          {/* 历史消息（当前会话持久化历史；仅渲染窗口内片段，key 绑定底层稳定 idx 避免 prepend 重挂载） */}
          {history.slice(startIdx).map((h, k) => {
            const i = startIdx + k;
            const stableKey = h.idx !== undefined ? `h${h.idx}` : `p${h.at ?? ""}_${h.text.slice(0, 12)}_${i}`;
            if (h.role === "user") {
              const latest = !runList.length && h === lastUser && h.idx !== undefined;
              return <UserMessage latest={latest} key={stableKey} text={h.text} at={h.at}
                idx={h.idx} onCopy={copyText} onShare={() => shareConversation(i)}
                onEdit={latest ? startEdit : undefined} onRetract={latest ? retract : undefined} onFeedback={recordFeedback} />;
            }
            const think = thinking[i];
            return <HistoryRun key={stableKey} text={h.text} thinking={think} durationMs={think?.duration_ms} at={h.at}
              runTrace={h.run_trace} isError={h.is_error}
              idx={h.idx} canRegenerate={!runList.length && i === lastAssistantIdx}
              onCopy={copyText} onShare={() => shareConversation(i)} onRegenerate={regenerate}
              onFork={onFork} onFeedback={recordFeedback} />;
          })}
          <Welcome key={snap?.current_id} active={!runList.length && !snap?.history?.length}
                   dark={theme === "dark"} motion={motion}>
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
          </Welcome>
          {!!archived.length && <details className="delivery-history">
            <summary>会话文件 · {archived.length} 组</summary>
            {archived.map(([id, records]) => <FileGroup key={id} records={records} inline motion={motion}/>)}
          </details>}
          {runList.map((run, ri) => (
            <div key={run.runId} data-turn={run.runId}>
              <UserMessage latest={ri===runList.length-1} text={run.input} at={run.startedAt} idx={run.historyIndex}
                onCopy={copyText} onShare={() => shareConversation(liveOffset(ri))}
                onEdit={run === runList[runList.length - 1] && !working && run.historyIndex !== undefined ? startEdit : undefined}
                onRetract={run === runList[runList.length - 1] && !working ? retract : undefined}
                onFeedback={recordFeedback} />
              <ChatRun motion={motion} assistantIndex={run.historyIndex == null ? undefined : assistantByUser.get(run.historyIndex)} run={run} revealing={motion && run.runId === revealId}
                       finish={finishReveal} follow={scrollToBottom}
                       canRegenerate={ri === runList.length - 1}
                       onCopy={copyText} onShare={text => run.state === "done" ? shareConversation(liveOffset(ri) + 1) : setSharing({ rows: [{ role: "assistant", text }] })} onRegenerate={regenerate} onFork={onFork}
                       onFeedback={recordFeedback}
                       onApproval={answerApproval} />
              {snap && ri === runList.length - 1 && !working && run.state === "done" && run.finalText &&
                !run.events.some(e => ["error", "permission_denied", "budget_exceeded"].includes(e.name)) &&
                <GoalHint snap={snap} input={run.input} reply={run.finalText} run={run.runId} files={run.fileChanges} dark={theme === "dark"} motion={motion} />}
            </div>
          ))}
          </div>
        </div>
        </ChatAtlas>

        <BudgetNoticeBanner />
        <InterruptedBanner
          items={interrupted}
          checkpoints={checkpoints}
          currentSessionId={snap?.current_id ?? ""}
          busy={!ready || runList.some((run) => run.state === "running" || run.state === "queued")}
          link={link} motion={motion} onResend={recover}
          onResume={recover}
          onSwitch={sid => enterSession(sid)}
          onDismiss={(runId) => { void ipc.dismissInterrupted(runId).catch((e) => setErr(String(e))); }}
          onDismissCheckpoint={(id) => { void ipc.dismissCheckpoint(id).catch((e) => setErr(String(e))); }}
        />
        {(!updating || !settingsOpen) && <UpdateBanner dark={theme === "dark"} motion={motion}
          state={updater.state}
          onInstall={() => { void updater.installUpdate(); }}
          onDismiss={updater.dismissUpdate}
          onSkip={updater.skipVersion}
        />}
        {offlineDemo && (
          <div className="offline-demo-banner" role="status" aria-label="模型配置提示">
            <strong>离线演示模式</strong>
            <span>当前未配置真实模型网关，回复由本地演示模型生成，不代表真实 AI 能力。请参照 .env.example 配置你自己的网关。</span>
          </div>
        )}
        {toasts}
        {fixing && createPortal(<ChatReview text={fixing} project={sessions.find(s => s.id === snap?.current_id)?.project_id}
          dark={theme === "dark"} motion={motion} close={() => {
            bypassFix.current = fixing; setFixing(""); setToast("内容已保留，再次发送将作为普通对话。");
          }} done={() => {
            if (input.trim() === fixing) { composerRef.current?.clear(); setInput(""); }
            setFixing(""); setToast("已纠正记忆，未向模型发送。");
          }} />, document.body)}
        {children}
      </div>
      <div className="right-rail">
        <DockActivity.Provider value={runList}><ToolDock onGoals={id => { navigate("goals"); focusGoal(id); }} snap={snap} runs={runs} ready={ready} onRunCommand={runTerminalCommand} onError={setErr} dark={theme === "dark"} /></DockActivity.Provider>
      </div>
    </main>
  );
}