import { Notice } from "./Notice";
import { AboutMark } from "./AboutMark";
import { EvolutionJournal, JournalArt } from "./EvolutionJournal";
import { ChannelSettings } from "./ChannelSettings";
import { SearchSettings } from "./SearchSettings";
import { OrbitScroll } from "./OrbitScroll";
import { useEffect, useId, useRef, useMemo, useState, type CSSProperties, type ReactNode } from "react";
import { invoke } from "@tauri-apps/api/core";
import { destinations, detailCategory, isShortcut, type Destination, type Shortcut } from "../lib/sidebar";
import { ManagementPage } from "./ManagementPage";
import type { PermissionLevel } from "../types/ipc";
import type { UpdateState } from "../lib/updater";
import { freezePage, PreviousPage } from "./PagePulse";
import "./SettingsPage.css";
import "./SettingsWorkbench.css";
import { ArchiveDesk, PermissionDesk } from "./SafetyDesk";

type SettingsPageProps = {
  horizon?:ReactNode; windowControls?:ReactNode;
  onClose: () => void;
  onLocate?:(id:string)=>void;
  initialTarget?:Destination;
  pins: Destination[];
  onTogglePin: (id:Destination)=>void;
  theme: "dark"|"light";
  onTheme: (next:"dark"|"light")=>void;
  motion: boolean;
  onMotion: (next:boolean)=>void;
  onSession: (id:string)=>void;
  modelLabel: string;
  modelCount: number;
  offlineDemo: boolean;
  schedulerOff: boolean;
  permissionLevel: PermissionLevel;
  permissionDesc: string;
  permissionDefault: PermissionLevel;
  onPermissionChange: (level: PermissionLevel) => void;
  onPermissionDefaultChange: (level: PermissionLevel) => void;
  updateState?: UpdateState;
  onCheckUpdate?: () => void;
  onInstallUpdate?: () => void;
  autoCheckUpdate?: boolean;
  onToggleAutoCheckUpdate?: (next: boolean) => void;
};

type SettingRow = {
  title: string;
  desc: string;
  control: ReactNode;
  keywords?: string;
};

type SettingCategory = {
  id: string;
  label: string;
  title: string;
  subtitle: string;
  rows: SettingRow[];
};

type BackupInfo = {
  name: string;
  kind?: string;
  created_at?: number;
  files?: number;
  bytes?: number;
  app_version?: string;
};

