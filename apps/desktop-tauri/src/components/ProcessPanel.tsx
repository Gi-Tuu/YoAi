import {ThoughtCore} from "./ThoughtCore";
/** 可独立展开执行记录和思考内容的过程面板。 */

import { memo, useEffect, useMemo, useRef, useState } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import type { ProcEvent } from "../hooks/useTaskStream";
import { useOverlayState } from "./OverlayBar";
import type { OverlayAction, OverlayState } from "../lib/overlay";
import { controlOverlay, formatOverlayElapsed, overlayActionLabel, sendOverlaySteer } from "../lib/overlay";
import { startVoiceInput } from "../lib/voice";

const EVENT_LABELS: Record<string, string> = {
  approval_resolved:"授权决定", strategy_selected: "路由", plan_created: "制定计划", tool_call: "调用工具",
  tool_result: "工具完成", permission_asked: "请求授权", permission_denied: "拒绝授权",
  clarify_requested: "需要澄清", capability_missing: "能力缺口",
  tool_discovered: "发现工具", tool_composed: "组合工具",
  code_tool_created: "创建代码工具", code_tool_retired: "停用代码工具",
  context_compacted: "压缩上下文", memories_recalled: "召回记忆",
  subagent_completed: "子代理", model_failover: "模型切换",
  plan_revised: "修订计划", tier_changed: "切换档位",
  budget_exceeded: "预算超限", error: "出错", done: "完成",
};

function describe(e: ProcEvent): { label: string; text: string; kind: string } {
  const label = EVENT_LABELS[e.name] ?? e.name;
  const d = e.data;
  if (e.name === "model_message" && typeof d.text === "string") {
    return { label: "模型", text: "已生成回复", kind: "" };
  }
  if (e.name === "strategy_selected") return { label, text: String(d.strategy ?? ""), kind: "" };
  if (e.name === "context_compacted") {
    return { label, kind: "step", text:
      `${d.compacted_messages ?? "?"} 条早期消息 → 摘要 ${d.summary_chars ?? "?"} 字，保留最近 ${d.kept_recent_rounds ?? "?"} 轮` };
  }
  if (e.name === "subagent_completed") {
    const tools = Array.isArray(d.tool_calls) ? d.tool_calls.join("、") : "";
    const mark = d.status === "ok" ? "✓" : "✗";
    const merged = Array.isArray(d.merged_files) ? d.merged_files.length : 0;
    const iso = d.isolated ? (merged ? `［隔离·已合并 ${merged} 文件］` : "［隔离］") : "";
    return { label, kind: "step", text:
      `${mark} ${String(d.task ?? "")}（工具：${tools || "无"}）${iso}` };
  }
  if (e.name === "model_failover") {
    const role = String(d.role_label ?? "主对话");
    const from = String(d.from_name ?? d.from_id ?? "主供应商");
    const to = String(d.to_name ?? d.to_id ?? "备用供应商");
    const reason = String(d.reason ?? d.status ?? "");
    return { label, kind: "step",
      text: `${role}：${from} 调用失败 → 已自动切到 ${to}${reason ? `（${reason}）` : ""}` };
  }
  if (e.name === "tool_call") return { label, text: `${d.tool ?? ""} ${formatValue(d.arguments)}`, kind: "step" };
  if (e.name === "tool_result") return { label, text: `${d.tool ?? ""} ${formatValue(d.result ?? "")}`, kind: "result" };
  if (e.name === "error" || e.name === "permission_denied" || e.name === "budget_exceeded") {
    return { label, text: String(d.error ?? d.reason ?? d.message ?? ""), kind: "bad" };
  }
  return { label, text: formatValue(d), kind: "" };
}

function formatValue(value: unknown): string {
  return typeof value === "string" ? value : JSON.stringify(value ?? {});
}

interface Props {
  events: ProcEvent[];
  thinking: string;
  awaiting?: boolean;
  live?: boolean;
  elapsed?: number;
  start?: number;
  motion?: boolean;
  completed?: boolean;
}

