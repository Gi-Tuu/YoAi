/** 任务流状态：增量追加事件，不为每条事件重建全部历史。
 *  - 事件按 run_id 聚合到 Map，React 状态只追加不重解析
 *  - 只合并思考片段，回复正文以 final 为准
 *  - 按 IPC 消息批次更新，历史快照与定稿同时生效
 */

import { useCallback, useEffect, useRef, useState } from "react";
import type { EventMsg, RuntimeMsg, StatusMsg } from "../types/ipc";

export interface ProcEvent {
  seq: number;
  name: string;
  data: Record<string, unknown>;
  at: number;
}

export interface RunState {
  taskId: string;
  runId: string;
  input: string;
  historyIndex?: number;
  afterIndex?: number;
  state: string;
  detail: string;
  events: ProcEvent[];
  thinking: string;                  // 累积思考（默认折叠）
  finalText: string;
  receipt?: {seq:number; tool:string; allow:boolean; at:number; question?:string; detail?:string};
  approval: { seq:number; tool: string; question: string; detail: string } | null;
  evidenceId: string;          // 证据落盘确认后回填（""=未确认）
  evidenceRecorded: boolean;   // 收到 evidence.recorded 且 recorded=true
  fileChanges: import("../types/ipc").FileChangeRecord[];  // 本轮产物/文件改动
  startedAt: number;
  endedAt?: number;
}

const emptyRun = (taskId: string, runId: string, input: string): RunState => ({
  taskId, runId, input, state: "queued", detail: "", events: [],
  thinking: "", finalText: "", approval: null,
  evidenceId: "", evidenceRecorded: false, fileChanges: [],
  startedAt: Date.now(),
});

// 任务流消费的消息类型：其余消息（设置/用量/权限/画布回包等）无需进入 App 的 msgs 状态
export const STREAM_MSG_TYPES: ReadonlySet<string> = new Set([
  "snapshot", "message.updated", "status", "event", "final",
  "evidence.recorded", "approval.request", "file.changed",
]);