function fmtBytes(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return "0 B";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

function fmtWhen(ms: number): string {
  if (!Number.isFinite(ms) || ms <= 0) return "";
  const d = new Date(ms);
  if (Number.isNaN(d.getTime())) return "";
  const p = (v: number) => String(v).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

const ICONS: Record<string, ReactNode> = {
  general: <><path d="M4 7h10M18 7h2M4 17h2M10 17h10" /><circle cx="15" cy="7" r="2" /><circle cx="8" cy="17" r="2" /></>,
  model: <><path d="M12 3l2.6 5.4L20.5 9l-4.2 4.1 1 5.9L12 16.2 6.7 19l1-5.9L3.5 9l5.9-.6Z" /></>,
  permissions: <><path d="M12 3 4.5 6v5.4c0 4.6 3.2 7.6 7.5 9.1 4.3-1.5 7.5-4.5 7.5-9.1V6Z"/><path d="m9 12 2 2 4-4"/></>,
  appearance: <><circle cx="12" cy="12" r="9"/><path d="M12 3a9 9 0 0 1 0 18Z" fill="currentColor"/></>,
  extensions: <><path d="M9 3v4M15 3v4M7 7h10v5a5 5 0 0 1-10 0Z"/><path d="M12 17v4" /></>,
  channels: <><path d="M4 5.5h16v10.5H10l-4.5 3.5V16H4Z"/><path d="M8 10h8M8 12.5h5"/></>,
  experiments: <><path d="M9 3h6M10 3v6l-4.5 8.5A1.8 1.8 0 0 0 7.1 20h9.8a1.8 1.8 0 0 0 1.6-2.5L14 9V3"/><path d="M8.3 15h7.4"/></>,
  data: <><ellipse cx="12" cy="6" rx="7" ry="3"/><path d="M5 6v6c0 1.7 3.1 3 7 3s7-1.3 7-3V6M5 12v6c0 1.7 3.1 3 7 3s7-1.3 7-3v-6"/></>,
  about: <><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/></>,
};

export function SettingsGear({ onClick }: { onClick: () => void }) {
  return (
    <button className="settings-gear" aria-label="设置" title="设置" onClick={onClick}>
      <svg viewBox="0 0 24 24" aria-hidden="true" fill="currentColor">
        <g className="gear-wheel">
          {Array.from({length:8},(_,i)=><rect key={i} x="9.95" y="1" width="4.1" height="5"
            rx="1.2" transform={`rotate(${45*i} 12 12)`}/>)}
          <circle cx="12" cy="12" r="6.35" stroke="currentColor" strokeWidth="4.6" fill="none"/>
          <circle cx="12" cy="12" r="4.15" stroke="var(--gear-rim)" strokeWidth=".9" fill="none"/>
        </g>
      </svg>
    </button>
  );
}

function Switch({ checked, disabled, label, onChange }: {
  checked: boolean; disabled?: boolean; label: string; onChange: (next: boolean) => void;
}) {
  return (
    <button type="button" role="switch" aria-label={label} aria-checked={checked}
            disabled={disabled} className={`settings-switch${checked ? " is-on" : ""}`}
            onClick={() => onChange(!checked)}>
      <span aria-hidden="true" />
    </button>
  );
}

function LinkButton({ children, onClick, disabled }: { children: ReactNode; onClick: () => void; disabled?: boolean }) {
  return <button type="button" className="settings-link" onClick={onClick} disabled={disabled}>{children}</button>;
}

function NightOrbit({motion}:{motion:boolean}){
  const shade=useId();
  return <g className="night-orbit" data-motion={motion}>
    <defs>
      <radialGradient id={shade} cx=".29" cy=".15" r=".88">
        <stop stopColor="#995e45"/>
        <stop offset=".34" stopColor="#56382e"/>
        <stop offset=".77" stopColor="#251d1c"/>
        <stop offset="1" stopColor="#141314"/>
      </radialGradient>
    </defs>
    {[[47,52],[80,14],[102,29],[208,58],[225,15],[68,66],[185,8],[116,70],[89,46]].map(([x,y],i)=>
      <circle className="orbit-spark" key={i} cx={x} cy={y} r={i%3?.95:1.65} fill="currentColor"
        style={{animationDelay:-i*1.37+"s",animationDuration:3.1+i%4*.84+"s"}}/>)}
    <g transform="translate(151 40) rotate(-18)">
      {/* 轨道上半段位于球后，下半段从球前穿过。两层卫星只在左右端点交换。 */}
      <path d="M-72 0 A72 12 0 0 1 72 0" fill="none" stroke="currentColor" opacity=".56"/>
      <circle className="orbit-moon rear" r="3.7" fill="#edaf83"/>
      <circle r="28" fill={`url(#${shade}) #251d1c`} stroke="#c57e5a" strokeOpacity=".82"/>
      <path d="M72 0 A72 12 0 0 1 -72 0" fill="none" stroke="#f3c59d" strokeWidth="1.2"/>
      <circle className="orbit-moon front" r="3.7" fill="#edaf83"/>
    </g>
  </g>;
}

export function SettingsPage({ onLocate, horizon, windowControls, initialTarget="general", onClose, pins, onTogglePin, theme, onTheme, motion, onMotion, onSession, modelLabel, modelCount, offlineDemo, schedulerOff,
  permissionLevel, permissionDesc, permissionDefault, onPermissionChange, onPermissionDefaultChange,
  updateState = { phase: "idle" }, onCheckUpdate = () => {}, onInstallUpdate = () => {},
  autoCheckUpdate = true, onToggleAutoCheckUpdate = () => {} }: SettingsPageProps) {
  const stage=useRef<HTMLDivElement>(null);
  const [sweep,setSweep]=useState<{y:number;frozen:ReturnType<typeof freezePage>}|null>(null);
  function turn(source:HTMLElement){
    const area=stage.current;
    if(!area?.clientHeight||!motion||window.matchMedia?.("(prefers-reduced-motion: reduce)").matches)return;
    const rect=source.getBoundingClientRect();
    const frozen=freezePage(area);
    frozen.copy.querySelectorAll<HTMLInputElement>('input[type=password]').forEach(input=>{input.value="";input.removeAttribute("value")});
    setSweep({y:rect.top+rect.height/2-area.getBoundingClientRect().top,frozen});
  }
  const scrollRef=useRef<HTMLDivElement>(null);
  const [paired,setPaired]=useState(false);
  const [detail,setDetail]=useState<Shortcut|null>(isShortcut(initialTarget)?initialTarget:null);
  useEffect(()=>{if(!detail)setPaired(false)},[detail]);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState<string>(isShortcut(initialTarget)?detailCategory[initialTarget]:initialTarget);
  const [ready, setReady] = useState(false);
  const [autostart, setAutostart] = useState(false);
  const [windowMotion,setWindowMotion]=useState(()=>localStorage.getItem("yoai-window-motion")!=="off");
  const [closeToTray, setCloseToTray] = useState(true);
  const [dataDir, setDataDir] = useState("");
  const fixedPermission=/^(定时任务会话|消息通道会话|Plan 模式)/.test(permissionDesc);
  const [showAll,setShowAll]=useState(false);
  const [archiveReady,setArchiveReady]=useState(false);
  const [backups, setBackups] = useState<BackupInfo[]>([]);
  const [dataBusy, setDataBusy] = useState("");
  const [dataMsg, setDataMsg] = useState("");
  const [confirmRestore, setConfirmRestore] = useState("");
  useEffect(()=>{setConfirmRestore("");},[active,query]);
  const [autostartBusy, setAutostartBusy] = useState(false);
  const [closeBusy, setCloseBusy] = useState(false);
  const [appVersion, setAppVersion] = useState("");
  const [error, setError] = useState("");

  const tauri = typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if(event.key!=="Escape"||event.isComposing||event.defaultPrevented)return;
      if(document.querySelector(".finder-veil,.fc-panel,.modal-overlay,.heat-tip")||document.activeElement?.matches('.ring-list [aria-pressed="true"]'))return;
      event.stopImmediatePropagation();
      if(confirmRestore){setConfirmRestore("");return;}
      if(detail)setDetail(null);
      else onClose();
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [detail,onClose,confirmRestore]);

  useEffect(() => {
    if (!tauri) return;
    let alive = true;
    Promise.all([
      invoke<boolean>("get_autostart"),
      invoke<boolean>("get_close_behavior"),
    ]).then(([auto, close]) => {
      if (!alive) return;
      setAutostart(auto);
      setCloseToTray(close);
    }).catch((err) => {
      if (alive) setError(err instanceof Error ? err.message : String(err));
    }).finally(() => {
      if (alive) setReady(true);
    });
    invoke<string>("data_directory").then(path => { if (alive) setDataDir(path); }).catch(() => {});
    invoke<string>("app_version").then(v => { if (alive) setAppVersion(v); }).catch(() => {});
    invoke<BackupInfo[]>("list_backups").then(list => { if (alive) { setBackups(list);setArchiveReady(true); } }).catch(() => {if(alive)setError("未能读取备份列表");});
    return () => { alive = false; };
  }, [tauri]);

  const refreshBackups = async () => {
    if (!tauri) return;
    try {
      const list = await invoke<BackupInfo[]>("list_backups");
      setBackups(list);setArchiveReady(true);
    } catch { setError("备份列表刷新失败"); }
  };

  const createBackup = async () => {
    if (!tauri || dataBusy) return;
    setError("");
    setDataMsg("");
    setDataBusy("backup");
    try {
      const info = await invoke<BackupInfo>("backup_data", { label: "manual" });
      setDataMsg(`已创建备份「${info.name}」`);
      await refreshBackups();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setDataBusy("");
    }
  };

  const restoreBackup = async (name: string) => {
    if (!tauri || dataBusy) return;
    if (confirmRestore !== name) {
      setConfirmRestore(name);
      return;
    }
    setError("");
    setDataMsg("");
    setDataBusy("restore");
    setConfirmRestore("");
    try {
      await invoke<string>("restore_backup", { name });
      setDataMsg(`已恢复备份「${name}」，后台运行时已重启`);
      await refreshBackups();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setDataBusy("");
    }
  };

  const exportDiagnostics = async () => {
    if (!tauri || dataBusy) return;
    setError("");
    setDataMsg("");
    setDataBusy("diag");
    try {
      const path = await invoke<string>("export_diagnostics");
      setDataMsg(`诊断包已导出：${path}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setDataBusy("");
    }
  };

  const openDataDir = async () => {
    setError("");
    try {
      await invoke("open_data_directory");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const changeAutostart = async (next: boolean) => {
    if (autostartBusy) return;
    setAutostartBusy(true);
    setError("");
    try {
      const actual = await invoke<boolean>("set_autostart", { enabled: next });
      setAutostart(actual);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setAutostartBusy(false);
    }
  };

  const changeCloseBehavior = async (next: boolean) => {
    if (closeBusy) return;
    setCloseBusy(true);
    setError("");
    try {
      const actual = await invoke<boolean>("set_close_behavior", { closeToTray: next });
      setCloseToTray(actual);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setCloseBusy(false);
    }
  };

  const categories: SettingCategory[] = useMemo(() => [
    {
      id: "general", label: "通用", title: "通用", subtitle: "侧边栏、启动与窗口行为",
      rows: [
        {
          title: "侧边栏固定入口",
          desc: "点选入口即可固定或取消。在侧栏拖动可调整顺序。",
          keywords: "侧栏 导航 快捷方式 固定 取消 模型 用量 MCP 技能 元策略 边界",
          control: <div className="settings-pins">
            {destinations.map(item=>{
              const rank=pins.indexOf(item.id);
              return <button type="button" key={item.id} aria-label={"固定"+item.label} aria-pressed={rank>=0}
                title={rank>=0?"取消固定"+item.label:"固定"+item.label} onClick={()=>onTogglePin(item.id)}>
                <span aria-hidden="true">{rank>=0?rank+1:"＋"}</span>{item.label}
              </button>;
            })}
          </div>,
        },
        {
          title: "开机自启（托盘后台）",
          desc: schedulerOff?"登录 Windows 后静默启动到托盘。定时任务已被 YOAI_SCHEDULER=0 关闭。":"登录 Windows 后静默启动到托盘，定时任务和事件监听随之上线。",
          keywords: "startup autostart 自启动",
          control: <Switch checked={autostart} disabled={!tauri || !ready || autostartBusy}
                           label="开机自启" onChange={next => void changeAutostart(next)} />,
        },
        {
          title: "关闭主窗口时",
          desc: closeToTray
            ? "收进托盘继续运行：对话、定时任务和事件监听不会中断；托盘菜单可唤回或退出。"
            : "直接退出 YoAi：进行中的任务会中断，下次启动会提示被打断的内容。",
          keywords: "close tray exit 关闭 托盘 退出",
          control: <select className="settings-select" aria-label="关闭主窗口时的行为"
              value={String(closeToTray)} disabled={!tauri || !ready || closeBusy}
              onChange={e => void changeCloseBehavior(e.target.value === "true")}>
            <option value="true">收进托盘继续运行</option>
            <option value="false">直接退出 YoAi</option>
          </select>,
        },
      ],
    },
    {
      id: "appearance", label: "外观与动效", title: "外观与动效", subtitle: "主题、对话与窗口动画",
      rows: [
        {
          title: "主题", desc: "也可以点击主窗口左下角的太阳或星球切换。",
          keywords: "深色 暗色 浅色 亮色 水墨 星夜",
          control: <div className="settings-themes">
            <button aria-pressed={theme==="light"} onClick={()=>onTheme("light")}>水墨</button>
            <button aria-pressed={theme==="dark"} onClick={()=>onTheme("dark")}>星夜</button>
          </div>,
        },
        {
          title:"对话动效", desc:"控制消息入场、逐字显示、输入框与发送按钮动画。",
          keywords:"竹子 逐字 星点 动画",
          control:<Switch label="对话动效" checked={motion} onChange={onMotion}/>,
        },
        {
          title: "开屏与关闭动画",
          desc: "启动时让太阳或星球落入左下角，关闭时收回界面。按 Esc 或点击可跳过开屏。",
          keywords: "启动 动效 开屏 动画 motion",
          control: <Switch checked={windowMotion} label="开屏与关闭动画" onChange={next=>{
            localStorage.setItem("yoai-window-motion",next?"on":"off");
            setWindowMotion(next);
          }} />,
        },
      ],
    },
    {
      id: "model", label: "模型与用量", title: "模型与用量", subtitle: "默认模型、供应商与运行成本",
      rows: [
        {
          title: "当前模型",
          desc: offlineDemo
            ? "还没有配置真实模型，当前使用离线演示模型；回答会比较简单。"
            : "点击输入框左侧的上下文进度条即可切换模型。",
          keywords: "model 默认 模型 供应商",
          control: <span className="settings-value">
            {offlineDemo && <i className="settings-dot warn" aria-hidden="true" />}
            {modelLabel || "尚未配置"}
          </span>,
        },
        {
          title: "供应商与模型配置",
          desc: `已保存 ${modelCount} 个模型。管理供应商、密钥和默认模型。`,
          keywords: "provider api key 供应商 密钥",
          control: <LinkButton onClick={() => setDetail("model")}>打开模型配置 →</LinkButton>,
        },
        {
          title: "用量与成本",
          desc: "查看用量趋势、调用耗时和成本估算，设置每日预算提醒。",
          keywords: "usage cost token budget 用量 成本 预算 统计",
          control: <LinkButton onClick={() => setDetail("usage")}>打开用量 →</LinkButton>,
        },
      ],
    },
    {
      id: "permissions", label: "权限与安全", title: "权限与安全", subtitle: "工具调用与审批方式",
      rows: [
        {
          title: "当前会话权限档位",
          desc: `${permissionDesc || "控制当前会话中工具调用的审批方式"}；只影响当前会话，新会话沿用默认档位。`,
          keywords: "permission policy 权限 审批 工具 readonly smart manual full",
          control: <select className="settings-select" aria-label="当前会话权限档位" disabled={fixedPermission}
              value={permissionLevel} onChange={e => onPermissionChange(e.target.value as PermissionLevel)}>
            <option value="readonly">只读访问</option>
            <option value="smart">智能确认</option>
            <option value="manual">手动确认</option>
            <option value="full">完全访问</option>
          </select>,
        },
        {
          title: "新会话默认档位",
          desc: "新开会话的初始权限档位；已有会话保持各自保存的档位，不受影响。",
          keywords: "default permission policy 默认 权限 新会话 初始",
          control: <select className="settings-select" aria-label="新会话默认权限档位"
              value={permissionDefault} onChange={e => onPermissionDefaultChange(e.target.value as PermissionLevel)}>
            <option value="readonly">只读访问</option>
            <option value="smart">智能确认</option>
            <option value="manual">手动确认</option>
            <option value="full">完全访问</option>
          </select>,
        },
      ],
    },
    {
      id: "extensions", label: "工具与扩展", title: "工具与扩展", subtitle: "管理外部工具与技能包",
      rows: [
        {
          title: "MCP 扩展",
          desc: "管理 stdio / Streamable HTTP / SSE 外部工具；当前暂不支持 OAuth。",
          keywords: "mcp tools 工具 扩展",
          control: <LinkButton onClick={() => setDetail("mcp")}>打开 MCP →</LinkButton>,
        },
        {
          title: "技能包",
          desc: "安装和管理本地或远程技能包，按需启用脚本和资源。",
          keywords: "skill 技能 插件",
          control: <LinkButton onClick={() => setDetail("skill")}>打开技能 →</LinkButton>,
        },
        {
          title: "联网搜索",
          desc: "默认 Tavily Keyless；支持自建 SearXNG 与 Serper / Brave / Exa 多源聚合、去重重排，以及 Jina Reader 正文补抓。",
          keywords: "search web 搜索 web_search web_fetch tavily searxng serper brave exa jina 搜索源",
          control: <span className="settings-value">在下方配置</span>,
        },
      ],
    },
    {
      id: "channels", label: "消息通道", title: "消息通道", subtitle: "在聊天工具里给 YoAi 派任务、收通知、点审批",
      rows: [
        {
          title: "消息通道",
          desc: "Telegram 双向对话（内联按钮审批）+ 飞书 / 钉钉 / 企业微信 / Discord 群机器人推送桌面任务通知。",
          keywords: "channel telegram tg bot feishu 飞书 dingtalk 钉钉 wecom 企业微信 企微 discord 微信 qq im 通道 机器人 推送 webhook 审批",
          control: <span className="settings-value">在消息通道页设置</span>,
        },
      ],
    },
    {
      id: "experiments", label: "进化管理", title: "进化管理", subtitle: "追踪分支来源、验证结果和当前状态",
      rows: [
        {
          title: "元策略与自我进化",
          desc: "查看进化阈值与版本历史，生成或批准策略提案。",
          keywords: "rsi meta evolution 进化 元策略 候选 分支 验证 时间线",
          control: <LinkButton onClick={() => setDetail("meta")}>打开元策略 →</LinkButton>,
        },
        {
          title: "能力边界",
          desc: "查看各项能力的样本量与薄弱项，也可以从星球页进入。",
          keywords: "galaxy boundary 星球 边界 进化",
          control: <LinkButton onClick={() => setDetail("boundary")}>打开能力边界 →</LinkButton>,
        },
      ],
    },
    {
      id: "data", label: "数据与隐私", title: "数据与隐私", subtitle: "本地存储位置",
      rows: [
        {
          title: "数据目录",
          desc: "会话、记忆、配置和定时任务记录都保存在本机此目录；升级应用不会清空。",
          keywords: "data storage backup path 数据 目录 备份 存储",
          control: <div className="settings-data-control">
            <span className="settings-path" title={dataDir || undefined}>{dataDir || "读取中…"}</span>
            <LinkButton onClick={() => void openDataDir()} disabled={!tauri}>打开文件夹 →</LinkButton>
          </div>,
        },
        {
          title: "备份与恢复",
          desc: "会话、记忆、配置和任务记录打包快照保存在数据目录旁的 backups 中；恢复前会自动再备份当前数据。",
          keywords: "backup restore snapshot 备份 恢复 回滚",
          control: <LinkButton onClick={() => void createBackup()} disabled={!tauri || !!dataBusy}>
            {dataBusy === "backup" ? "备份中…" : "立即备份 →"}
          </LinkButton>,
        },
        {
          title: "最近备份",
          desc: !archiveReady?"尚未读取本机备份列表。":backups.length > 0 ? `共 ${backups.length} 份；恢复会重启后台运行时。` : "还没有备份，建议在升级或改配置前先点一次「立即备份」。",
          keywords: "backup restore history 备份 记录 恢复",
          control: backups.length === 0
            ? <span className="settings-value">{archiveReady?"暂无":"未读取"}</span>
            : <div className="settings-backup-list">
              {(showAll?backups:backups.slice(0, 3)).map((b) => (
                <div key={b.name} className="settings-backup-item">
                  <span className="settings-backup-meta" title={b.name}>
                    <b>{b.kind==="pre-restore"?"恢复前自动备份":b.kind?.startsWith("pre-migration")?"升级前自动备份":"手动备份"}</b>
                    {b.created_at?fmtWhen(b.created_at):b.name}
                    <small>{b.files??0} 个文件 · {fmtBytes(b.bytes ?? 0)}{b.app_version?" · v"+b.app_version:""}</small>
                    {confirmRestore===b.name&&<strong>将使用「{b.name}」恢复本地数据。恢复前会先备份当前数据并重启后台。</strong>}
                  </span>
                  <LinkButton onClick={() => void restoreBackup(b.name)} disabled={!tauri || !!dataBusy}>
                    {confirmRestore === b.name ? "确认恢复" : "恢复"}
                  </LinkButton>
                  {confirmRestore === b.name && (
                    <LinkButton onClick={() => setConfirmRestore("")}>取消</LinkButton>
                  )}
                </div>
              ))}
              {backups.length>3&&<LinkButton onClick={()=>{setShowAll(!showAll);setConfirmRestore("")}}>{showAll?"收起":"查看全部 "+backups.length+" 份"}</LinkButton>}
            </div>,
        },
        {
          title: "诊断包",
          desc: "导出一份本地 JSON：版本、数据目录统计、备份数量、runtime 最近日志；分享前请检查日志与本地路径。",
          keywords: "diagnostics log crash 诊断 日志 崩溃",
          control: <LinkButton onClick={() => void exportDiagnostics()} disabled={!tauri || !!dataBusy}>
            {dataBusy === "diag" ? "导出中…" : "导出诊断包 →"}
          </LinkButton>,
        },
        ...(dataMsg ? [{
          title: "最近操作",
          desc: dataMsg,
          keywords: "backup restore diagnostics 最近操作",
          control: <span className="settings-value">完成</span>,
        }] : []),
        {
          title: "云端与账号",
          desc: "本地使用无需登录。使用在线模型或外部工具时，相关请求会发送给对应服务。",
          keywords: "cloud account privacy 云 账号 隐私",
          control: <span className="settings-value">本地存储</span>,
        },
      ],
    },
    {
      id: "about", label: "关于", title: "关于", subtitle: "版本、自动更新与许可",
      rows: [
        {
          title: "YoAi Desktop",
          desc: "运行在本机的个人智能体工作台；会话、记忆和配置默认保存在本机，不需要云端服务。",
          keywords: "version 版本 关于",
          control: <span className="settings-value">v{appVersion || "—"}</span>,
        },
        {
          title: "自动更新",
          desc:
            updateState.phase === "checking" ? "正在从 GitHub Releases 检查新版本…"
            : updateState.phase === "latest" ? `当前已是最新版本${appVersion ? `（v${appVersion}）` : ""}。`
            : updateState.phase === "available" ? `发现新版本 v${updateState.info?.version}（当前 v${updateState.info?.currentVersion}）。${updateState.info?.body || "下载并校验签名后自动安装。"}`
            : updateState.phase === "downloading" ? `正在下载 v${updateState.info?.version ?? ""}${typeof updateState.percent === "number" ? ` · ${updateState.percent}%` : "…"}，请保持应用打开。`
            : updateState.phase === "installing" ? `正在安装 v${updateState.info?.version ?? ""}，完成后会自动重启应用。`
            : updateState.phase === "error" ? `更新失败：${updateState.error || "请检查网络连接"}` 
            : "启动时自动检查 GitHub Releases 新版本，也可以手动检查；安装包通过签名校验后才会安装。",
          keywords: "update upgrade 升级 更新 新版本 release",
          control:
            updateState.phase === "checking" ? <span className="settings-value">检查中…</span>
            : updateState.phase === "downloading" ? <span className="settings-value">下载中…</span>
            : updateState.phase === "installing" ? <span className="settings-value">安装中…</span>
            : updateState.phase === "available" ? <LinkButton onClick={onInstallUpdate}>更新到 v{updateState.info?.version}</LinkButton>
            : updateState.phase === "error" ? (
              <LinkButton onClick={updateState.info ? onInstallUpdate : onCheckUpdate}>
                {updateState.info ? "重试更新" : "重新检查"}
              </LinkButton>
            )
            : <LinkButton onClick={onCheckUpdate}>{updateState.phase === "latest" ? "再检查一次" : "检查更新"}</LinkButton>,
        },
        {
          title: "启动时自动检查更新",
          desc: autoCheckUpdate
            ? "启动后约 2.5 秒静默检查 GitHub Releases，发现新版只在对话页顶部显示横幅，不打断正在做的事。"
            : "已关闭启动时的静默检查；仍可以在上方手动检查更新。",
          keywords: "auto update check startup 自动 检查 更新 静默",
          control: <Switch checked={autoCheckUpdate} label="启动时自动检查更新"
                           onChange={onToggleAutoCheckUpdate} />,
        },
        {
          title: "更新签名校验",
          desc:
            updateState.phase === "error" && updateState.error ? `最近一次错误：${updateState.error}`
            : "更新包用 Tauri updater 的 minisign 公钥校验，未通过校验的包不会安装；不依赖付费代码签名证书。",
          keywords: "signature minisign verify 签名 校验 安全",
          control: <span className="settings-value">已启用</span>,
        },
        {
          title: "许可证",
          desc: "可学习、研究、个人使用，不可商用。",
          keywords: "license 许可 协议",
          control: <span className="settings-value">PolyForm Noncommercial 1.0.0</span>,
        },
      ],
    },
  ], [windowMotion, autostart, autostartBusy, closeToTray, closeBusy, offlineDemo, modelLabel, modelCount, schedulerOff, ready, tauri, pins, onTogglePin, theme, onTheme, motion, onMotion,
      permissionLevel, permissionDesc, permissionDefault, onPermissionChange, onPermissionDefaultChange, dataDir,
      showAll, archiveReady, fixedPermission, backups, dataBusy, dataMsg, confirmRestore, updateState, onCheckUpdate, onInstallUpdate, appVersion,
      autoCheckUpdate, onToggleAutoCheckUpdate]);

  const q = query.trim().toLowerCase();
  const groups = useMemo(() => categories.map(category => ({
    ...category,
    rows: q
      ? category.rows.filter(row => [row.title, row.desc, row.keywords ?? ""].join(" ").toLowerCase().includes(q))
      : category.rows,
  })).filter(category => category.rows.length > 0), [categories, q]);

  const activeCategory: SettingCategory = categories.find(category => category.id === active) ?? categories[0]!;
  const navCategories: SettingCategory[] = q ? groups : categories;
  const showing: SettingCategory[] = q ? groups : [activeCategory];

  return (
    <div className="settings-page" role="dialog" aria-modal="true" aria-label="设置">
      {windowControls}
      <div className="window-drag-strip" data-tauri-drag-region aria-hidden="true" />
      <aside className="settings-nav">
        <div className="rail-scroll">
        <div className="rail-viewport" id="settings-list" ref={scrollRef}>
        <div className="settings-list-inner">
        <button type="button" className="settings-back" onClick={onClose}>← 返回应用</button>
        <label className="settings-search">
          <span className="settings-search-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"><circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.5" /></svg>
          </span>
          <input value={query} onChange={e => { setDetail(null); setQuery(e.target.value); }} placeholder="搜索设置" aria-label="搜索设置" />
        </label>
        <nav aria-label="设置分类">
          {navCategories.map(category => (
            <button key={category.id} type="button"
                    className={`settings-nav-item${!q && category.id === activeCategory.id ? " is-active" : ""}`}
                    aria-current={!q && category.id === activeCategory.id ? "page" : undefined}
                    onClick={e => {
                      if(detail||q||active!==category.id)turn(e.currentTarget);
                      setDetail(null); setQuery(""); setActive(category.id);
                    }}>
              <span className="settings-nav-icon" aria-hidden="true">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
                  {ICONS[category.id]}
                </svg>
              </span>
              <span>{category.label}</span>
              {q && <span className="settings-nav-count">{category.rows.length}</span>}
            </button>
          ))}
        </nav>
        </div>
        </div>
        <OrbitScroll viewport={scrollRef} controls="settings-list" label="设置侧栏滚动条"/>
        </div>
        {horizon}
      </aside>

      <div className="settings-stage" ref={stage}>
      {detail?<main className="settings-detail" data-pane={detail}>
        <div className="settings-detail-bar">
          <button onClick={()=>setDetail(null)}>← {q?"搜索结果":activeCategory.label}</button>
          {(detail==="usage"||detail==="model")&&<div className="settings-pair">
            <button aria-current={detail==="model"?"page":undefined} onClick={()=>{setPaired(true);setDetail("model")}}>模型</button>
            <button aria-current={detail==="usage"?"page":undefined} onClick={()=>{setPaired(true);setDetail("usage")}}>用量</button>
          </div>}
          <button aria-pressed={pins.includes(detail)} onClick={()=>onTogglePin(detail)}>
            {pins.includes(detail)?"取消固定":"固定到侧边栏"}
          </button>
        </div>
        {detail==="model"||detail==="usage"
          ? (["model","usage"] as const).map(id=>(paired||detail===id)&&<ManagementPage key={id} id={id} onSession={onSession}/>)
          : <ManagementPage id={detail} onSession={onSession}/>}
      </main>:<main className="settings-content" key={activeCategory.id}>
        <div className="settings-content-inner">
          {error && <Notice kind="error" onClose={()=>setError("")}>{error}</Notice>}
          {q && showing.length > 0 && (
            <header className="settings-head settings-search-head">
              <h1>搜索设置 · {groups.reduce((n, g) => n + g.rows.length, 0)} 项</h1>
              <p>关键词「{query.trim()}」匹配到的设置</p>
            </header>
          )}
          {showing.map((category) => (
            <section data-section={category.id} key={category.id} className={`settings-section${q ? " is-search-group" : ""}`}>
              {q ? (
                <div className="settings-group-label">{category.label}</div>
              ) : category.id==="about"? <AboutMark dark={theme==="dark"} motion={motion} version={appVersion}/> : (
                <header className="settings-head">
                  <div className="settings-illustration" aria-hidden="true">
                    <svg viewBox="0 0 250 80" fill="none">
                      {category.id==="experiments"?<JournalArt dark={theme==="dark"}/>:theme==="light"?<>
                        <circle cx="175" cy="32" r="17" fill="var(--accent)" opacity=".88"/>
                        <path fill="currentColor" opacity=".18" d="M0 76Q26 74 58 53L74 56 112 29 136 43 157 38 187 53 220 35 250 51V80H0Z"/>
                        <path fill="currentColor" opacity=".38" filter="url(#ink-edge)" d="M0 80L52 74 99 54 115 61 134 53 168 67 227 47 250 57V80Z"/>
                        <path stroke="currentColor" d="M72 26q5 0 9 4 2-4 9-6M95 17q4 0 6 3 2-3 6-4"/>
                      </>:<NightOrbit motion={motion}/>}
                    </svg>
                  </div>
                  <h1>{category.title}</h1>
                  <p>{category.subtitle}</p>
                </header>
              )}
              {!q&&category.id==="channels"?
                <ChannelSettings motion={motion}/>:
              !q&&category.id==="permissions"?
                <PermissionDesk key={permissionLevel} level={permissionLevel} initial={permissionDefault} description={permissionDesc} rows={category.rows} dark={theme==="dark"} motion={motion} fixed={fixedPermission}/>:
              !q&&category.id==="data"?
                <ArchiveDesk rows={category.rows} count={archiveReady?backups.length:null} size={archiveReady?fmtBytes(backups.reduce((n,b)=>n+(b.bytes??0),0)):"未读取"} latest={fmtWhen(backups[0]?.created_at??0)} busy={dataBusy} motion={motion}/>:
              !q&&category.id==="experiments"?
                <EvolutionJournal onLocate={onLocate} open={setDetail}/>:
              (<><div className="settings-card">
                {category.rows.filter(row=>q||category.id!=="about"||row.title!=="YoAi Desktop").map((row) => (
                  row.title==="当前模型" ? <div key={row.title} className="settings-row current-model">
                    <div className="settings-row-title">{row.title}</div>
                    <div className="settings-row-control">{row.control}</div>
                    <div className="settings-row-desc">{row.desc}</div>
                  </div> : <div key={row.title} className="settings-row">
                    <div className="settings-row-copy">
                      <div className="settings-row-title">{row.title}</div>
                      <div className="settings-row-desc">{row.desc}</div>
                    </div>
                    <div className="settings-row-control">{row.control}</div>
                  </div>
                ))}
              </div>{!q&&category.id==="extensions"&&<SearchSettings tauri={tauri}/>}</>)}
            </section>
          ))}
          {showing.length === 0 && (
            <div className="settings-empty">
              <div>没有找到匹配的设置</div>
              <button type="button" onClick={() => setQuery("")}>清空搜索</button>
            </div>
          )}
        </div>
      </main>}
      </div>
      {sweep&&<div key={active} className="page-pulse settings-sweep" aria-hidden="true"
        style={{"--wave-y":sweep.y+"px"} as CSSProperties}
        onAnimationEnd={e=>{if(e.target===e.currentTarget)setSweep(null)}}>
        <PreviousPage frozen={sweep.frozen}/><i/>
      </div>}
    </div>
  );
}