const ROW_HEIGHT = 32;
const VISIBLE_ROWS = 8;

const ProcessRow = memo(function ProcessRow({ event }: { event: ProcEvent }) {
  const row = describe(event);
  return <div className={`proc-row ${row.kind}`} title={row.text}>
    <span className="proc-label">[{row.label}]</span> {row.text}
  </div>;
});

function LongProcessList({ events }: { events: ProcEvent[] }) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const virtualizer = useVirtualizer({
    count: events.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => ROW_HEIGHT,
    overscan: 8,
  });
  return (
    <div ref={scrollRef} className="process-scroll" style={{ height: ROW_HEIGHT * VISIBLE_ROWS }}>
      <div style={{ height: virtualizer.getTotalSize(), position: "relative" }}>
        {virtualizer.getVirtualItems().map((item) => {
          const event = events[item.index];
          return event && (
            <div key={item.key} data-index={item.index} ref={virtualizer.measureElement}
                 style={{ position: "absolute", inset: "0 0 auto",
                                        transform: `translateY(${item.start}px)` }}>
              <ProcessRow event={event} />
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function formatDuration(ms: number) {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  if (!seconds) return "不到 1 秒";
  return (seconds >= 60 ? Math.floor(seconds / 60) + " 分钟 " : "") + seconds % 60 + " 秒";
}

const actions: Record<string, string> = {
  file_list: "列出目录", file_read: "读取文件", file_write: "写入文件",
  list_tools: "查看可用工具", remember_fact: "记录事实", remember_event: "记录事件",
  request_capability: "申请能力", file_patch: "修改文件",
};

function RecordList({ events }: { events: ProcEvent[] }) {
  return events.length > VISIBLE_ROWS ? <LongProcessList events={events} /> :
    <div className="process-list">{events.map(event => <ProcessRow key={event.seq} event={event} />)}</div>;
}

function isToolResultFailed(data: Record<string, unknown>): boolean {
  const status = String(data.status ?? "").trim().toLowerCase();
  return data.ok === false || !!data.error ||
    (!!status && !["ok", "success", "done", "completed", "succeeded", "cached"].includes(status));
}

type FeedRow =
  | { kind: "tool"; call: ProcEvent; result?: ProcEvent }
  | { kind: "result"; result: ProcEvent }
  | { kind: "event"; event: ProcEvent };

function buildFeedRows(steps: ProcEvent[]): FeedRow[] {
  const rows: FeedRow[] = [];
  const openCalls: { rowIndex: number; tool: string }[] = [];
  for (const event of steps) {
    if (event.name === "tool_call") {
      rows.push({ kind: "tool", call: event });
      openCalls.push({ rowIndex: rows.length - 1, tool: String(event.data.tool ?? "") });
      continue;
    }
    if (event.name === "tool_result") {
      const tool = String(event.data.tool ?? "");
      let match = -1;
      for (let i = openCalls.length - 1; i >= 0; i -= 1) {
        const open = openCalls[i];
        if (!open) continue;
        const row = rows[open.rowIndex];
        if (open.tool === tool && row?.kind === "tool" && !row.result) { match = i; break; }
      }
      const matched = match >= 0 ? openCalls[match] : undefined;
      if (matched) {
        const row = rows[matched.rowIndex];
        if (row?.kind === "tool") row.result = event;
        openCalls.splice(match, 1);
        continue;
      }
    }
    rows.push(event.name === "tool_result" ? { kind: "result", result: event } : { kind: "event", event });
  }
  return rows;
}

function Plan({data}:{data:Record<string,unknown>}) {
  const source=data.steps??data.plan;
  if(typeof source==="string")return <p>{source}</p>;
  if(!Array.isArray(source))return null;
  return <ol className="route-plan">{source.map((entry,i)=>{
    const text=typeof entry==="string"?entry:entry?.title??entry?.description??entry?.task??entry?.text;
    if(typeof text!=="string")return null;
    const state=typeof entry==="string"?"":entry?.status;
    const mark=state==="done"||state==="completed"?"✓":state==="running"?"◉":state==="failed"?"!":"○";
    return <li key={i}>{mark}　{text}</li>;
  })}</ol>;
}

function ToolElapsed({ since, live }: { since: number; live: boolean }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!live) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [live, since]);
  if (!live) return null;
  const sec = Math.max(0, Math.floor((now - since) / 1000));
  return (
    <span className="progress-status" data-state={sec >= 20 ? "slow" : undefined}
          title="工具正在执行，每秒刷新已运行时长；超过 20 秒标记为耗时较长">
      {sec >= 20 ? `运行中 ${sec}s · 较慢` : `运行中 ${sec}s`}
    </span>
  );
}

function ProcessWarning({event}:{event:ProcEvent}){
  const [open,toggle]=useState(false);
  const {label,text}=describe(event);
  return <div className="route-node" data-phase="failure">
    <button type="button" className="process-toggle process-warning" aria-expanded={open}
      onClick={()=>toggle(!open)}>{label} · {open?"收起原因":"查看原因"}</button>
    {open&&<div className="run-error">{text||"执行出错"}</div>}
  </div>;
}

const ProgressFeed = memo(function ProgressFeed({ events, live, awaiting }: { events: ProcEvent[]; live: boolean; awaiting?:boolean }) {
  const [all, setAll] = useState(false);
  const rows = useMemo(() => {
    const steps = events.filter(e => EVENT_LABELS[e.name] &&
      !["strategy_selected", "tier_changed", "done"].includes(e.name));
    return buildFeedRows(steps);
  }, [events]);
  return <div className="progress-feed" data-live={live}>
    {rows.length > VISIBLE_ROWS && !all &&
      <button className="process-toggle" onClick={() => setAll(true)}>查看更早的 {rows.length - VISIBLE_ROWS} 条动态</button>}
    {(all ? rows : rows.slice(-VISIBLE_ROWS)).map(row => {
      if (row.kind === "tool") {
        const call = row.call;
        const tool = String(call.data.tool ?? "");
        const action = actions[tool] ?? tool;
        const note = call.data.progressText;
        const result = row.result;
        const failed = result ? isToolResultFailed(result.data) : false;
        const status = result ? (failed ? "failure" : "done") : "";
        const title = failed && result?.data.error ? String(result.data.error) : tool;
        return <div className="route-node" data-phase={status||(!live?"idle":awaiting?"waiting":"working")} key={call.seq}>
          {typeof note === "string" && <p>{note}</p>}
          <div className="progress-action" title={title}>
            <span aria-hidden="true" className="progress-icon">›_</span>
            <span className="progress-label">调用工具 {action}</span>
            {status
              ? <span className="progress-status" data-state={status}>{status}</span>
              : <ToolElapsed since={call.at} live={live} />}
          </div>
        </div>;
      }
      const event = row.kind === "result" ? row.result : row.event;
      const result = event.name === "tool_result";
      const failed = result && isToolResultFailed(event.data);
      const note = event.data.progressText;
      const tool = String(event.data.tool ?? "");
      const action = actions[tool] ?? tool;
      const failoverText = event.name === "model_failover"
        ? `${String(event.data.from_name ?? event.data.from_id ?? "主供应商")} → ${String(event.data.to_name ?? event.data.to_id ?? "备用供应商")}`
        : "";
      const label = result ? (failed ? "工具出错" : "工具完成") : EVENT_LABELS[event.name];
      const decision=event.name==="approval_resolved";
      if(["error","permission_denied","budget_exceeded"].includes(event.name))
        return <ProcessWarning key={event.seq} event={event}/>;
      const bad=failed||(decision&&!event.data.allow);
      return <div className="route-node" data-phase={bad?"failure":"done"} key={event.seq}>
        {typeof note === "string" && <p>{note}</p>}
        <div className="progress-action" title={result && failed && event.data.error ? String(event.data.error) : tool || failoverText}>
          <span aria-hidden="true" className="progress-icon">{result ? failed ? "!" : "↳" : "›_"}</span>
          <span className="progress-label">{decision?(event.data.allow?"已授权":"已拒绝"):label} {event.name === "model_failover" ? failoverText : action}</span>
          {result && <span className="progress-status" data-state={failed ? "failure" : "done"}>{failed ? "failure" : "done"}</span>}
        </div>
        {["plan_created","plan_revised"].includes(event.name)&&<Plan data={event.data}/>}
      </div>;
    })}

  </div>;
});

export function phaseOf(events:ProcEvent[],awaiting=false){
  if(awaiting)return {label:"等待你的授权"};
  const pending=buildFeedRows(events).reverse().find(row=>row.kind==="tool"&&!row.result);
  const last=events.at(-1);
  if(last?.name==="permission_denied"||last?.name==="error"||last?.name==="approval_resolved"&&last.data.allow===false)return {label:"思考中"};
  if(pending?.kind==="tool"){
    const name=String(pending.call.data.tool??"");
    const label=/^(web_search|multi_search|web_fetch|browser_search|search_web)$/.test(name)?"查阅资料中":
      /^(recall|memory_search|search_memory|search_memories|knowledge_search|memory_recall|remembered_facts)/.test(name)?"回忆中":
      /^file_(read|list|search|stat)/.test(name)?"阅读中":
      /^(file_(write|patch|append|edit|create)|proj_write|proj_patch|patch_text)/.test(name)?"编写中":
      /^remember_/.test(name)?"记录记忆中":"执行中";
    return {label,tool:pending.call.seq};
  }
  if(last?.name==="model_message"&&typeof last.data.text==="string"&&last.data.text.trim())return {label:"整理回答中"};
  return {label:"思考中"};
}

/** 电脑操控运行中：执行卡片内实时显示进度并支持中途插话、暂停/接管/急停。 */
export function ComputerSteerCard({
  state,
  onControl,
  onSteer,
}: {
  state: OverlayState | null;
  onControl?: (action: OverlayAction) => void;
  onSteer?: (text: string) => Promise<boolean>;
}) {
  const [draft, setDraft] = useState("");
  const [sentMsg, setSentMsg] = useState("");
  if (!state || !state.active) return null;
  const paused = state.status === "paused";
  const ctrl = onControl || ((a: OverlayAction) => { void controlOverlay(a); });
  const step = state.step ?? 0;
  const max = state.max_steps ?? 0;
  const send = async () => {
    const text = draft.trim();
    if (!text) return;
    const ok = await (onSteer ? onSteer(text) : sendOverlaySteer(text));
    if (ok) {
      setDraft("");
      setSentMsg(`插话已发送：${text.slice(0, 28)}`);
      if (paused) ctrl("resume");
    } else {
      setSentMsg("插话发送失败");
    }
  };
  return (
    <div className="computer-steer-card" data-testid="computer-steer-card">
      <div className="computer-steer-head">
        <span className="computer-steer-dot" />
        <strong>电脑操控中</strong>
        {max > 0 && <span>第 {step}/{max} 步</span>}
        {state.action && <span>{overlayActionLabel(state.action)}</span>}
        <span>{formatOverlayElapsed(state.elapsed_s)}</span>
        <div className="computer-steer-btns">
          <button type="button" onClick={() => ctrl(paused ? "resume" : "pause")}>{paused ? "继续" : "暂停"}</button>
          <button type="button" className="computer-steer-stop" onClick={() => ctrl("stop")}>停止</button>
        </div>
      </div>
      {state.thought && <div className="computer-steer-thought">当前判断：{state.thought.slice(0, 60)}</div>}
      <div className="computer-steer-row">
        <input
          data-testid="computer-steer-input"
          value={draft}
          placeholder={paused ? "输入插话，发送后自动恢复执行…" : "中途插话指挥，例如：先别点那个，去右上角…"}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); void send(); } }}
        />
        <button type="button" onClick={() => { void send(); }}>{paused ? "发送并继续" : "发送插话"}</button>
        <button
          type="button"
          className="computer-steer-mic"
          aria-label="语音插话"
          title="语音插话（支持 Alt+V）"
          onClick={() => startVoiceInput({ onText: (t) => setDraft((d) => (d ? `${d} ${t}` : t)) })}
        >🎙</button>
      </div>
      {(sentMsg || state.steer_last) && (
        <div className="computer-steer-note">{sentMsg || `最近插话：${String(state.steer_last).slice(0, 40)}`}</div>
      )}
    </div>
  );
}