export function useTaskStream(messages: RuntimeMsg[]) {
  const [runs, setRuns] = useState<Map<string, RunState>>(() => new Map());
  const [activeRunId, setActiveRunId] = useState<string>("");
  const lastIndex = useRef(-1);
  // 增量消费游标：messages 是只增数组（发送时重置为 []），只处理新到的部分，
  // 否则每次全量重推会让同一事件被重复追加进 runs。
  const processed = useRef(0);

  const flush = useCallback((batch: RuntimeMsg[]) => {
    // 纯 delta 片段不改动 runs（回复以 final 为准），不新建 Map 引用
    if (!batch.some((m) => !(m.type === "event" && m.event === "delta"))) return;
    setRuns((prev) => {
      // 复制 Map 外壳 + 受影响的 run 对象（结构共享，不重建全部历史）
      const next = new Map(prev);
      for (const msg of batch) {
        if (msg.type === "snapshot") {
          // 只给已完成启动的 run 认领本轮新增的真实索引；排队中的气泡不碰历史。
          // 从新到旧匹配，队列里同文重发也不会误绑到上一轮的历史行。
          const candidates = [...next.values()].filter(run => run.state !== "queued");
          for (let i = candidates.length - 1; i >= 0; i--) {
            const run = candidates[i]!;
            if (run.historyIndex !== undefined || run.afterIndex === undefined) continue;
            const after = run.afterIndex;
            const user = [...msg.history].reverse().find(h => h.role === "user" &&
              h.idx !== undefined && h.idx > after && (
                h.text === run.input || (/^【当前处于 (Plan|Goal) 模式/.test(h.text) &&
                  h.text.endsWith("\n用户请求：\n" + run.input))
              ));
            if (user?.idx !== undefined) {
              next.set(run.runId, { ...run, historyIndex: user.idx });
              break;
            }
          }
        } else if (msg.type === "message.updated" && msg.kind !== "regenerate") {
          for (const [id, run] of next) {
            if (run.historyIndex === msg.index) next.delete(id);
          }
        } else if (msg.type === "status") {
          const s = msg as StatusMsg;
          const key = s.run_id;
          const run = next.get(key) ?? emptyRun(s.task_id, s.run_id, "");
          next.set(key, { ...run, state: s.state, approval: ["queued","running"].includes(s.state) ? run.approval : null, detail: s.detail,
                          endedAt: s.state === "done" || s.state === "failed" || s.state === "cancelled" ? Date.now() : undefined });
          setActiveRunId(key);
        } else if (msg.type === "event") {
          const e = msg as EventMsg;
          const run = next.get(e.run_id) ?? emptyRun(e.task_id, e.run_id, "");
          if (e.event === "delta") continue;
          if (e.event === "approval_resolved") {
            const a = run.approval;
            if (!a || a.seq !== e.data.request_seq || run.taskId !== e.task_id) continue;
            const at = Date.now();
            next.set(e.run_id, {...run, approval:null,
              receipt:{seq:a.seq, tool:a.tool, allow:e.data.allow === true, at, question:a.question, detail:a.detail},
              events:[...run.events,{seq:e.seq,name:e.event,data:e.data,at}]});
          } else if (e.event === "thinking") {
            next.set(e.run_id, { ...run, thinking: run.thinking + String(e.data.text ?? "") });
          } else {
            // 过程事件：追加，不重解析既有
            next.set(e.run_id, { ...run, events: [...run.events, {
              seq: e.seq, name: e.event, data: e.data, at: Date.now(),
            }] });
          }
        } else if (msg.type === "final") {
          const run = next.get(msg.run_id) ?? emptyRun(msg.task_id, msg.run_id, "");
          next.set(msg.run_id, { ...run, finalText: msg.text });
        } else if (msg.type === "evidence.recorded") {
          const run = next.get(msg.run_id) ?? emptyRun(msg.task_id, msg.run_id, "");
          next.set(msg.run_id, { ...run, evidenceId: msg.evidence_id,
                                 evidenceRecorded: msg.recorded });
        } else if (msg.type === "approval.request") {
          const run = next.get(msg.run_id) ?? emptyRun(msg.task_id, msg.run_id, "");
          next.set(msg.run_id, { ...run, approval: {
            seq: msg.seq, tool: msg.tool, question: msg.question, detail: msg.detail,
          } });
        } else if (msg.type === "file.changed") {
          if (msg.change.action === "revert" && msg.change.reverts) {
            // 撤销事件：从产生它的那一轮里摘掉被撤销的记录（run_id 不是原轮，也可能找不到）
            for (const [rid, r] of next) {
              if (r.fileChanges.some((c) => c.id === msg.change.reverts)) {
                next.set(rid, { ...r, fileChanges: r.fileChanges.filter(
                  (c) => c.id !== msg.change.reverts) });
              }
            }
          } else {
            const run = next.get(msg.run_id) ?? emptyRun(msg.task_id, msg.run_id, "");
            if (!run.fileChanges.some((c) => c.id === msg.change.id)) {
              next.set(msg.run_id, { ...run, fileChanges: [...run.fileChanges, msg.change] });
            }
          }
        }
      }
      return next;
    });
  }, []);

  useEffect(() => {
    if (messages.length < processed.current) {
      processed.current = 0;   // App 在发送新任务时清空数组 → 重置游标
    }
    if (messages.length > processed.current) {
      const incoming = messages.slice(processed.current);
      for (const message of incoming) {
        if (message.type === "snapshot") lastIndex.current = message.history.reduce(
          (max, row) => Math.max(max, row.idx ?? -1), -1);
      }
      processed.current = messages.length;
      flush(incoming);
    }
  }, [messages, flush]);

  const beginRun = useCallback((taskId: string, runId: string, input: string) => {
    const afterIndex = lastIndex.current;
    setRuns((prev) => {
      const next = new Map(prev);
      next.set(runId, { ...emptyRun(taskId, runId, input), afterIndex });
      return next;
    });
    setActiveRunId(runId);
  }, []);

  /** 切换会话/清空视图：丢弃全部 run 状态（历史由 snapshot.history 承担）。 */
  const resetRuns = useCallback(() => {
    setRuns(new Map());
    setActiveRunId("");
  }, []);

  return { runs, activeRunId, beginRun, resetRuns };
}

/** 只在用户停留底部时自动跟随新内容。 */
export function useStickToBottom<T extends HTMLElement>(dep: unknown) {
  const ref = useRef<T | null>(null);
  const stick = useRef(true);
  const onScroll = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 48;
  }, []);
  useEffect(() => {
    const el = ref.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [dep]);
  return { ref, onScroll };
}
