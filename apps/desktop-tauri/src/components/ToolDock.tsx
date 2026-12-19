import { FileDesk,Reader } from "./FileDesk";
import { BrowserDesk } from "./BrowserDesk";
import "./toolDesks.css";
import { DeliveryPanel } from "./FileChanges";
import { QueueList } from "./Queue";
/** 右侧工具方格：浏览器 / 终端 / 查看文件。
 *
 * 设计边界：
 * - 浏览器：iframe 内嵌 + 系统浏览器兜底（站点禁止内嵌时）；runtime 只校验 http/https。
 * - 终端：不绕过权限——命令作为普通任务交给 YoAi 调 shell_run，审批仍走对话区；
 *   面板只负责提交命令、展示该 run 的 tool_result。
 * - 查看文件：runtime 只读 fs.list/fs.read，路径限制在项目根或工作区内。
 */

import { useEffect, useMemo, useState } from "react";
import { panelId, answerFromPanel, usePanelField } from "../lib/panels";
import { SideCards } from "./SideCards";
import { useOpenCard } from "./Workspace";
import { WorkbenchEmbed, type WorkbenchView } from "./WorkbenchPage";
import { ipc } from "../lib/ipc";
import type { RuntimeMsg, SnapshotMsg } from "../types/ipc";
import type { RunState } from "../hooks/useTaskStream";

interface TerminalEntry {
  runId: string;
  command: string;
}

interface Props {
  snap?: SnapshotMsg | null;
  runs: Map<string, RunState>;
  ready: boolean;
  onRunCommand: (command: string) => string;
  onError?: (message: string) => void;
  dark?: boolean;
}

const WORKBENCH_TOOLS: { id: string; view: WorkbenchView; title: string; hint: string; icon: string; width: number; height: number }[] = [
  { id: "wb-traffic", view: "traffic", title: "流量", hint: "四仓流量监控", icon: "⇅", width: 460, height: 500 },
  { id: "wb-notes", view: "notes", title: "便利贴", hint: "待办与提醒", icon: "▤", width: 460, height: 540 },
  { id: "wb-quota", view: "quota", title: "额度", hint: "套餐剩余额度", icon: "◔", width: 420, height: 430 },
  { id: "wb-keys", view: "keys", title: "钥匙", hint: "API 钥匙库", icon: "⚿", width: 460, height: 520 },
  { id: "wb-memos", view: "memos", title: "备忘", hint: "随手记下的备忘", icon: "✎", width: 440, height: 520 },
];

function ToolsLauncher() {
  const openCard = useOpenCard();
  return <div className="tool-launcher">
    <div className="tool-launcher-head">工作工具</div>
    {WORKBENCH_TOOLS.map(tool => (
      <button key={tool.id} type="button" className="tool-launcher-item" onClick={() => openCard(tool.id)}>
        <span className="tool-launcher-icon" aria-hidden="true">{tool.icon}</span>
        <span className="tool-launcher-text"><strong>{tool.title}</strong><small>{tool.hint}</small></span>
        <span className="tool-launcher-arrow" aria-hidden="true">↗</span>
      </button>
    ))}
  </div>;
}

const TERMINAL_HINT = "请在当前工作区用 shell_run 执行下面这条命令，并把命令输出原样报告（不要改写）：\n";