function LiveComputerSteer() {
  const state = useOverlayState();
  if (!state?.active) return null;
  return <ComputerSteerCard state={state} />;
}

export const ProcessPanel = memo(function ProcessPanel({ events, thinking, awaiting, live = false, elapsed, start, motion=true, completed }: Props) {
  const [folded, setFolded] = useState(()=>{
    try{return localStorage.getItem("yoai.process.folded")==="1"}catch{return false}
  });
  const [review, setReview] = useState(false);
  const [thinkOpen, setThinkOpen] = useState(false);
  const [details, setDetails] = useState(false);
  useEffect(() => {
    if (!live) { setThinkOpen(false); setDetails(false); }
  }, [live]);
  const expanded = live ? !folded : review;
  const tools = useMemo(() => events.filter((event) => event.name === "tool_call").length, [events]);
  const summary = `执行过程 · ${events.length} 条记录${tools ? ` · ${tools} 步` : ""}`;
  const duration = elapsed == null ? "" : "用时 " + formatDuration(elapsed);
  const phase=useMemo(()=>live?phaseOf(events,awaiting):{label:""},[live,events,awaiting]);
  const [wasLive,keepCore]=useState(live);
  useEffect(()=>{
    if(live){keepCore(true);return}
    if(!wasLive)return;
    const timer=setTimeout(()=>keepCore(false),460);
    return ()=>clearTimeout(timer);
  },[live,wasLive]);
  const core=<ThoughtCore {...phase} motion={motion} start={start} settled={!live}/>;
  const label=duration ? duration + (tools ? " · " + tools + " 步" : "") : summary;
  const hasRecords = live || events.length > 0;
  if (!hasRecords && !thinking.trim() && !duration) return null;
  return (
    <section className="process-panel" data-writing={motion&&live} aria-label="Agent 过程">
      <div className="process-head">
        {hasRecords ? (
          <button type="button" className="process-toggle" aria-expanded={expanded} title={summary}
                  onClick={() => {
                    if (expanded) { setThinkOpen(false); setDetails(false); }
                    if (live) {
                      setFolded(expanded);
                      try{localStorage.setItem("yoai.process.folded",expanded?"1":"0")}catch{/* 本次有效 */}
                    }
                    else setReview(v => !v);
                  }}>
            {live&&!expanded?<>{core}{tools>0&&" · "+tools+" 步"}</>:<>
              {wasLive&&completed&&motion&&core}{label}
            </>}
          </button>
        ) : duration && <span className="process-duration">{duration}</span>}
        {(!hasRecords || expanded || thinkOpen || (!live && elapsed == null)) && thinking.trim() && (
          <button type="button" className="process-toggle think-link" aria-expanded={thinkOpen} title={thinking.length + " 字"}
                  onClick={() => setThinkOpen((v) => !v)}>
            {thinkOpen ? "收起思考过程" : "查看思考过程"}
          </button>
        )}
      </div>
      {thinkOpen && thinking.trim() && <div className="think-block">[思考] {thinking}</div>}
      {expanded && (live || elapsed != null ? <>
        <ProgressFeed awaiting={awaiting} events={events} live={live} />
        {live&&<div className="progress-current">{core}</div>}
        {!!events.length && <div className="progress-details">
          <button type="button" className="process-toggle" aria-expanded={details}
                  onClick={() => setDetails(v => !v)}>技术明细</button>
          {details && <RecordList events={events} />}
        </div>}
      </> : <RecordList events={events} />)}
      {live && <LiveComputerSteer />}
    </section>
  );
});
