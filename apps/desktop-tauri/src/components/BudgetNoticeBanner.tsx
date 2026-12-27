import { useEffect, useRef, useState } from "react";
import { ipc } from "../lib/ipc";

interface ActiveNotice {
  taskId: string;
  runId: string;
  usedTokens: number;
  softLimit: number;
}

function fmtCompact(n: number): string {
  const v = Math.max(0, n || 0);
  if (v >= 100_000_000) return `${(v / 100_000_000).toFixed(1)} 亿`;
  if (v >= 10_000) return `${(v / 10_000).toFixed(v >= 100_000 ? 0 : 1)} 万`;
  return v.toLocaleString("zh-CN");
}

/**
 * 单轮超参考预算软提醒横幅：
 * - 只展示给用户看，不进对话历史、不进模型上下文；
 * - 不自动消失打断阅读，也不强制停止任务；提供「停止任务」和「知道了」；
 * - 对应 run 结束（done/cancelled/failed）后自动收起。
 */
export function BudgetNoticeBanner() {
  const [notice, setNotice] = useState<ActiveNotice | null>(null);
  const dismissed = useRef<Set<string>>(new Set());

  useEffect(() => {
    const off = ipc.onMessage((m) => {
      if (m.type === "budget.notice") {
        if (dismissed.current.has(m.run_id)) return;
        setNotice({
          taskId: m.task_id,
          runId: m.run_id,
          usedTokens: m.used_tokens,
          softLimit: m.soft_limit,
        });
      } else if (m.type === "final" && m.run_id) {
        setNotice((prev) => (prev && prev.runId === m.run_id ? null : prev));
      } else if (m.type === "status" && m.state && ["done", "cancelled", "failed"].includes(m.state)) {
        setNotice((prev) => (prev && prev.runId === m.run_id ? null : prev));
      }
    });
    return off;
  }, []);

  if (!notice) return null;

  const dismiss = () => {
    dismissed.current.add(notice.runId);
    if (dismissed.current.size > 200) {
      const first = dismissed.current.values().next().value;
      if (first) dismissed.current.delete(first);
    }
    setNotice(null);
  };

  const stop = () => {
    const { taskId, runId } = notice;
    dismiss();
    void ipc.cancelTask(taskId, runId).catch(() => undefined);
  };

  return (
    <div className="budget-notice-banner" role="status" data-testid="budget-notice-banner">
      <span className="budget-notice-text">
        本轮累计已用 {fmtCompact(notice.usedTokens)} token，超过参考预算 {fmtCompact(notice.softLimit)}。
        任务仍在继续；如不需要继续，可手动停止。
      </span>
      <span className="budget-notice-actions">
        <button type="button" className="budget-notice-stop" onClick={stop} data-testid="budget-notice-stop">
          停止任务
        </button>
        <button type="button" className="ghost-btn" onClick={dismiss} data-testid="budget-notice-dismiss">
          知道了
        </button>
      </span>
    </div>
  );
}
