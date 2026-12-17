/** 运行观察与成本中心：聚合本地 usage.jsonl / security.jsonl，展示 token、调用、
 *  工具耗时、失败率、会话/模型分布和每日预算提醒。数据只读本地文件。 */

import { useCallback, useEffect, useMemo, useState } from "react";
import { ipc } from "../lib/ipc";
import { EmptyState } from "./EmptyState";
import { Notice } from "./Notice";
import type { UsageRecentRow, UsageReport } from "../types/ipc";

type WindowKey = "today" | "7d" | "30d" | "all";
const WINDOWS: { id: WindowKey; label: string }[] = [
  { id: "today", label: "今日" },
  { id: "7d", label: "近 7 天" },
  { id: "30d", label: "近 30 天" },
  { id: "all", label: "全部" },
];
const BUDGET_PRESETS = [
  { label: "20 万", value: 200_000 },
  { label: "100 万", value: 1_000_000 },
  { label: "500 万", value: 5_000_000 },
];
const PRICING_KEY = "yoai-usage-pricing-v1";
const STATUS_LABEL: Record<string, string> = {
  done: "完成", success: "完成", ok: "完成",
  failed: "失败", timeout: "超时", cancelled: "已取消", canceled: "已取消",
};

function fmtInt(n: number | undefined | null): string {
  return Math.max(0, Math.round(n ?? 0)).toLocaleString("zh-CN");
}

function fmtCompact(n: number | undefined | null): string {
  const value = Math.max(0, n ?? 0);
  if (value >= 100_000_000) return `${(value / 100_000_000).toFixed(1)} 亿`;
  if (value >= 10_000) return `${(value / 10_000).toFixed(value >= 100_000 ? 0 : 1)} 万`;
  return fmtInt(value);
}

function fmtDuration(ms: number | undefined | null): string {
  const value = Math.max(0, Math.round(ms ?? 0));
  if (value < 1000) return `${value} ms`;
  if (value < 60_000) return `${(value / 1000).toFixed(value < 10_000 ? 1 : 0)} s`;
  const m = Math.floor(value / 60_000);
  const s = Math.round((value % 60_000) / 1000);
  return `${m}m ${s}s`;
}

function fmtPct(v: number | undefined | null): string {
  return `${((v ?? 0) * 100).toFixed(1)}%`;
}

function fmtStamp(ts: string): string {
  if (!ts) return "—";
  const m = ts.match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/);
  return m ? `${m[2]}-${m[3]} ${m[4]}:${m[5]}` : ts.slice(0, 16);
}

function fmtDay(date: string): string {
  const m = date.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  return m ? (m[3] ?? date) : date;
}

function readPricing(): { input: string; output: string } {
  try {
    const raw = JSON.parse(localStorage.getItem(PRICING_KEY) ?? "null");
    if (raw && typeof raw === "object") {
      return { input: String(raw.input ?? ""), output: String(raw.output ?? "") };
    }
  } catch { /* 坏值回落空 */ }
  return { input: "", output: "" };
}

function StatusTag({ row }: { row: Pick<UsageRecentRow, "status" | "bucket"> }) {
  const tone = row.bucket === "done" ? "ok" : row.bucket === "failed" ? "bad" : "muted";
  return (
    <span className={`usage-status is-${tone}`}>
      {STATUS_LABEL[row.status] ?? (row.status || "未知")}
    </span>
  );
}

