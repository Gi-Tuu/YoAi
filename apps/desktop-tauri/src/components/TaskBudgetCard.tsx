import { useEffect, useRef, useState } from "react";
import { ipc } from "../lib/ipc";
import type { TaskBudgetPolicy } from "../types/ipc";
import "./TaskBudgetCard.css";

const FALLBACK_POLICY: TaskBudgetPolicy = {
  task_budget_unlimited: true,
  task_budget_soft_limit: 200_000,
  task_loop_guard_enabled: true,
  task_loop_guard_max_repeat: 6,
  task_hard_max_tokens: 200_000,
  task_hard_max_tool_calls: 80,
  task_hard_max_model_calls: 60,
};

export function TaskBudgetCard() {
  const [policy, setPolicy] = useState<TaskBudgetPolicy | null>(null);
  const [draft, setDraft] = useState<TaskBudgetPolicy>(FALLBACK_POLICY);
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState("");
  const dirtyRef = useRef(false);
  const savingRef = useRef(false);

  dirtyRef.current = dirty;
  savingRef.current = saving;

  useEffect(() => {
    const off = ipc.onMessage((m) => {
      if (m.type !== "budget.policy") return;
      const next = m.policy;
      setPolicy(next);
      if (savingRef.current) {
        setDraft(next);
        setDirty(false);
        setSaving(false);
        setMsg("已保存并生效（正在运行的任务不受影响，下一轮任务起按新策略执行）。");
      } else if (!dirtyRef.current) {
        setDraft(next);
      }
    });
    void ipc.getTaskBudgetPolicy().catch(() => {
      setMsg("读取任务预算设置失败，请确认后台运行时在线。");
    });
    return off;
  }, []);

  function edit<K extends keyof TaskBudgetPolicy>(key: K, value: TaskBudgetPolicy[K]) {
    setDraft((prev) => ({ ...prev, [key]: value }));
    setDirty(true);
    setMsg("");
  }

  function numEdit(key: keyof TaskBudgetPolicy, raw: string, min: number, max: number) {
    const n = Math.max(min, Math.min(max, Math.floor(Number(raw) || 0)));
    edit(key, n as never);
  }

  function save() {
    if (saving) return;
    setSaving(true);
    setMsg("");
    void ipc.setTaskBudgetPolicy(draft).catch((err) => {
      setSaving(false);
      setMsg(`保存失败：${err instanceof Error ? err.message : String(err)}`);
    });
  }

  const unlimited = draft.task_budget_unlimited;

  return (
    <section className="usage-card task-budget-card" data-testid="task-budget-card">
      <div className="usage-card-head">
        <h3>单任务预算与防死循环</h3>
        <span className={`usage-budget-state ${unlimited ? "is-ok" : "is-warn"}`}>
          {unlimited ? "不限预算 · 仅提醒" : "硬上限模式"}
        </span>
      </div>

      <label className="tb-row tb-switch-row" htmlFor="tb-unlimited">
        <input
          id="tb-unlimited"
          type="checkbox"
          checked={unlimited}
          data-testid="tb-unlimited"
          onChange={(e) => edit("task_budget_unlimited", e.target.checked)}
        />
        <span>长任务不限预算（仅提醒）</span>
      </label>
      <p className="usage-budget-note">
        开启后不会因累计 token 或工具/模型调用次数耗尽而中途掐停任务，适合跑长链路任务。
      </p>

      <div className="tb-field">
        <label htmlFor="tb-soft-limit">预算提醒参考值（累计 token）</label>
        <input
          id="tb-soft-limit"
          type="number"
          min={0}
          step={10000}
          value={draft.task_budget_soft_limit}
          data-testid="tb-soft-limit"
          onChange={(e) => numEdit("task_budget_soft_limit", e.target.value, 0, 1_000_000_000)}
        />
        <p className="usage-budget-note">
          超过后只在你屏幕上弹一条提醒（附停止按钮），不会发给模型、不会打断任务。填 0 关闭提醒。
        </p>
      </div>

      <label className="tb-row tb-switch-row" htmlFor="tb-guard-enabled">
        <input
          id="tb-guard-enabled"
          type="checkbox"
          checked={draft.task_loop_guard_enabled}
          data-testid="tb-guard-enabled"
          onChange={(e) => edit("task_loop_guard_enabled", e.target.checked)}
        />
        <span>开启防死循环保险丝</span>
      </label>
      <div className="tb-field">
        <label htmlFor="tb-guard-repeat">连续相同调用次数上限</label>
        <input
          id="tb-guard-repeat"
          type="number"
          min={2}
          max={500}
          disabled={!draft.task_loop_guard_enabled}
          value={draft.task_loop_guard_max_repeat}
          data-testid="tb-guard-repeat"
          onChange={(e) => numEdit("task_loop_guard_max_repeat", e.target.value, 2, 500)}
        />
        <p className="usage-budget-note">
          只有同一个工具连续 N 次带完全相同参数调用（原地打转）才自动停止，正常推进的长任务不受影响。
        </p>
      </div>

      {!unlimited && (
        <div className="tb-hard-box" data-testid="tb-hard-box">
          <p className="usage-budget-note">
            已关闭「不限预算」：以下硬上限任一项达到即熔断停止任务（填 0 表示该项不设上限）。
          </p>
          <div className="tb-hard-grid">
            <label>
              <span>累计 token</span>
              <input type="number" min={0} value={draft.task_hard_max_tokens}
                     data-testid="tb-hard-tokens"
                     onChange={(e) => numEdit("task_hard_max_tokens", e.target.value, 0, 1_000_000_000)} />
            </label>
            <label>
              <span>工具调用次数</span>
              <input type="number" min={0} value={draft.task_hard_max_tool_calls}
                     data-testid="tb-hard-tools"
                     onChange={(e) => numEdit("task_hard_max_tool_calls", e.target.value, 0, 1_000_000)} />
            </label>
            <label>
              <span>模型调用次数</span>
              <input type="number" min={0} value={draft.task_hard_max_model_calls}
                     data-testid="tb-hard-models"
                     onChange={(e) => numEdit("task_hard_max_model_calls", e.target.value, 0, 1_000_000)} />
            </label>
          </div>
        </div>
      )}

      <div className="usage-budget-edit tb-actions">
        <button type="button" className="primary" disabled={saving || (!dirty && policy !== null)}
                data-testid="tb-save" onClick={save}>
          {saving ? "保存中…" : "保存设置"}
        </button>
        {msg && <span className="tb-msg" role="status">{msg}</span>}
      </div>
    </section>
  );
}