function formatResult(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function ToolDock({ snap = null, runs, ready, onRunCommand, onError, dark = false }: Props) {
  const [filesOpen, setFilesOpen] = useState(false);
  const [notice, setNotice] = useState("");

  useEffect(()=>{
    if(!notice)return;
    const id=window.setTimeout(()=>setNotice(""),4000);
    return ()=>window.clearTimeout(id);
  },[notice]);

  // 终端
  const [command, setCommand] = usePanelField("terminal","command","");
  const [terminal, setTerminal] = usePanelField<TerminalEntry[]>("terminal","history",[]);

  useEffect(() => {
    const off = ipc.onMessage((msg: RuntimeMsg) => {
      if (msg.type === "browser.opened") {
        setNotice(`已在系统浏览器打开 ${msg.url}`);
      } else if (msg.type === "error" && (msg.stage === "file" || msg.stage === "browser")) {
        setNotice(msg.message);
        onError?.(msg.message);
      }
    });
    return off;
  }, [onError]);

  const terminalLines = useMemo(() => terminal.map((entry) => {
    const run = runs.get(entry.runId);
    const results = (run?.events ?? [])
      .filter((e) => e.name === "tool_result" && String(e.data.tool ?? "").includes("shell_run"))
      .map((e) => formatResult(e.data.result))
      .join("\n");
    const errors = (run?.events ?? [])
      .filter((e) => e.name === "error" || e.name === "permission_denied" || e.name === "budget_exceeded")
      .map((e) => String(e.data.error ?? e.data.reason ?? e.data.message ?? "执行出错"))
      .join("\n");
    return { ...entry, elapsed:run?.endedAt!=null?Math.max(0,run.endedAt-run.startedAt):undefined, approval:run?.approval, state: run?.state ?? "queued", output: [results,errors].filter(Boolean).join("\n") };
  }), [terminal, runs]);

  function submitCommand(raw=command) {
    const text = raw.trim();
    if (!text || !ready) return;
    const runId = onRunCommand(TERMINAL_HINT + text);
    setTerminal((prev) => [...prev.slice(-19), { runId, command: text }]);
    if(raw===command)setCommand("");
    setNotice(panelId ? "已提交给 YoAi" : "已提交给 YoAi；如需审批请在对话区确认。");
  }

  const toolCards = [
    { id:"delivery",title:"产物与改动",icon:"▤",width:448,height:430,dockHidden:true,body:<DeliveryPanel/> },
    { id:"queue",title:"待发送队列",icon:"≡",width:368,height:265,dockHidden:true,body:<QueueList/> },
    { id: "tools", title: "工具", panelTitle: "工具", icon: "⚒", width: 286, height: 332, body: <ToolsLauncher /> },
    ...WORKBENCH_TOOLS.map(tool => ({
      id: tool.id, title: tool.title, icon: tool.icon, width: tool.width, height: tool.height,
      dockHidden: true, body: <WorkbenchEmbed view={tool.view} dark={dark} />,
    })),
    { id: "browser", title: "浏览器", panelTitle: "内置浏览器", icon: "◎", width: 512, height: 428, body: (
      <BrowserDesk report={setNotice}/>
    ) },
    { id: "terminal", title: "终端", icon: "›_", width: 380, height: 300, body: (
      <div className="tool-terminal">
        <div className="tool-urlbar">
          <span className="cmd-mark">❯</span><input value={command} onChange={(e) => setCommand(e.target.value)}
                 onKeyDown={(e) => { if (e.key === "Enter"&&!e.nativeEvent.isComposing) submitCommand(); }}
                 placeholder="要执行的命令（仍走审批）" aria-label="命令" />
          <button type="button" disabled={!ready || !command.trim()} onClick={()=>submitCommand()}>执行</button>
        </div>
        <div className="tool-log">
          {terminalLines.length === 0 && <div className="tool-empty">命令沿用当前权限设置，需要审批时会提示确认。</div>}
          {terminalLines.slice().reverse().map((entry) => (
            <div key={entry.runId} className="tool-log-entry">
              <div className="cmd-actions" data-state={entry.state}>
                <span>{entry.approval?"等待审批":({done:"已完成",failed:"失败",running:"执行中",cancelled:"已取消",queued:"排队中"} as Record<string,string>)[entry.state]??entry.state}
                  {entry.elapsed!=null&&" · "+(entry.elapsed/1000).toFixed(1)+" 秒"}</span>
                <button title="复制命令与输出" onClick={()=>void navigator.clipboard.writeText([entry.command,entry.output].filter(Boolean).join("\n")).then(()=>setNotice("已复制")).catch(()=>setNotice("复制失败"))}>复制</button>
                <button disabled={!ready||!!entry.approval||["running","queued"].includes(entry.state)} onClick={()=>submitCommand(entry.command)}>重新执行</button>
              </div>
              {panelId && entry.approval && <div className="approval-box">
                <p>{entry.approval.question} <code>{entry.approval.tool}</code></p>
                <pre className="approval-detail">{entry.approval.detail}</pre>
                <button onClick={()=>answerFromPanel(entry.runId,true)}>允许执行</button>
                <button onClick={()=>answerFromPanel(entry.runId,false)}>拒绝</button>
              </div>}
              <details open><summary className="tool-log-head">{entry.command}</summary>
                <pre>{entry.output || (["running","queued"].includes(entry.state)?"等待执行结果…":"没有返回命令输出")}</pre>
              </details>
            </div>
          ))}
        </div>
      </div>
    ) },
    { id:"reader", title:"文件预览", icon:"▧", width:480,height:440,dockHidden:true,body:<Reader/> },
    { id:"files", title:"查看文件", icon:"▤",width:425,height:440,body:<FileDesk session={snap?.current_id??""} key={snap?.current_id} ready={ready&&filesOpen} report={setNotice}/> },
  ];
  return <SideCards snap={snap} extraCards={toolCards} onFilesOpen={setFilesOpen} toolNotice={notice} />;
}