export function UsagePage({ onOpenSession }: { onOpenSession?: (sessionId: string) => void }) {
  const [report, setReport] = useState<UsageReport | null>(null);
  const [loading, setLoading] = useState(true);
  const [win, setWin] = useState<WindowKey>("today");
  const [notice, setNotice] = useState("");
  const [budgetDraft, setBudgetDraft] = useState<string | null>(null);
  const [budgetBusy, setBudgetBusy] = useState(false);
  const [pricing, setPricing] = useState(readPricing);

  const refresh = useCallback(() => {
    setLoading(true);
    void ipc.getUsage();
  }, []);

  useEffect(() => {
    const off = ipc.onMessage((m) => {
      if (m.type === "usage.state") {
        setReport(m.report);
        setLoading(false);
        setBudgetDraft((prev) => prev === null ? String(m.report.budget.daily_token_limit || "") : prev);
      }
    });
    refresh();
    return off;
  }, [refresh]);

  useEffect(() => {
    try { localStorage.setItem(PRICING_KEY, JSON.stringify(pricing)); } catch { /* 忽略 */ }
  }, [pricing]);

  const summary = report?.windows[win] ?? null;
  const budget = report?.budget;
  const daily = report?.daily ?? [];
  const chartMax = useMemo(() => Math.max(1, ...daily.map((d) => d.tokens)), [daily]);

  const prices = useMemo(() => {
    const input = Number(pricing.input);
    const output = Number(pricing.output);
    return {
      input: Number.isFinite(input) && input > 0 ? input : 0,
      output: Number.isFinite(output) && output > 0 ? output : 0,
    };
  }, [pricing]);
  const hasPrice = prices.input > 0 || prices.output > 0;
  const estimatedCost = summary && hasPrice
    ? (summary.prompt_tokens / 1_000_000) * prices.input
        + (summary.completion_tokens / 1_000_000) * prices.output
    : null;

  const saveBudget = (raw?: number) => {
    const value = raw ?? Math.max(0, Math.floor(Number(budgetDraft ?? "0") || 0));
    setBudgetBusy(true);
    setNotice("");
    void ipc.setUsageBudget(value).then(() => {
      setBudgetDraft(value > 0 ? String(value) : "");
      setNotice(value > 0 ? `已设每日预算 ${fmtInt(value)} token` : "已关闭每日 token 预算提醒");
    }).catch((err) => {
      setNotice(`保存预算失败：${err instanceof Error ? err.message : String(err)}`);
    }).finally(() => setBudgetBusy(false));
  };

  if (!report && loading) {
    return (
      <div className="usage-page">
        <header className="usage-head">
          <div>
            <h2>运行观察</h2>
            <p>用量与成本中心 · 只读本地运行日志</p>
          </div>
        </header>
        <EmptyState text="正在读取本地用量记录…" />
      </div>
    );
  }

  if (!report) {
    return (
      <div className="usage-page">
        <header className="usage-head">
          <div>
            <h2>运行观察</h2>
            <p>用量与成本中心 · 只读本地运行日志</p>
          </div>
          <button type="button" onClick={refresh}>{loading ? "载入中…" : "↻ 刷新"}</button>
        </header>
        <Notice kind="error">读取用量失败，请确认后台运行时仍在运行后重试。</Notice>
      </div>
    );
  }

  const totalRuns = report.windows.all.runs;
  const selectedLabel = WINDOWS.find((w) => w.id === win)?.label ?? "今日";
  const budgetRatio = budget && budget.daily_token_limit > 0
    ? Math.min(100, Math.round(budget.ratio * 100)) : 0;

  return (
    <div className="usage-page">
      <header className="usage-head">
        <div>
          <h2>运行观察</h2>
          <p>
            用量与成本中心 · 更新于 {fmtStamp(report.generated_at)} · 数据只保存在本机
          </p>
        </div>
        <button type="button" onClick={refresh}>{loading ? "载入中…" : "↻ 刷新"}</button>
      </header>

      {notice && <Notice kind="info" onClose={() => setNotice("")}>{notice}</Notice>}

      {totalRuns === 0 ? (
        <EmptyState
          text="还没有运行用量记录。"
          hint="完成一轮对话后，这里会显示 token、模型调用、工具耗时、失败率和预算提醒。"
        />
      ) : (
        <>
          <div className="usage-toolbar">
            <div className="usage-windows" role="tablist" aria-label="统计时间范围">
              {WINDOWS.map((w) => (
                <button key={w.id} type="button" role="tab" aria-selected={win === w.id}
                        className={`usage-window${win === w.id ? " is-active" : ""}`}
                        onClick={() => setWin(w.id)}>
                  {w.label}
                </button>
              ))}
            </div>
            <span className="usage-window-note">
              {selectedLabel} · {summary ? `${summary.runs} 轮运行` : "—"}
            </span>
          </div>

          {summary && (
            <div className="usage-summary">
              <div className="usage-stat usage-stat-wide">
                <span>TOKEN · {selectedLabel}</span>
                <b>{fmtCompact(summary.total_tokens)}</b>
                <small>输入 {fmtCompact(summary.prompt_tokens)} · 输出 {fmtCompact(summary.completion_tokens)}</small>
              </div>
              <div className="usage-stat">
                <span>模型调用</span>
                <b>{fmtInt(summary.model_calls)}</b>
                <small>平均 {fmtInt(summary.avg_tokens)} token / 轮</small>
              </div>
              <div className="usage-stat">
                <span>工具调用</span>
                <b>{fmtInt(summary.tool_calls)}</b>
                <small>
                  工具耗时 {fmtDuration(summary.tool_duration_ms)}
                  {summary.tool_failures > 0 ? ` · 失败 ${summary.tool_failures}` : ""}
                </small>
              </div>
              <div className={`usage-stat${summary.failure_rate >= 0.25 ? " is-bad" : ""}`}>
                <span>失败率</span>
                <b>{fmtPct(summary.failure_rate)}</b>
                <small>完成 {summary.done} · 失败 {summary.failed} · 取消 {summary.cancelled}</small>
              </div>
              <div className="usage-stat">
                <span>平均耗时</span>
                <b>{fmtDuration(summary.avg_duration_ms)}</b>
                <small>会话 {summary.sessions} · 模型 {summary.models}</small>
              </div>
            </div>
          )}

          <div className="usage-two-col">
            <section className="usage-card">
              <div className="usage-card-head">
                <h3>每日 token 预算</h3>
                <span className={`usage-budget-state is-${budget?.state ?? "off"}`}>
                  {!budget || budget.state === "off" ? "未开启"
                    : budget.state === "over" ? "已超出"
                    : budget.state === "warn" ? "接近上限" : "正常"}
                </span>
              </div>
              {budget && budget.daily_token_limit > 0 ? (
                <>
                  <div className="usage-budget-numbers">
                    <b>{fmtCompact(budget.used_today)}</b>
                    <span>/ {fmtCompact(budget.daily_token_limit)} token</span>
                    <em>{budgetRatio}%</em>
                  </div>
                  <div className="usage-budget-bar" title={`今日已用 ${fmtInt(budget.used_today)} / ${fmtInt(budget.daily_token_limit)}`}>
                    <span style={{ width: `${budgetRatio}%` }} />
                  </div>
                  <p className="usage-budget-note">
                    {budget.state === "over"
                      ? "今日 token 已超出预算上限，建议检查是否有长任务或重复调用。"
                      : budget.state === "warn"
                        ? `已用超过 80%，今日剩余约 ${fmtCompact(budget.remaining ?? 0)} token。`
                        : `今日剩余约 ${fmtCompact(budget.remaining ?? 0)} token。`}
                  </p>
                </>
              ) : (
                <p className="usage-budget-note">
                  还没有设置每日 token 预算。填一个上限后，今日用量达到 80% 会提醒，超出会标红。
                </p>
              )}
              <div className="usage-budget-edit">
                <input
                  type="number" min={0} step={100000} inputMode="numeric"
                  aria-label="每日 token 预算"
                  placeholder="不设上限"
                  value={budgetDraft ?? ""}
                  onChange={(e) => setBudgetDraft(e.target.value)}
                />
                <button type="button" className="primary" disabled={budgetBusy}
                        onClick={() => saveBudget()}>
                  {budgetBusy ? "保存中…" : "保存上限"}
                </button>
              </div>
              <div className="usage-presets">
                {BUDGET_PRESETS.map((p) => (
                  <button key={p.value} type="button" disabled={budgetBusy}
                          onClick={() => saveBudget(p.value)}>
                    {p.label}
                  </button>
                ))}
                <button type="button" disabled={budgetBusy} onClick={() => saveBudget(0)}>
                  不限
                </button>
              </div>
            </section>

            <section className="usage-card">
              <div className="usage-card-head">
                <h3>费用估算</h3>
                <span className="usage-card-meta">手动填单价 · 不自动扣款</span>
              </div>
              <p className="usage-budget-note">
                填模型在网关的每百万 token 单价（人民币或美元均可，只影响这里的估算）。
              </p>
              <div className="usage-price-grid">
                <label>
                  <span>输入单价 / 1M token</span>
                  <input type="number" min={0} step="0.01" inputMode="decimal"
                         placeholder="例如 0.5" value={pricing.input}
                         onChange={(e) => setPricing({ ...pricing, input: e.target.value })} />
                </label>
                <label>
                  <span>输出单价 / 1M token</span>
                  <input type="number" min={0} step="0.01" inputMode="decimal"
                         placeholder="例如 2" value={pricing.output}
                         onChange={(e) => setPricing({ ...pricing, output: e.target.value })} />
                </label>
              </div>
              <div className="usage-cost-line">
                <span>{selectedLabel}估算</span>
                <b>
                  {estimatedCost === null
                    ? "未填单价"
                    : `${estimatedCost < 0.01 && estimatedCost > 0 ? "< 0.01" : estimatedCost.toFixed(2)}`}
                </b>
              </div>
              {summary && hasPrice && (
                <small className="usage-cost-detail">
                  {fmtInt(summary.prompt_tokens)} 输入 · {fmtInt(summary.completion_tokens)} 输出 token
                </small>
              )}
            </section>
          </div>

          <section className="usage-section">
            <div className="usage-section-head">
              <h3>近 14 天 token</h3>
              <span>峰值 {fmtCompact(chartMax)} · 按本地日期</span>
            </div>
            <div className="usage-chart" role="img" aria-label="近 14 天每日 token 用量柱状图">
              {daily.map((d, i) => {
                const height = d.tokens > 0 ? Math.max(3, (d.tokens / chartMax) * 100) : 0;
                return (
                  <div key={d.date} className="usage-bar-col"
                       title={`${d.date}：${fmtInt(d.tokens)} token · ${d.runs} 轮 · 工具 ${d.tool_calls} 次`}>
                    <div className="usage-bar-track">
                      {d.tokens > 0 && <span style={{ height: `${height}%` }} />}
                    </div>
                    <small className={i === daily.length - 1 ? "is-today" : undefined}>{fmtDay(d.date)}</small>
                  </div>
                );
              })}
            </div>
          </section>

          <section className="usage-section">
            <div className="usage-section-head">
              <h3>模型分布 · 近 30 天</h3>
              <span>{report.models.length} 个模型</span>
            </div>
            {report.models.length === 0 ? (
              <EmptyState text="近 30 天还没有按模型记录。" />
            ) : (
              <div className="usage-table-wrap">
                <table className="usage-table">
                  <thead>
                    <tr>
                      <th>模型</th><th>轮次</th><th>token（入 / 出）</th>
                      <th>工具</th><th>平均耗时</th><th>最近使用</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.models.map((m) => (
                      <tr key={m.model_id}>
                        <td className="usage-mono" title={m.model_id}>{m.model_id}</td>
                        <td>{m.runs}<small> · {m.failed ? `失败 ${m.failed}` : `完成 ${m.done}`}</small></td>
                        <td>
                          <b>{fmtCompact(m.total_tokens)}</b>
                          <small>{fmtCompact(m.prompt_tokens)} / {fmtCompact(m.completion_tokens)}</small>
                        </td>
                        <td>{fmtInt(m.tool_calls)}</td>
                        <td>{fmtDuration(m.avg_duration_ms)}</td>
                        <td>{fmtStamp(m.last_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="usage-section">
            <div className="usage-section-head">
              <h3>会话摘要 · 近 30 天</h3>
              <span>{report.sessions.length} 个会话</span>
            </div>
            {report.sessions.length === 0 ? (
              <EmptyState text="近 30 天还没有会话用量记录。" />
            ) : (
              <div className="usage-table-wrap">
                <table className="usage-table">
                  <thead>
                    <tr>
                      <th>会话</th><th>轮次</th><th>完成 / 失败</th>
                      <th>token</th><th>平均耗时</th><th>最近</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.sessions.map((s) => (
                      <tr key={s.session_id}>
                        <td>
                          {onOpenSession && s.session_id && s.session_id !== "unknown" ? (
                            <button type="button" className="usage-link"
                                    onClick={() => onOpenSession(s.session_id)}>
                              {s.session_name || s.session_id.slice(0, 12)}
                            </button>
                          ) : (
                            <span>{s.session_name || s.session_id || "未知会话"}</span>
                          )}
                        </td>
                        <td>{s.runs}</td>
                        <td>{s.done} / {s.failed}</td>
                        <td><b>{fmtCompact(s.total_tokens)}</b></td>
                        <td>{fmtDuration(s.avg_duration_ms)}</td>
                        <td>{fmtStamp(s.last_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="usage-section">
            <div className="usage-section-head">
              <h3>工具与审批 · 近 7 天</h3>
              <span>来自本地安全审计日志</span>
            </div>
            <div className="usage-audit-strip">
              <div><span>工具调用</span><b>{report.audit.tool_call}</b></div>
              <div><span>工具结果</span><b>{report.audit.tool_result}</b></div>
              <div><span>审批次数</span><b>{report.audit.approval}</b></div>
              <div className={report.audit.denied > 0 ? "is-bad" : undefined}>
                <span>被拒绝</span><b>{report.audit.denied}</b>
              </div>
            </div>
            {report.audit.top_tools.length > 0 && (
              <div className="usage-tool-tags">
                {report.audit.top_tools.map((t) => (
                  <span key={t.tool} title={`${t.tool}：${t.calls} 次`}>
                    <code>{t.tool}</code><b>{t.calls}</b>
                  </span>
                ))}
              </div>
            )}
          </section>

          <section className="usage-section">
            <div className="usage-section-head">
              <h3>最近运行</h3>
              <span>最近 {report.recent.length} 轮 · 共 {totalRuns} 轮</span>
            </div>
            <div className="usage-table-wrap">
              <table className="usage-table usage-recent-table">
                <thead>
                  <tr>
                    <th>时间</th><th>状态</th><th>会话</th><th>模型</th>
                    <th>token</th><th>耗时</th><th>工具</th>
                  </tr>
                </thead>
                <tbody>
                  {report.recent.map((r) => (
                    <tr key={`${r.run_id}-${r.ts}`}>
                      <td>{fmtStamp(r.ts)}</td>
                      <td><StatusTag row={r} /></td>
                      <td>
                        {onOpenSession && r.session_id ? (
                          <button type="button" className="usage-link"
                                  onClick={() => onOpenSession(r.session_id)}>
                            {r.session_name || r.session_id.slice(0, 12) || "未知会话"}
                          </button>
                        ) : (
                          r.session_name || r.session_id.slice(0, 12) || "未知会话"
                        )}
                      </td>
                      <td className="usage-mono" title={r.model_id}>{r.model_id}</td>
                      <td>{fmtCompact(r.total_tokens)}</td>
                      <td>{fmtDuration(r.duration_ms)}</td>
                      <td>
                        {r.tool_calls}
                        {r.tool_calls > 0 && (
                          <small> · {fmtDuration(r.tool_duration_ms)}{r.tool_failures ? ` · 失败 ${r.tool_failures}` : ""}</small>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <p className="usage-footnote">
            数据来自本地 <code>runs/usage.jsonl</code> 与 <code>audit/security.jsonl</code>；旧记录没有记录工具耗时/模型调用时按 0 计，新运行会补齐。
            预算上限保存在本机 <code>config.json</code>，不会上传到网络。
          </p>
        </>
      )}
    </div>
  );
}