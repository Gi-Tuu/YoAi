import {useNotesEnabled} from "../lib/notesExtension";
import { DeskScene } from "./DeskMark";
import { Approval } from "./Approval";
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

import { useEffect, useMemo, useRef, useState } from "react";
import { DeskMark } from "./DeskMark";
import { popOut, panelId, answerFromPanel, usePanelField } from "../lib/panels";
import { SideCards } from "./SideCards";

import { TrafficPanel } from "./workbench/TrafficPanel";
import { NotesPanel } from "./workbench/NotesPanel";
import { KeysPanel } from "./workbench/KeysPanel";
import { MemosPanel } from "./workbench/MemosPanel";
import { ipc } from "../lib/ipc";
import type { RuntimeMsg, SnapshotMsg } from "../types/ipc";
import type { RunState } from "../hooks/useTaskStream";

interface TerminalEntry {
  runId: string;
  command: string;
}

interface Props {
  onGoals?:(id?:string)=>void;
  snap?: SnapshotMsg | null;
  runs: Map<string, RunState>;
  ready: boolean;
  onRunCommand: (command: string) => string;
  onError?: (message: string) => void;
  dark?: boolean;
}

type WorkbenchView = "traffic" | "notes" | "keys" | "memos";

const WORKBENCH_TOOLS: { id: string; view: WorkbenchView; title: string; hint: string; icon: string; width: number; height: number }[] = [
  { id: "wb-traffic", view: "traffic", title: "流量", hint: "仓库访问与克隆", icon: "⇅", width: 460, height: 500 },
  { id: "wb-notes", view: "notes", title: "便利贴", hint: "待办与提醒", icon: "▤", width: 460, height: 540 },
  { id: "wb-keys", view: "keys", title: "钥匙", hint: "管理 API 密钥", icon: "⚿", width: 460, height: 520 },
  { id: "wb-memos", view: "memos", title: "备忘", hint: "速记与标签", icon: "✎", width: 440, height: 520 },
];

