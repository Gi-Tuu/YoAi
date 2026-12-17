/** 可独立展开执行记录和思考内容的过程面板。 */

import { useMemo, useRef, useState } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import type { ProcEvent } from "../hooks/useTaskStream";

const EVENT_LABELS: Record<string, string> = {
  strategy_selected: "路由", plan_created: "制定计划", tool_call: "调用工具",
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
  live?: boolean;
  elapsed?: number;
}

const ROW_HEIGHT = 32;
const VISIBLE_ROWS = 8;

function ProcessRow({ event }: { event: ProcEvent }) {
  const row = describe(event);
  return <div className={`proc-row ${row.kind}`} title={row.text}>
    <span className="proc-label">[{row.label}]</span> {row.text}
  </div>;
}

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

function ProgressFeed({ events, live }: { events: ProcEvent[]; live: boolean }) {
  const [all, setAll] = useState(false);
  const steps = events.filter(e => EVENT_LABELS[e.name] &&
    !["strategy_selected", "tier_changed", "done"].includes(e.name));
  return <div className="progress-feed">
    {steps.length > VISIBLE_ROWS && !all &&
      <button className="process-toggle" onClick={() => setAll(true)}>查看更早的 {steps.length - VISIBLE_ROWS} 条动态</button>}
    {(all ? steps : steps.slice(-VISIBLE_ROWS)).map(e => {
      const note = e.data.progressText;
      const tool = String(e.data.tool ?? "");
      const action = actions[tool] ?? tool;
      const result = e.name === "tool_result";
      const failed = result && (e.data.ok === false || !!e.data.error);
      const failoverText = e.name === "model_failover"
        ? `${String(e.data.from_name ?? e.data.from_id ?? "主供应商")} → ${String(e.data.to_name ?? e.data.to_id ?? "备用供应商")}`
        : "";
      return <div key={e.seq}>
        {e.name === "tool_call" && typeof note === "string" && <p>{note}</p>}
        <div className="progress-action" title={tool || failoverText}>
          <span aria-hidden="true">{result ? failed ? "!" : "↳" : "›_"}</span>
          {failed ? "工具出错" : EVENT_LABELS[e.name]} {e.name === "model_failover" ? failoverText : action}
        </div>
      </div>;
    })}
    {live && <div className="progress-current">{steps[steps.length - 1]?.name === "tool_call" ? "正在执行…" : "处理中…"}</div>}
  </div>;
}

export function ProcessPanel({ events, thinking, live = false, elapsed }: Props) {
  const [folded, setFolded] = useState(false);
  const [review, setReview] = useState(false);
  const [thinkOpen, setThinkOpen] = useState(false);
  const expanded = live ? !folded : review;
  const tools = useMemo(() => events.filter((event) => event.name === "tool_call").length, [events]);
  const summary = `执行过程 · ${events.length} 条记录${tools ? ` · ${tools} 步` : ""}`;
  const [details, setDetails] = useState(false);
  return (
    <section className="process-panel" aria-label="Agent 过程">
      <div className="process-head">
        <button type="button" className="process-toggle" aria-expanded={expanded} title={summary}
                onClick={() => live ? setFolded(v => !v) : setReview(v => !v)}>
          {elapsed == null ? summary : "用时 " + formatDuration(elapsed)} {expanded ? "⌄" : "›"}
        </button>
        {thinking.trim() && (
          <button type="button" className="process-toggle think-link" aria-expanded={thinkOpen}
                  onClick={() => setThinkOpen((v) => !v)}>
            {thinkOpen ? "▾ 收起思考过程" : `▸ 查看思考过程（${thinking.length} 字）`}
          </button>
        )}
      </div>
      {thinkOpen && thinking.trim() && <div className="think-block">[思考] {thinking}</div>}
      {expanded && (live || elapsed != null ? <>
        <ProgressFeed events={events} live={live} />
        {!!events.length && <div className="progress-details">
          <button type="button" className="process-toggle" aria-expanded={details}
                  onClick={() => setDetails(v => !v)}>技术明细 {details ? "⌄" : "›"}</button>
          {details && <RecordList events={events} />}
        </div>}
      </> : <RecordList events={events} />)}
    </section>
  );
}
