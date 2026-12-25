import { listen } from "@tauri-apps/api/event";
import type { RuntimeMsg } from "../types/ipc";
import { Workspace, type Card } from "./Workspace";
import { DesktopPanel } from "./DesktopPanel";
import { panelId, selectRemoteRoom, usePanelField } from "../lib/panels";
import { Notice } from "./Notice";
import "./comms.css";
/** 通讯页：外部智能体单聊、群会话管理、自定义外部智能体接入。
 *  外部智能体点击即单聊（无需先入群）；会话可重命名 / 清空 / 删除；
 *  群可建群、拉人（含外部智能体）、移出成员、改名、删群。 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ipc } from "../lib/ipc";
import { EmptyState } from "./EmptyState";
import type {
  ChatAgentPayload, ChatEntry, ChatFileInfo, ChatStateMsg, ChatTaskCreatePayload,
  ChatTaskFilePayload, ChatTaskStatus, ConversationInfo, ExternalAgentInfo,
} from "../types/ipc";
import { ModalConfirm, ModalInput, ModalSelect } from "./Dialog";
import { InteropPanel } from "./InteropPanel";

const PHONE_TARGET = "__phone__";

type DialogState =
  | { kind: "newGroup" }
  | { kind: "addMember" }
  | { kind: "renameConv"; id: string; name: string }
  | { kind: "confirmDeleteConv"; conv: ConversationInfo }
  | { kind: "confirmClear"; conv: ConversationInfo }
  | { kind: "renameAgent"; agent: ExternalAgentInfo }
  | { kind: "confirmDeleteAgent"; agent: ExternalAgentInfo }
  | { kind: "agentForm"; agent?: ExternalAgentInfo }
  | { kind: "task" }
  | null;

const extPeerId = (agentId: string) => `ext-${agentId}`;

const TASK_STATUS_LABEL: Record<ChatTaskStatus, string> = {
  queued: "待投递",
  running: "执行中",
  waiting: "等待回信",
  done: "已完成",
  failed: "失败",
  cancelled: "已取消",
  timeout: "已超时",
};

function formatSize(size?: number): string {
  if (!size || size < 0) return "";
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / 1024 / 1024).toFixed(1)} MB`;
}

function formatDeadline(raw?: string): string {
  if (!raw) return "";
  const date = new Date(raw);
  if (Number.isNaN(date.getTime())) return raw;
  return date.toLocaleString("zh-CN", { hour12: false });
}

function readFilePayload(file: File): Promise<ChatTaskFilePayload> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = String(reader.result ?? "");
      const payload = result.split(",")[1] ?? "";
      resolve({ name: file.name, payload });
    };
    reader.onerror = () => reject(new Error(`无法读取 ${file.name}`));
    reader.readAsDataURL(file);
  });
}

function FileChips({ files, label }: { files: ChatFileInfo[]; label?: string }) {
  if (!files.length) return null;
  return (
    <div className="comms-task-files">
      {label && <span className="comms-task-files-label">{label}</span>}
      {files.map((file) => (
        <button
          key={file.id || file.path}
          type="button"
          className="comms-file-chip"
          title={`点击打开：${file.path}`}
          onClick={() => void ipc.chatOpenFile(file.path)}
        >
          <span>{file.name}</span>
          {file.size ? <small>{formatSize(file.size)}</small> : null}
        </button>
      ))}
    </div>
  );
}

function TaskDialog({
  targetName, onCancel, onSubmit,
}: {
  targetName: string;
  onCancel: () => void;
  onSubmit: (payload: Omit<ChatTaskCreatePayload, "target">) => void;
}) {
  const [title, setTitle] = useState("");
  const [text, setText] = useState("");
  const [deadline, setDeadline] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  const pickFiles = (picked: FileList | null) => {
    const list = Array.from(picked ?? []);
    if (!list.length) return;
    const next = [...files, ...list];
    if (next.length > 5) {
      setError("一次最多附带 5 个附件");
      return;
    }
    const tooBig = next.find((file) => file.size > 10 * 1024 * 1024);
    if (tooBig) {
      setError(`${tooBig.name} 超过 10 MB 上限`);
      return;
    }
    setError("");
    setFiles(next);
  };

  const submit = async () => {
    if (saving) return;
    if (!text.trim()) {
      setError("任务目标不能为空");
      return;
    }
    if (deadline) {
      const ms = new Date(deadline).getTime();
      if (Number.isNaN(ms)) {
        setError("截止时间格式无效");
        return;
      }
      if (ms <= Date.now()) {
        setError("截止时间必须晚于当前时间");
        return;
      }
    }
    setSaving(true);
    try {
      const payloads = await Promise.all(files.map(readFilePayload));
      onSubmit({
        title: title.trim() || "任务",
        text: text.trim(),
        ...(deadline ? { deadline: new Date(deadline).toISOString() } : {}),
        ...(payloads.length ? { files: payloads } : {}),
      });
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="modal-overlay" onMouseDown={(e) => { if (e.target === e.currentTarget && !saving) onCancel(); }}>
      <div className="modal-card comms-agent-form comms-task-dialog">
        <div className="modal-title">发给 {targetName} 的任务</div>
        <div className="comms-form-grid">
          <label>
            <span>任务标题</span>
            <input className="modal-input" value={title} maxLength={80} placeholder="例如：整理周报摘要"
                   onChange={(e) => setTitle(e.target.value)} />
          </label>
          <label>
            <span>任务目标</span>
            <textarea className="modal-input comms-form-area" rows={5} value={text}
                      placeholder="描述要外部智能体完成的事情；附件路径会一并交给它"
                      onChange={(e) => setText(e.target.value)} />
          </label>
          <label>
            <span>截止时间（可选）</span>
            <input className="modal-input" type="datetime-local" value={deadline}
                   onChange={(e) => setDeadline(e.target.value)} />
          </label>
          <div className="comms-task-picker">
            <span>附件（可选，最多 5 个，单个 ≤ 10 MB）</span>
            <input type="file" multiple aria-label="选择任务附件"
                   onChange={(e) => { pickFiles(e.target.files); e.target.value = ""; }} />
            {files.length > 0 && (
              <div className="comms-task-picked">
                {files.map((file, idx) => (
                  <span key={`${file.name}-${idx}`} className="comms-file-chip static">
                    <span>{file.name}</span><small>{formatSize(file.size)}</small>
                    <button type="button" aria-label={`移除 ${file.name}`}
                            onClick={() => setFiles((prev) => prev.filter((_, i) => i !== idx))}>×</button>
                  </span>
                ))}
              </div>
            )}
          </div>
          <p className="comms-form-hint">
            任务会以任务卡出现在会话里，可取消/重试；外部智能体回传的文件会自动复制到 YoAi 任务产物目录。
          </p>
        </div>
        {error && <p className="comms-form-error" role="alert">{error}</p>}
        <div className="modal-actions">
          <button type="button" onClick={onCancel} disabled={saving}>取消</button>
          <button type="button" className="primary" onClick={() => void submit()}
                  disabled={saving || !text.trim()}>
            {saving ? "发送中…" : "发送任务"}
          </button>
        </div>
      </div>
    </div>
  );
}

function AgentFormDialog({
  agent, saving, error, onCancel, onSubmit,
}: {
  agent?: ExternalAgentInfo;
  saving: boolean;
  error: string;
  onCancel: () => void;
  onSubmit: (payload: ChatAgentPayload) => void;
}) {
  const cfg = agent?.config ?? {};
  const [name, setName] = useState(agent?.name ?? "");
  const [kind, setKind] = useState<"cli" | "openai" | "bridge">(
    agent?.custom_kind === "cli" ? "cli" : agent?.custom_kind === "bridge" ? "bridge" : "openai");
  const [copied, setCopied] = useState(false);
  const mcpText = cfg.mcp ? JSON.stringify(cfg.mcp, null, 2) : "";
  const copyMcp = () => {
    if (!mcpText || !navigator.clipboard) return;
    void navigator.clipboard.writeText(mcpText).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    }).catch(() => {});
  };
  const [command, setCommand] = useState((cfg.command ?? []).join("\n"));
  const [cwd, setCwd] = useState(cfg.cwd ?? "");
  const [jsonOutput, setJsonOutput] = useState(!!cfg.json_output);
  const [baseUrl, setBaseUrl] = useState(cfg.base_url ?? "");
  const [apiKey, setApiKey] = useState("");
  const [model, setModel] = useState(cfg.model ?? "");
  const [systemPrompt, setSystemPrompt] = useState(cfg.system_prompt ?? "");
  const [maxTokens, setMaxTokens] = useState(String(cfg.max_tokens ?? 1024));
  const [timeoutS, setTimeoutS] = useState(String(agent?.timeout_s ?? 60));

  const submit = () => {
    const trimmed = name.trim();
    if (!trimmed || saving) return;
    const payload: ChatAgentPayload = {
      ...(agent ? { id: agent.id } : {}),
      name: trimmed,
      kind,
      timeout_s: Number(timeoutS) || 60,
      enabled: agent?.enabled ?? true,
    };
    if (kind === "cli") {
      payload.cli = {
        command: command.split("\n").map((line) => line.trim()).filter(Boolean),
        cwd: cwd.trim(),
        json_output: jsonOutput,
      };
    } else if (kind === "bridge") {
      payload.bridge = { type: "mcp_mailbox" };
    } else {
      payload.openai = {
        base_url: baseUrl.trim(),
        api_key: apiKey,
        model: model.trim(),
        system_prompt: systemPrompt,
        max_tokens: Number(maxTokens) || 1024,
      };
    }
    onSubmit(payload);
  };

  return (
    <div className="modal-overlay" onMouseDown={(e) => { if (e.target === e.currentTarget && !saving) onCancel(); }}>
      <div className="modal-card comms-agent-form">
        <div className="modal-title">{agent ? `编辑外部智能体 · ${agent.name}` : "新建外部智能体"}</div>
        <div className="comms-form-grid">
          <label>
            <span>显示名称</span>
            <input className="modal-input" value={name} maxLength={40} placeholder="例如：本地 Codex"
                   onChange={(e) => setName(e.target.value)} />
          </label>
          <div className="comms-form-kinds" role="radiogroup" aria-label="接入方式">
            <button type="button" role="radio" aria-checked={kind === "openai"}
                    className={kind === "openai" ? "active" : ""}
                    onClick={() => setKind("openai")}>OpenAI 兼容 API</button>
            <button type="button" role="radio" aria-checked={kind === "cli"}
                    className={kind === "cli" ? "active" : ""}
                    onClick={() => setKind("cli")}>命令行（非交互）</button>
            <button type="button" role="radio" aria-checked={kind === "bridge"}
                    className={kind === "bridge" ? "active" : ""}
                    onClick={() => setKind("bridge")}>信箱桥（MCP）</button>
          </div>
          {kind === "cli" ? (
            <>
              <label>
                <span>命令模板（每行一个参数，必须含 {"{message}"}）</span>
                <textarea className="modal-input comms-form-area" rows={4} spellCheck={false}
                          value={command} placeholder={"codex\nexec\n{message}"}
                          onChange={(e) => setCommand(e.target.value)} />
              </label>
              <div className="comms-form-row">
                <label>
                  <span>工作目录（可选）</span>
                  <input className="modal-input" value={cwd} placeholder="留空使用默认目录"
                         onChange={(e) => setCwd(e.target.value)} />
                </label>
                <label className="comms-form-check">
                  <input type="checkbox" checked={jsonOutput}
                         onChange={(e) => setJsonOutput(e.target.checked)} />
                  输出为 JSON 行（提取 text/content 字段）
                </label>
              </div>
            </>
          ) : kind === "bridge" ? (
            <>
              <p className="comms-form-hint">
                适用于 Trae CN / Qoder / MiniMax / ZCode / WorkBuddy 等纯界面客户端：把下方 MCP 配置粘贴到目标应用的 MCP 设置里，让它的 Agent 调用 yoai_mailbox_pull 取信、yoai_mailbox_reply 回信。YoAi 负责投递与收取回信，不需要端口或令牌。
              </p>
              {mcpText ? (
                <div className="comms-form-mcpblock">
                  <span>MCP 配置（复制到目标应用）</span>
                  <textarea className="modal-input comms-form-area comms-form-mcp" rows={9} readOnly
                            value={mcpText} spellCheck={false} aria-label="MCP 配置" />
                  <button type="button" className="comms-mini comms-form-copy" onClick={copyMcp}>
                    {copied ? "已复制" : "复制配置"}
                  </button>
                </div>
              ) : (
                <p className="comms-form-hint">先保存，保存后这里会生成可直接复制的 MCP 配置。</p>
              )}
            </>
          ) : (
            <>
              <label>
                <span>接口地址（Base URL）</span>
                <input className="modal-input" value={baseUrl} spellCheck={false}
                       placeholder="https://api.example.com/v1"
                       onChange={(e) => setBaseUrl(e.target.value)} />
              </label>
              <div className="comms-form-row">
                <label>
                  <span>API Key</span>
                  <input className="modal-input" type="password" autoComplete="off" spellCheck={false}
                         value={apiKey} placeholder={cfg.api_key_set ? "已保存（留空保持不变）" : "sk-..."}
                         onChange={(e) => setApiKey(e.target.value)} />
                </label>
                <label>
                  <span>模型名</span>
                  <input className="modal-input" value={model} spellCheck={false} placeholder="gpt-4o-mini"
                         onChange={(e) => setModel(e.target.value)} />
                </label>
              </div>
              <label>
                <span>系统提示词（可选）</span>
                <textarea className="modal-input comms-form-area" rows={2} value={systemPrompt}
                          placeholder="给这个外部智能体的角色设定，留空则不发送"
                          onChange={(e) => setSystemPrompt(e.target.value)} />
              </label>
              <label>
                <span>最大输出 Token</span>
                <input className="modal-input" type="number" min={16} max={32768} value={maxTokens}
                       onChange={(e) => setMaxTokens(e.target.value)} />
              </label>
            </>
          )}
          <label>
            <span>{kind === "bridge" ? "等回信超时（秒，5–600；超时后回信仍会自动回到会话）" : "超时时间（秒，5–600）"}</span>
            <input className="modal-input" type="number" min={5} max={600} value={timeoutS}
                   onChange={(e) => setTimeoutS(e.target.value)} />
          </label>
        </div>
        {error && <p className="comms-form-error" role="alert">{error}</p>}
        <div className="modal-actions">
          <button type="button" onClick={onCancel} disabled={saving}>取消</button>
          <button type="button" className="primary" onClick={submit}
                  disabled={saving || !name.trim()}>
            {saving ? "保存中…" : "保存"}
          </button>
        </div>
      </div>
    </div>
  );
}

const recentKey="yoai.comms.recent";
function recentRooms():string[]{
  try{
    const list=JSON.parse(localStorage.getItem(recentKey)??"[]");
    return Array.isArray(list)?list.filter(x=>typeof x==="string").slice(0,6):[];
  }catch{return []}
}

function Courier(){
  return <span className="comm-flight" aria-hidden="true">
    <svg viewBox="0 0 60 38" width="60" height="38" fill="currentColor">
      <g className="letter-bird">
        <path d="M8 20l5-3q3-6 10-1l8 1 16-7-5 8 7 3-15 1q-11 9-18-1z"/>
        <path className="bird-wing" d="M32 20Q26 4 12 1l5 6-6-2 7 8-5-1q6 10 19 8Z"/>
        <path fill="var(--accent)" d="M9 20l8 2-1 6-8-2z"/>
        <path stroke="var(--bg)" fill="none" d="M9 20l3 4 5-2"/>
      </g>
      <g className="letter-ship">
        <path fill="none" stroke="currentColor" d="M32 18h27M35 21h16M37 15h9"/>
        <path d="M6 19L33 8l-4 9 5 6-13-2z"/>
        <path fill="var(--bg)" d="M12 18l13-5-5 5z"/>
        <circle cx="42" cy="11" r="1.4"/><circle cx="48" cy="25" r=".9"/>
      </g>
    </svg>
  </span>;
}

export function CommsPage() {
  const [recent,remember]=useState(recentRooms);
  const [info,showInfo]=useState(()=>{try{return !localStorage.getItem("yoai.comms.intro")}catch{return true}});
  const [arrival,land]=useState<{room:string;seq:number}>();
  const list=useRef<HTMLDivElement>(null);
  const [fallback,setFallback]=useState(false);
  useLayoutEffect(()=>{
    if(!arrival)return;
    const box=list.current;
    const row=Array.from(box?.querySelectorAll<HTMLElement>("[data-room]")??[]).find(el=>el.dataset.room===arrival.room);
    setFallback(!box||!row||!!box.closest("[hidden]")||
      row.getBoundingClientRect().bottom<=box.getBoundingClientRect().top||
      row.getBoundingClientRect().top>=box.getBoundingClientRect().bottom);
  },[arrival]);
  const [unread,mark]=useState<Set<string>>(()=>new Set());
  useEffect(()=>{
    if(!arrival)return;
    const id=setTimeout(()=>land(undefined),1350);
    return ()=>clearTimeout(id);
  },[arrival]);
  const [state, setState] = useState<ChatStateMsg | null>(null);
  const [threads, setThreads] = useState<Record<string, ChatEntry[]>>({});
  const desktop=panelId.startsWith("comm-");
  const [target,setTarget]=usePanelField("comm-rooms","selection","");
  const [agentSearch,setAgentSearch]=useState("");
  const requested=useRef(false);
  function choose(id:string){
    setTip("");
    if(desktop)selectRemoteRoom(id);
    else setTarget(id);
  }
  useEffect(()=>{
    if(!target||target===PHONE_TARGET)return;
    mark(old=>{const next=new Set(old);next.delete(target);return next});
    if(desktop)return;
    const ids=[target,...recentRooms().filter(id=>id!==target)].slice(0,6);
    remember(ids);
    try{localStorage.setItem(recentKey,JSON.stringify(ids))}catch{/* session only */}
    void ipc.chatHistory(target);
  },[desktop,target]);
  const [drafts,setDrafts]=useState<Record<string,string>>({});
  const input=drafts[target]??"";
  const setInput=useCallback((text:string)=>setDrafts(prev=>({...prev,[target]:text})),[target]);
  const [search,setSearch]=useState("");
  const [tip, setTip] = useState("");
  const [expandedAgent, setExpandedAgent] = useState("");
  const [agentSaving, setAgentSaving] = useState(false);
  const [agentError, setAgentError] = useState("");
  const [dialog, setDialog] = useState<DialogState>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const targetRef = useRef("");
  useEffect(() => { targetRef.current = target; }, [target]);

  useEffect(() => {
    const receive = (m:RuntimeMsg) => {
      if (m.type === "chat.state") {
        setState(m);
        if (m.history_target) {
          if(!desktop)setThreads((prev) => ({ ...prev, [m.history_target as string]: m.history ?? [] }));
        }
        if (m.opened_target) {
          const opened = m.opened_target;
          if(!desktop || requested.current)choose(opened);
          requested.current=false;
        } else if (!desktop && targetRef.current && targetRef.current !== PHONE_TARGET && !m.conversations.some((c) => c.id === targetRef.current)) {
          setTarget("");
        }
      } else if (m.type === "chat.msg") {
        if(!m.own){
          land(prev=>({room:m.target,seq:(prev?.seq??0)+1}));
          if(m.target!==targetRef.current)mark(old=>new Set(old).add(m.target));
        }
        if(desktop)return;
        setThreads((prev) => ({
          ...prev,
          [m.target]: [...(prev[m.target] ?? []),
            {
              id: m.id, sender: m.sender, name: m.name, content: m.content, own: m.own,
              at: m.at, kind: m.kind, task: m.task, files: m.files,
            }],
        }));
      } else if (m.type === "chat.msg.updated") {
        setThreads((prev) => {
          const list = prev[m.target] ?? [];
          if (!list.some((entry) => entry.id === m.id)) return prev;
          return {
            ...prev,
            [m.target]: list.map((entry) => (
              entry.id === m.id
                ? { ...entry, task: m.task, files: m.task.files ?? entry.files }
                : entry
            )),
          };
        });
      } else if (m.type === "chat.ack") {
        if(!m.ok)requested.current=false;
        if (m.command === "chat.agent_save") {
          setAgentSaving(false);
          if (m.ok) {
            setAgentError("");
            setDialog((prev) => (prev && prev.kind === "agentForm" ? null : prev));
            setTip(m.message);
          } else {
            setAgentError(m.message || "保存失败");
          }
          return;
        }
        if (m.command === "chat.agent_test") {
          setTip(m.ok ? `✓ ${m.message}` : `✗ ${m.message}`);
          return;
        }
        if (!m.ok) setTip(`操作失败：${m.message || "未知错误"}`);
        else if (m.message) setTip(m.message);
      }
    };
    if(desktop){
      let active=true;
      const stop=listen<RuntimeMsg>("runtime://message",({payload})=>{
        if(active&&(payload.type==="chat.state"||payload.type==="chat.ack"||(panelId==="comm-rooms"&&payload.type==="chat.msg")))receive(payload);
      });
      void stop.then(()=>{if(active)void ipc.chatState()});
      return ()=>{active=false;void stop.then(off=>off())};
    }
    const off=ipc.onMessage(receive);
    void ipc.chatState();
    return off;
  }, []);

  const current = state?.conversations.find((c) => c.id === target);
  const entries = threads[target] ?? [];
  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [entries.length, target]);

  const select = (c: ConversationInfo) => choose(c.id);

  const send = useCallback(() => {
    const text = input.trim();
    if (!text || !target) return;
    void ipc.chatSend(target, text);
    setInput("");
  }, [input, target,setInput]);

  const openExternal = useCallback((e: ExternalAgentInfo) => {
    setTip("");
    if (!e.enabled) {
      setTip(`「${e.name}」已停用：展开右侧 ⋯ 后点「启用」再对话`);
      return;
    }
    requested.current=true;
    void ipc.chatOpenExternal(e.id);
  }, []);

  const peerName = useCallback((pid: string) => {
    return state?.conversations.find((c) => c.id === pid)?.name
      ?? state?.external.find((e) => extPeerId(e.id) === pid)?.name
      ?? pid;
  }, [state]);

  const memberOptions = useMemo(() => {
    if (!current || current.kind !== "group") return [];
    const inGroup = new Set(current.member_ids ?? []);
    const out: { value: string; label: string }[] = [];
    const seen = new Set<string>();
    for (const c of state?.conversations ?? []) {
      if (c.kind !== "peer" || inGroup.has(c.id) || seen.has(c.id)) continue;
      seen.add(c.id);
      out.push({ value: c.id, label: c.name });
    }
    for (const e of state?.external ?? []) {
      const pid = extPeerId(e.id);
      if (!e.enabled || inGroup.has(pid) || seen.has(pid)) continue;
      seen.add(pid);
      out.push({
        value: pid,
        label: `[${e.level}] ${e.name}${e.kind === "custom" ? " · 自建" : ""}${e.available ? "" : "（不可用）"}`,
      });
    }
    return out;
  }, [state, current]);

  const query=search.toLowerCase().trim();
  const matches=(item:{name:string})=>item.name.toLowerCase().includes(query);
  const agentQuery=agentSearch.trim().toLowerCase();
  const external = (state?.external ?? []).filter(e=>e.name.toLowerCase().includes(agentQuery));
  const conversations = (state?.conversations ?? []).filter(matches);

  const phone=<button className="comm-phone" aria-label="我的手机" aria-pressed={target===PHONE_TARGET}
    title="我的手机 · 扫码配对与远程派活" onClick={()=>choose(PHONE_TARGET)}>
    <svg width="17" height="19" viewBox="0 0 20 22" stroke="currentColor" strokeWidth="1.5" fill="none">
      <rect x="4" y="1.5" width="12" height="19" rx="3"/><path d="M8 17.5h4"/>
    </svg>
  </button>;
  const contacts=recent.flatMap(id=>state?.conversations.find(c=>c.id===id&&c.kind==="peer")??[]).slice(0,4);
  const rooms=<div className="comm-book">
        <input className="comm-search" type="search" aria-label="搜索会话" placeholder="搜索会话" value={search} onChange={e=>setSearch(e.target.value)}/>
        <div className="comms-list" ref={list}>
          {conversations.map((c) => (
            <button key={c.id} data-room={c.id}
                    className={`conv-item ${c.id === target ? "active" : ""}`}
                    title={`${c.kind === "peer" ? "单聊" : "群会话"} · ${c.id}`}
                    onClick={() => select(c)}>
              <span className="conv-mark" data-new={unread.has(c.id)}>{Array.from(c.name)[0]||"群"}
              </span>
              <span className="comm-who">{c.name}<small>{unread.has(c.id)?"新消息 · ":""}{c.kind==="peer"?"单聊":c.members+" 人群聊"}{drafts[c.id]?.trim()?" · 草稿":""}</small></span>
              {(!fallback||desktop)&&arrival?.room===c.id&&<span className="comm-landing"><Courier key={arrival.seq}/></span>}
            </button>
          ))}
          {conversations.length === 0 && (
            <EmptyState loading={!state} retry={!state?()=>void ipc.chatState():undefined} kind={query?"search":"letter"} text={!state?"正在读取通讯录…":query?"没有匹配会话":"还没有会话。"} hint={!state||query?"":"建群或选择智能体开始单聊"} />
          )}
        </div>
        {(target||desktop)&&<div className="comms-btns">
          <button onClick={() => setDialog({ kind: "newGroup" })}>建群</button>
        </div>}
  </div>;
  const agents=<div className="comm-book">
        <input className="comm-search" type="search" aria-label="搜索智能体" placeholder="搜索智能体" value={agentSearch} onChange={e=>setAgentSearch(e.target.value)}/>
        <div className="comms-label comms-ext-head">
          <span>可用 · {external.filter(e=>e.enabled&&e.available).length}</span>
          <button className="comms-mini" onClick={() => { setAgentError(""); setDialog({ kind: "agentForm" }); }}>
            ＋ 新建
          </button>
        </div>
        <div className="comms-external">
          {external.map((e) => (
            <div key={e.id} className="ext-item">
              <div className="ext-row">
                <button className={`conv-item ext ${extPeerId(e.id) === target ? "active" : ""}`}
                        title={`${e.name} · ${e.level} · ${e.kind === "custom" ? "自建" : "内置"}\n${e.enabled ? (e.available ? "可用" : "已启用但当前不可用") : "已停用"}`}
                        onClick={() => openExternal(e)}>
                  <span className={`ext-mark ${e.enabled && e.available ? "on" : ""}`}>
                    {Array.from(e.name)[0]}
                  </span>
                  <span className="comm-who">{e.name}<small>{e.enabled?(e.available?"可用":"不可用"):"已停用"}{e.kind==="custom"?" · 自建":""}</small></span>
                </button>
                <button className="ext-more" title="管理" aria-label={`管理 ${e.name}`}
                        aria-expanded={expandedAgent === e.id}
                        onClick={() => setExpandedAgent((prev) => (prev === e.id ? "" : e.id))}>
                  ⋯
                </button>
              </div>
              {expandedAgent === e.id && (
                <div className="ext-actions"><span>{e.level}</span>
                  {e.kind === "custom" ? (
                    <button onClick={() => { setAgentError(""); setDialog({ kind: "agentForm", agent: e }); }}>编辑</button>
                  ) : (
                    <button onClick={() => setDialog({ kind: "renameAgent", agent: e })}>改名</button>
                  )}
                  <button onClick={() => { setTip(`正在测试 ${e.name}…`); void ipc.chatAgentTest(e.id); }}>测试</button>
                  <button onClick={() => void ipc.chatAgentToggle(e.id, !e.enabled)}>
                    {e.enabled ? "停用" : "启用"}
                  </button>
                  {e.kind === "custom" ? (
                    <button className="danger-text" onClick={() => setDialog({ kind: "confirmDeleteAgent", agent: e })}>删除</button>
                  ) : (
                    <button onClick={() => setDialog({ kind: "confirmDeleteAgent", agent: e })}>移除</button>
                  )}
                </div>
              )}
            </div>
          ))}
          {external.length === 0 && (
            <EmptyState loading={!state} retry={!state?()=>void ipc.chatState():undefined} kind={agentQuery?"search":"letter"} text={!state?"正在读取通讯录…":agentQuery?"没有匹配智能体":"没有外部智能体。"} hint={!state||agentQuery?"":"点「＋ 新建」接入一个。"} />
          )}
          {(state?.hidden_builtin ?? 0) > 0 && (
            <button className="comms-restore" onClick={() => void ipc.chatRestoreBuiltins()}>
              恢复内置（{state?.hidden_builtin}）
            </button>
          )}
        </div>
  </div>;
  const cards:Card[]=[
    {id:"comm-rooms",title:"会话",headerAction:phone,count:conversations.length,icon:"rooms",width:316,height:500,body:rooms},
    {id:"comm-agents",title:"智能体",count:external.length,icon:"agents",width:328,height:530,body:agents},
  ];
  return (
    <>
      {desktop?<DesktopPanel card={cards.find(c=>c.id===panelId)!} notice={tip}/>:(
      <div className="comms-page comm-stage">
        <Workspace cards={cards}/>
      {target === PHONE_TARGET ? <InteropPanel /> : (
      <div className="comms-right">
        <div className="comms-target-row">
          <button className="comm-info" aria-expanded={info} aria-label="通讯说明" title="通讯说明" onClick={()=>{
            showInfo(!info);
            try{localStorage.setItem("yoai.comms.intro","1")}catch{/* session only */}
          }}>ⓘ</button>
          <div className="comms-target">{current ? current.name : "通讯"}</div>
          {fallback&&arrival&&<button className="comm-arrival" onClick={()=>{setSearch("");choose(arrival.room);land(undefined)}}>
            <Courier key={arrival.seq}/>{state?.conversations.find(c=>c.id===arrival.room)?.name??"通讯"} · 新消息
          </button>}
          {current && (
            <div className="comms-target-actions">
              <button onClick={() => setDialog({ kind: "renameConv", id: current.id, name: current.name })}>重命名</button>
              <button onClick={() => setDialog({ kind: "confirmClear", conv: current })}>清空</button>
              <button className="danger-text" onClick={() => setDialog({ kind: "confirmDeleteConv", conv: current })}>删除</button>
            </div>
          )}
        </div>
        {info&&<div className="comms-note">通讯消息不落证据、不进能力评估。要计入证据的任务请去「对话」页发送。
          <button onClick={()=>{showInfo(false);try{localStorage.setItem("yoai.comms.intro","1")}catch{/* session only */}}}>知道了</button></div>}
        {current?.kind === "group" && (
          <div className="comms-members">
            <span className="comms-members-label">成员</span><button className="comm-invite" onClick={()=>setDialog({kind:"addMember"})}>＋ 邀请成员</button>
            {(current.member_ids ?? []).length === 0 ? (
              <span className="comms-member empty">暂无成员</span>
            ) : (
              (current.member_ids ?? []).map((pid) => (
                <span key={pid} className="comms-member">
                  {peerName(pid)}
                  <button title="移出群聊" aria-label={`移出 ${peerName(pid)}`}
                          onClick={() => void ipc.chatGroupRemove(current.id, pid)}>×</button>
                </span>
              ))
            )}
          </div>
        )}
        <div className="comms-scroll" ref={scrollRef}>
          {entries.length === 0 && (
            <div className="comm-welcome">
              <svg aria-hidden="true" viewBox="0 0 240 134" fill="none" stroke="currentColor">
                <ellipse cx="120" cy="68" rx="107" ry="31" transform="rotate(-19 120 68)" strokeDasharray="1 5"/>
                <path d="M25 100Q85 24 135 61T220 30" strokeOpacity=".4"/>
                <circle cx="33" cy="91" r="4" fill="currentColor"/><circle cx="207" cy="41" r="6" fill="currentColor"/>
                <g transform="rotate(-10 120 67)" strokeWidth="2"><rect x="88" y="45" width="64" height="44" rx="6" fill="var(--bg)"/>
                  <path d="M89 49L120 71L151 49M89 86L111 65M151 86L129 65"/></g>
              </svg>
              <h3>{target?"发出第一条消息":contacts.length?"最近联系":"想和谁聊聊？"}</h3>
              {!target&&<>
                <div className="comm-recent">{contacts.map(c=><button key={c.id} onClick={()=>select(c)}>
                  <span>{Array.from(c.name)[0]}</span><small>{c.name}</small>
                </button>)}</div>
                <div className="comm-start">
                  <button onClick={()=>window.dispatchEvent(new CustomEvent("yoai:open-tool",{detail:"comm-agents"}))}>选择智能体</button>
                  <button onClick={()=>setDialog({kind:"newGroup"})}>新建群聊</button>
                </div>
              </>}
            </div>
          )}
          {entries.map((e, i) => (
            <div key={e.id || i} className={`comms-msg ${e.own ? "own" : ""}`}>
              <div className="comms-name">{e.name}</div>
              {e.task && e.kind === "task" ? (
                <div className={`comms-task-card ${e.task.status}`}>
                  <div className="comms-task-head">
                    <strong>{e.task.title}</strong>
                    <span className={`comms-task-status ${e.task.status}`}>
                      {TASK_STATUS_LABEL[e.task.status] ?? e.task.status}
                    </span>
                  </div>
                  <div className="comms-task-goal">{e.content}</div>
                  {e.task.deadline && (
                    <div className="comms-task-meta">截止：{formatDeadline(e.task.deadline)}</div>
                  )}
                  {!!e.task.files?.length && <FileChips label="附件" files={e.task.files} />}
                  {!!e.task.artifacts?.length && <FileChips label="产物" files={e.task.artifacts} />}
                  {!!e.task.warnings?.length && (
                    <div className="comms-task-warn">{e.task.warnings.join("；")}</div>
                  )}
                  {e.task.error && <div className="comms-task-error">{e.task.error}</div>}
                  <div className="comms-task-actions">
                    {["queued", "running", "waiting"].includes(e.task.status) && (
                      <button type="button" onClick={() => void ipc.chatTaskCancel(target, e.task!.id)}>
                        取消任务
                      </button>
                    )}
                    {["failed", "cancelled", "timeout"].includes(e.task.status) && (
                      <button type="button" onClick={() => void ipc.chatTaskRetry(target, e.task!.id)}>
                        重试
                      </button>
                    )}
                  </div>
                </div>
              ) : (
                <>
                  <div className="comms-bubble">{e.content}</div>
                  {!!e.files?.length && <FileChips files={e.files} />}
                </>
              )}
            </div>
          ))}
        </div>
        {tip && <Notice onClose={()=>setTip("")}>{tip}</Notice>}
        {target&&<div className="comms-input-row">
          {current?.kind === "peer" && current.external && (
            <button type="button" className="comms-task-btn" title="发送带附件与截止时间的任务"
                    onClick={() => setDialog({ kind: "task" })}>
              发任务
            </button>
          )}
          <textarea rows={1} aria-label="输入消息" className="comms-input" value={input} placeholder="输入消息…"
                 disabled={!target}
                 onChange={(e) => setInput(e.target.value)}
                 onKeyDown={(e) => { if (e.key === "Enter"&&!e.shiftKey&&!e.nativeEvent.isComposing) { e.preventDefault(); send(); } }} />
          <button className="primary" disabled={!target || !input.trim()} onClick={send}>发送</button>
        </div>}
      </div>
      )}

      </div>)}
      {dialog?.kind === "newGroup" && (
        <ModalInput title="建群" placeholder="群名称"
                    onCancel={() => setDialog(null)}
                    onOk={(name) => { requested.current=true; void ipc.chatNewGroup(name); setDialog(null); }} />
      )}
      {dialog?.kind === "task" && current && (
        <TaskDialog
          targetName={current.name}
          onCancel={() => setDialog(null)}
          onSubmit={(payload) => {
            void ipc.chatSendTask({ target: current.id, ...payload });
            setDialog(null);
          }}
        />
      )}
      {dialog?.kind === "addMember" && (
        <ModalSelect title="邀请成员" options={memberOptions}
                     onCancel={() => setDialog(null)}
                     onOk={(value) => {
                       if (current) void ipc.chatAddMember(current.id, value);
                       setDialog(null);
                     }} />
      )}
      {dialog?.kind === "renameConv" && (
        <ModalInput title="重命名会话" initial={dialog.name} placeholder="新名称"
                    onCancel={() => setDialog(null)}
                    onOk={(name) => { void ipc.chatRename(dialog.id, name); setDialog(null); }} />
      )}
      {dialog?.kind === "confirmDeleteConv" && (
        <ModalConfirm title="删除会话"
                      text={`删除「${dialog.conv.name}」？`}
                      detail="聊天记录会一并清除，无法恢复。"
                      okLabel="删除"
                      onCancel={() => setDialog(null)}
                      onOk={() => { void ipc.chatDelete(dialog.conv.id); setDialog(null); }} />
      )}
      {dialog?.kind === "confirmClear" && (
        <ModalConfirm title="清空聊天记录"
                      text={`清空「${dialog.conv.name}」的全部消息？`}
                      detail="会话本身保留。"
                      okLabel="清空"
                      onCancel={() => setDialog(null)}
                      onOk={() => { void ipc.chatClearHistory(dialog.conv.id); setDialog(null); }} />
      )}
      {dialog?.kind === "renameAgent" && (
        <ModalInput title={`重命名「${dialog.agent.name}」`} initial={dialog.agent.name} placeholder="显示名称"
                    onCancel={() => setDialog(null)}
                    onOk={(name) => { void ipc.chatAgentRename(dialog.agent.id, name); setDialog(null); }} />
      )}
      {dialog?.kind === "confirmDeleteAgent" && (
        <ModalConfirm
          title={dialog.agent.kind === "custom" ? "删除外部智能体" : "移除内置智能体"}
          text={dialog.agent.kind === "custom"
            ? `删除「${dialog.agent.name}」？`
            : `把「${dialog.agent.name}」从列表移除？`}
          detail={dialog.agent.kind === "custom"
            ? "它的配置、单聊记录与群内成员身份会一并删除，无法恢复。"
            : "内置项只是隐藏，可随时用列表底部的「恢复内置」找回。"}
          okLabel={dialog.agent.kind === "custom" ? "删除" : "移除"}
          onCancel={() => setDialog(null)}
          onOk={() => { void ipc.chatAgentDelete(dialog.agent.id); setDialog(null); }} />
      )}
      {dialog?.kind === "agentForm" && (
        <AgentFormDialog agent={dialog.agent} saving={agentSaving} error={agentError}
                         onCancel={() => { setDialog(null); setAgentError(""); }}
                         onSubmit={(payload) => {
                           setAgentSaving(true);
                           setAgentError("");
                           void ipc.chatAgentSave(payload);
                         }} />
      )}
    </>
  );
}