function renderWorkbenchBody(view: WorkbenchView) {
  switch (view) {
    case "traffic": return <TrafficPanel />;
    case "notes": return <NotesPanel />;
    case "keys": return <KeysPanel />;
    case "memos": return <MemosPanel />;
  }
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

export function ToolDock({ onGoals, snap = null, runs, ready, onRunCommand, onError }: Props) {
  const notes=useNotesEnabled();
  const [filesOpen, setFilesOpen] = useState(false);
  const [notice, setNotice] = useState("");

  useEffect(()=>{
    if(!notice)return;
    const id=window.setTimeout(()=>setNotice(""),4000);
    return ()=>window.clearTimeout(id);
  },[notice]);

  // 终端
  const [command, setCommand] = usePanelField("terminal","command","");
  const commandInput=useRef<HTMLInputElement>(null);
  const journal=useRef<HTMLDivElement>(null);
  const recall=useRef({index:-1,draft:""});
  const [filter,filterLog]=useState("");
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
    return { ...entry, elapsed:run?.endedAt!=null?Math.max(0,run.endedAt-run.startedAt):undefined, approval:run?.approval, receipt:run?.receipt, state: run?.state ?? "queued", output: [results,errors].filter(Boolean).join("\n") };
  }), [terminal, runs]);

  function editCommand(value:string){
    recall.current.index=-1;
    setCommand(value);
    commandInput.current?.focus();
  }
  function recallCommand(step:number){
    const cursor=recall.current;
    if(cursor.index===-1)cursor.draft=command;
    cursor.index=Math.min(terminal.length-1,Math.max(-1,cursor.index+step));
    setCommand(terminal[terminal.length-1-cursor.index]?.command??cursor.draft);
    requestAnimationFrame(()=>{
      const input=commandInput.current;
      if(input)input.setSelectionRange(input.value.length,input.value.length);
    });
  }
  const matching=terminalLines.filter(line=>line.approval||!filter.trim()||
    (line.command+" "+line.output).toLowerCase().includes(filter.trim().toLowerCase()));
  function submitCommand(raw=command) {
    const text = raw.trim();
    if (!text || !ready) return;
    const runId = onRunCommand(TERMINAL_HINT + text);
    setTerminal((prev) => [...prev.slice(-19), { runId, command: text }]);
    if(raw===command)setCommand("");
    filterLog("");recall.current.index=-1;
    if(journal.current)journal.current.scrollTop=0;
    setNotice(panelId ? "已提交给 YoAi" : "已提交给 YoAi；如需审批请在对话区确认。");
  }

  const toolCards = [
    { id:"delivery",title:"产物与改动",icon:"▤",width:448,height:430,dockHidden:true,body:<DeliveryPanel/> },
    { id:"queue",title:"待发送队列",icon:"≡",width:368,height:265,dockHidden:true,body:<QueueList/> },
    { id: "tools", title: "工具箱", icon: "⚒", width: 326, height: 310, body: <></> },
    ...WORKBENCH_TOOLS.filter(tool=>notes||tool.id!=="wb-notes").map(tool => ({
      id: tool.id, title: tool.title, toolHint:tool.hint, icon: tool.icon, width: tool.width, height: tool.height,
      dockHidden: true, body: renderWorkbenchBody(tool.view),
    })),
    { id: "browser", toolHint:"内置浏览器", title: "浏览器", panelTitle: "内置浏览器", icon: "◎", width: 560, height: 460, body: (
      <BrowserDesk report={setNotice}/>
    ) },
    { id: "terminal", toolHint:"运行命令", title: "终端", icon: "›_", width: 432, height: 348, body: (
      <div className="tool-terminal">
        <div className="tool-urlbar">
          <span className="cmd-mark">❯</span><input ref={commandInput} value={command} onChange={e=>editCommand(e.target.value)}
                 onKeyDown={e=>{
                   if(e.nativeEvent.isComposing)return;
                   if(e.key==="Enter")submitCommand();
                   if(e.key==="ArrowUp"||e.key==="ArrowDown"){
                     e.preventDefault();recallCommand(e.key==="ArrowUp"?1:-1);
                   }
                 }}
                 placeholder="要执行的命令（仍走审批）" aria-label="命令" />
          <button type="button" disabled={!ready || !command.trim()} onClick={()=>submitCommand()}>执行</button>
        </div>
        {!!terminal.length&&<div className="cmd-filter" data-filtered={!!filter}>
          <span>执行记录 · {matching.length}</span>
          <input aria-label="筛选命令与输出" type="search" placeholder="查找命令或输出" value={filter}
            onChange={e=>filterLog(e.target.value)}/>
          {filter&&<button title="清除筛选" onClick={()=>filterLog("")}>×</button>}
        </div>}
        <div className="tool-log" ref={journal}>
          {!terminal.length&&<div className="desk-start">
            <DeskScene kind="terminal"/>
            <strong>命令工作台</strong>
            <small>交由 YoAi 执行，沿用当前审批设置</small>
            <small>↑ ↓ 调用历史命令　·　Enter 执行</small>
          </div>}
          {!!terminal.length&&!matching.length&&<div className="tool-empty">没有匹配的执行记录</div>}
          {matching.slice().reverse().map((entry) => (
            <div key={entry.runId} className="tool-log-entry">
              <div className="cmd-actions" data-state={entry.state}>
                <span>{entry.approval?"等待审批":({done:"已完成",failed:"失败",running:"执行中",cancelled:"已取消",queued:"排队中"} as Record<string,string>)[entry.state]??entry.state}
                  {entry.elapsed!=null&&" · "+(entry.elapsed/1000).toFixed(1)+" 秒"}</span>
                <button title="填入输入框，不执行" onClick={()=>editCommand(entry.command)}>编辑</button>
                <button title="复制命令与输出" onClick={()=>void navigator.clipboard.writeText([entry.command,entry.output].filter(Boolean).join("\n")).then(()=>setNotice("已复制")).catch(()=>setNotice("复制失败"))}>复制</button>
                <button disabled={!ready||!!entry.approval||["running","queued"].includes(entry.state)} onClick={()=>submitCommand(entry.command)}>重新执行</button>
              </div>
              {panelId && <Approval item={entry.approval} receipt={entry.receipt}
                answer={allow=>entry.approval && answerFromPanel(entry.runId,allow,entry.approval.seq)}/>}
              <details open><summary className="tool-log-head">{entry.command}</summary>
                <pre>{entry.output || (["running","queued"].includes(entry.state)?"等待执行结果…":"没有返回命令输出")}</pre>
              </details>
            </div>
          ))}
        </div>
      </div>
    ) },
    { id:"reader", title:"文件预览", icon:"▧", width:480,height:440,dockHidden:true,body:<Reader/> },
    { id:"files", dockHidden:true, title:"查看文件", icon:"▤",width:520,height:460,body:<FileDesk session={snap?.current_id??""} key={snap?.current_id} ready={ready&&filesOpen} report={setNotice}/> },
  ];
  const find=(id:string)=>toolCards.find(c=>c.id===id)!;
  if(panelId==="tools"){
    find("tools").body=<div className="desk-tools">{toolCards.filter(c=>"toolHint" in c).map(c=>
      <div key={c.id}><button onClick={()=>void popOut(c.id,{width:c.width,height:c.height}).catch(e=>setNotice(String(e)))}><DeskMark id={c.id}/>{c.title}</button></div>
    )}</div>;
  }
  return <SideCards ready={ready} onGoals={onGoals} snap={snap} extraCards={[{id:"fileHub",title:"文件",body:null,width:540,height:496,tabs:[find("files"),find("reader"),find("delivery")]},...toolCards]} onFilesOpen={setFilesOpen} toolNotice={notice} />;
}
