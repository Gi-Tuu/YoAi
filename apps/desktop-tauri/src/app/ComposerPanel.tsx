import type { Dispatch, SetStateAction } from "react";
import { PaperGate } from "../components/AttachmentPaper";
import { ComposerEditor, type ComposerEditorHandle } from "../components/ComposerEditor";
import { WorkScene } from "../components/ChatDetails";
import { Glyph } from "../components/Queue";
import { SendStopControls } from "../components/SendStopControls";
import { ipc } from "../lib/ipc";
import type { AttachmentInfo, PermissionLevel, SnapshotMsg } from "../types/ipc";

export interface ComposerPanelProps {
  motion: boolean;
  working: boolean;
  revealId: string;
  theme: "light" | "dark";
  busy: boolean;
  ready: boolean;
  fileTransfers: number;
  input: string;
  dropActive: boolean;
  fileHover: boolean;
  readingFile: string;
  queueBurst: number;
  percent: number;
  contextLabel: string;
  contextBarRef: { current: HTMLButtonElement | null };
  modelMenuOpen: boolean;
  setModelMenuOpen: Dispatch<SetStateAction<boolean>>;
  modelOptions: NonNullable<SnapshotMsg["model_options"]>;
  snap: SnapshotMsg | null;
  agentMode: NonNullable<SnapshotMsg["agent_mode"]>;
  agentModes: NonNullable<SnapshotMsg["agent_modes"]>;
  permission: { level: PermissionLevel; description: string; hostWrite?: boolean };
  composerRef: { current: ComposerEditorHandle | null };
  attachments: AttachmentInfo[];
  commandMatches: ReturnType<typeof import("../lib/commands").matchSlashCommands>;
  commandTabPulling: boolean;
  commandPulse: number;
  setQueueSlot: Dispatch<SetStateAction<HTMLDivElement | null>>;
  showJumpBottom: boolean;
  setErr: (message: string) => void;
  onDragOver: React.DragEventHandler<HTMLDivElement>;
  onDragLeave: React.DragEventHandler<HTMLDivElement>;
  onDrop: React.DragEventHandler<HTMLDivElement>;
  onPickAttachment: () => void;
  onOpenCommandPalette: () => void;
  onOpenSideChat: () => void;
  onComposerChange: (text: string, activeAttachmentIds: string[]) => void;
  onFiles: (files: File[]) => void;
  onSend: () => void;
  onCancel: () => void;
  onScrollToBottom: (force?: boolean) => void;
}

export function ComposerPanel({
  motion, working, revealId, theme, busy, ready, fileTransfers, input, dropActive, fileHover, readingFile,
  queueBurst, percent, contextLabel, contextBarRef, modelMenuOpen, setModelMenuOpen, modelOptions, snap,
  agentMode, agentModes, permission, composerRef, attachments, commandMatches, commandTabPulling, commandPulse,
  setQueueSlot, showJumpBottom, setErr, onDragOver, onDragLeave, onDrop, onPickAttachment,
  onOpenCommandPalette, onOpenSideChat, onComposerChange, onFiles, onSend, onCancel, onScrollToBottom,
}: ComposerPanelProps) {
  const currentModeInfo = agentModes.find((m) => m.id === agentMode) ?? agentModes[0];
  return (
    <div className={`composer${dropActive ? " drop-target" : ""}`}
         onDragOver={onDragOver}
         onDragLeave={onDragLeave}
         onDrop={onDrop}>
      {motion && <WorkScene working={working || !!revealId} dark={theme === "dark"} />}
      <div className="composer-top-row">
        <div className="composer-tabs" role="group" aria-label="输入区工具">
          <button type="button" className="composer-tab" title="添加附件"
                  onClick={() => void onPickAttachment()} aria-label="＋ 附件"><Glyph name="attachment"/><span>＋ 附件</span></button>
          <button type="button" className={`composer-tab${commandTabPulling ? " is-pulling" : ""}`}
                  title="斜杠指令（也可直接在输入框打 /）"
                  aria-expanded={commandMatches.length > 0} onClick={onOpenCommandPalette} aria-label="指令 /"><Glyph name="command"/><span>指令 /</span></button>
          <button type="button"
                  className={`composer-tab host-write-toggle${permission.hostWrite ? " is-on" : ""}`}
                  title={permission.hostWrite
                    ? "放开写入：已开启（仅当前会话）——file_* 可直接读写 E:\\ 等宿主机绝对路径，点击关闭"
                    : "放开写入：默认关闭，仅对当前会话生效。开启后 file_create / file_patch / file_read 可读写默认工作区之外的盘符绝对路径（是否弹窗确认仍看权限档位）"}
                  aria-pressed={!!permission.hostWrite}
                  aria-label="放开写入（当前会话）"
                  onClick={() => {
                    void ipc.setHostWrite(!permission.hostWrite).catch((err) => setErr(String(err)));
                  }}>
            <Glyph name={permission.hostWrite ? "unlock" : "lock"}/>
            <span>{permission.hostWrite ? "放开写入 · 已开启（当前会话）" : "放开写入 · 已关闭（仅当前会话生效）"}</span>
          </button>
          <button type="button" className="composer-tab sidechat-tab" title="临时对话：带当前上下文快照的独立小窗，默认只读、不占任务栏、关闭即销毁（也可输入 /临时对话）" onClick={onOpenSideChat} aria-label="临时问"><Glyph name="sidechat"/><span>临时问</span></button>
        </div>
        <div className="queue-slot" ref={setQueueSlot} />
      </div>
      <PaperGate drag={dropActive && fileHover} reading={readingFile}/>
      {dropActive && !fileHover && (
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
                <span className="context-pct" title={contextLabel}>{percent ? `${percent}%` : "—"}</span>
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
                            void ipc.send({ v: 1, type: "session.set_mode", mode: e.target.value as NonNullable<SnapshotMsg["agent_mode"]> })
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
        <ComposerEditor onFiles={onFiles} ref={composerRef} attachments={attachments}
                        empty={!input}
                        text={input}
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
                            onSend();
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
          canSend={ready && !fileTransfers && !!input.trim()}
          motion={motion}
          queueBurst={queueBurst}
          onSend={onSend}
          onStop={onCancel}
        />
      </div>
      {showJumpBottom && (
        <button type="button" className="composer-bottom-tab" title="回到底部" aria-label="回到底部"
                onClick={() => onScrollToBottom(true)}>
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M12 4v13m0 0l-5-5m5 5l5-5M5 21h14" fill="none" stroke="currentColor"
                  strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </button>
      )}
    </div>
  );
}