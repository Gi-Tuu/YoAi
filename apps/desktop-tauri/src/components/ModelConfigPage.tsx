/** 模型网关配置页：像 OpenCode 一样保存多个供应商档案，并一键切换当前生效的供应商。
 *  key 只显示脱敏视图（后 4 位），不回传完整 key。 */

import { useCallback, useEffect, useRef, useState } from "react";
import { ipc } from "../lib/ipc";
import { Notice } from "./Notice";
import type {
  ModelConfigInfo, ModelConfigAckMsg, ModelConfigMsg, ModelProviderInfo,
  ModelHealthInfo, ModelDrillResult,
} from "../types/ipc";

const NEW_ID = "__new__";

interface Draft {
  name: string;
  backend: string;
  base_url: string;
  api_key: string;
  model: string;
  context_window: string;
  headers: Record<string, string>;
}

const EMPTY: ModelConfigInfo = {
  backend: "openai", base_url: "", api_key: "", model: "", context_window: "", headers: {}, configured: false,
};

const EMPTY_DRAFT: Draft = {
  name: "", backend: "openai", base_url: "", api_key: "", model: "", context_window: "", headers: {},
};

function draftFromProvider(p: ModelProviderInfo): Draft {
  return {
    name: p.name || "",
    backend: p.backend || "openai",
    base_url: p.base_url || "",
    api_key: p.api_key || "",
    model: p.model || "",
    context_window: String(p.context_window ?? ""),
    headers: p.headers ?? {},
  };
}

function draftFromConfig(c: ModelConfigInfo): Draft {
  return {
    name: c.name || "",
    backend: c.backend || "openai",
    base_url: c.base_url || "",
    api_key: c.api_key || "",
    model: c.model || "",
    context_window: String(c.context_window ?? ""),
    headers: c.headers ?? {},
  };
}

function pickActive(c: ModelConfigInfo): { id: string; draft: Draft } {
  const list = c.providers ?? [];
  const fallback = list[0];
  if (!fallback) return { id: "", draft: draftFromConfig(c) };
  const active = list.find((p) => p.id === c.active_id)
    ?? list.find((p) => p.active)
    ?? fallback;
  return { id: active.id, draft: draftFromProvider(active) };
}

function hostOf(url: string): string {
  try { return new URL(url).host; } catch { return url; }
}

type RoutingRoles = { compaction: string; subagent: string; vision: string };

function rolesFromConfig(c: ModelConfigInfo): RoutingRoles {
  return {
    compaction: c.roles?.compaction ?? "",
    subagent: c.roles?.subagent ?? "",
    vision: c.roles?.vision ?? "",
  };
}

function healthLabel(h?: ModelHealthInfo): string {
  if (!h || h.state === "unknown") return "暂无调用记录";
  if (h.state === "cooldown") return `冷却中 ${Math.ceil(h.cooldown_remaining_s)}s`;
  if (h.state === "ok") return "正常";
  return "最近调用失败";
}

function healthDetail(h?: ModelHealthInfo): string {
  if (!h || !h.attempts) return "—";
  const rate = h.success_rate == null ? "—" : `${h.success_rate}%`;
  const latency = h.avg_latency_ms == null ? "—" : `${h.avg_latency_ms}ms`;
  return `${rate} · ${latency}`;
}

export function ModelConfigPage() {
  const [cfg, setCfg] = useState<ModelConfigInfo>(EMPTY);
  const [selectedId, setSelectedId] = useState("");
  const [draft, setDraft] = useState<Draft>(EMPTY_DRAFT);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [roles, setRoles] = useState<RoutingRoles>({ compaction: "", subagent: "", vision: "" });
  const [fallbackIds, setFallbackIds] = useState<string[]>([]);
  const [drillResult, setDrillResult] = useState<ModelDrillResult | null>(null);
  const pending = useRef<"" | "test" | "save" | "switch" | "delete" | "routing" | "drill">("");

  const hydrate = useCallback((config: ModelConfigInfo) => {
    const picked = pickActive(config);
    setSelectedId(picked.id);
    setDraft(picked.draft);
    setRoles(rolesFromConfig(config));
    setFallbackIds([...(config.fallback_ids ?? [])]);
  }, []);

  const refresh = useCallback(() => {
    void ipc.getModelConfig();
  }, []);

  useEffect(() => {
    const off = ipc.onMessage((m) => {
      if (m.type === "model.config") {
        const config = { ...EMPTY, ...(m as ModelConfigMsg).config };
        setCfg(config);
        hydrate(config);
      }
      if (m.type === "model.config_ack") {
        const ack = m as ModelConfigAckMsg;
        setNotice(ack.message);
        if (ack.drill) setDrillResult(ack.drill);
        if (ack.config) {
          const config = { ...EMPTY, ...ack.config };
          setCfg(config);
          // 测试连接不覆盖用户正在编辑但还没保存的内容
          if (pending.current !== "test") hydrate(config);
        }
        pending.current = "";
        setBusy(false);
      }
      if (m.type === "error" && m.stage === "model") {
        setNotice(m.message);
        if (pending.current === "drill") setDrillResult(null);
        pending.current = "";
        setBusy(false);
      }
    });
    refresh();
    return off;
  }, [refresh, hydrate]);

  const providers = cfg.providers ?? [];
  const active = providers.find((p) => p.id === cfg.active_id)
    ?? providers.find((p) => p.active);
  const activeConfigured = active ? active.configured : cfg.configured;
  const activeModel = active ? active.model : cfg.model;
  const activeBackend = active ? active.backend : cfg.backend;
  const selectedProvider = providers.find((p) => p.id === selectedId);
  const isNew = selectedId === NEW_ID || !selectedProvider;
  const providerIdForDraft = selectedId === NEW_ID ? "" : selectedId;

  const selectProvider = (p: ModelProviderInfo) => {
    setSelectedId(p.id);
    setDraft(draftFromProvider(p));
    setNotice("");
  };

  const startNew = () => {
    setSelectedId(NEW_ID);
    setDraft({ ...EMPTY_DRAFT });
    setNotice("");
  };

  const draftPayload = () => ({
    backend: draft.backend,
    base_url: draft.base_url.trim(),
    api_key: draft.api_key.trim(),   // 未改时是脱敏串，runtime 会保留旧值
    model: draft.model.trim(),
    context_window: String(draft.context_window ?? "").trim(),
    headers: draft.headers ?? {},
  });

  const test = () => {
    pending.current = "test";
    setNotice("正在测试连接…");
    setBusy(true);
    void ipc.testModelConfig({ ...draftPayload(), provider_id: providerIdForDraft })
      .catch((e) => { pending.current = ""; setNotice(String(e)); setBusy(false); });
  };
  const save = () => {
    pending.current = "save";
    setNotice("正在保存并生效…");
    setBusy(true);
    void ipc.setModelConfig({
      ...draftPayload(),
      provider_id: providerIdForDraft,
      provider_name: draft.name.trim(),
    }).catch((e) => { pending.current = ""; setNotice(String(e)); setBusy(false); });
  };
  const switchProvider = (id: string) => {
    pending.current = "switch";
    setNotice("正在切换供应商…");
    setBusy(true);
    void ipc.switchModelProvider(id)
      .catch((e) => { pending.current = ""; setNotice(String(e)); setBusy(false); });
  };
  const removeProvider = (p: ModelProviderInfo) => {
    if (!window.confirm(`确定删除供应商「${p.name}」？保存的 API Key 也会一并删除。`)) return;
    pending.current = "delete";
    setNotice("正在删除供应商…");
    setBusy(true);
    void ipc.deleteModelProvider(p.id)
      .catch((e) => { pending.current = ""; setNotice(String(e)); setBusy(false); });
  };
  const saveRouting = () => {
    pending.current = "routing";
    setNotice("正在保存模型编排…");
    setBusy(true);
    void ipc.setModelRouting({
      roles: { compaction: roles.compaction, subagent: roles.subagent, vision: roles.vision },
      fallback_ids: fallbackIds,
    }).catch((e) => { pending.current = ""; setNotice(String(e)); setBusy(false); });
  };
  const drill = () => {
    pending.current = "drill";
    setNotice("正在演练回退链…");
    setDrillResult(null);
    setBusy(true);
    void ipc.drillModelFailover("main")
      .catch((e) => { pending.current = ""; setNotice(String(e)); setBusy(false); });
  };
  const toggleFallback = (id: string, checked: boolean) => {
    setFallbackIds((prev) => checked
      ? (prev.includes(id) ? prev : [...prev, id])
      : prev.filter((x) => x !== id));
  };
  const moveFallback = (id: string, delta: -1 | 1) => {
    setFallbackIds((prev) => {
      const i = prev.indexOf(id);
      const j = i + delta;
      if (i < 0 || j < 0 || j >= prev.length) return prev;
      const next = [...prev];
      const left = next[i] as string;
      const right = next[j] as string;
      next[i] = right;
      next[j] = left;
      return next;
    });
  };

  const health = cfg.health ?? {};
  const activeProvider = providers.find((p) => p.id === cfg.active_id);
  const assignable = providers.filter((p) => p.configured);
  const fallbackCandidates = providers.filter((p) =>
    p.id !== cfg.active_id && !fallbackIds.includes(p.id));
  const orderedFallback = fallbackIds
    .map((id) => providers.find((p) => p.id === id))
    .filter((p): p is ModelProviderInfo => Boolean(p));
  const fallbackRows = [...orderedFallback, ...fallbackCandidates];

  return (
    <div className="model-config-page">
      <header className="boundary-head">
        <div>
          <h2>模型配置</h2>
          <p>保存多个供应商并随时切换 · 配置仅保存在本机 · API Key 不会回显或上传</p>
        </div>
        <button type="button" onClick={refresh}>↻ 刷新</button>
      </header>
      {notice && (
        <Notice role="status" label="配置提示" onClose={() => setNotice("")}>{notice}</Notice>
      )}

      {activeConfigured && (
        <div className="model-config-state" role="status">
          当前已配置：{active?.name ? `${active.name} · ` : ""}
          {activeBackend === "responses" ? "Responses API" : "OpenAI 兼容网关"} · {activeModel}
        </div>
      )}

      <div className="model-config-layout">
        <aside className="provider-sidebar" aria-label="供应商列表">
          <div className="provider-sidebar-head">
            <span>供应商</span>
            <button type="button" className="provider-add" onClick={startNew} disabled={busy}>
              + 新增
            </button>
          </div>
          <div className="provider-list">
            {providers.length === 0 && (
              <p className="provider-empty">还没有保存的供应商，填写右侧信息后保存即可。</p>
            )}
            {providers.map((p) => (
              <div key={p.id}
                   className={`provider-item${selectedId === p.id ? " is-selected" : ""}${p.active ? " is-active" : ""}`}>
                <button type="button" className="provider-main" onClick={() => selectProvider(p)}>
                  <span className="provider-name">
                    {p.name}
                    {p.active && <em>当前</em>}
                    {health[p.id] && (
                      <span className={`health-dot is-${health[p.id]?.state ?? "unknown"}`}
                            aria-label={`健康状态：${healthLabel(health[p.id])}`}
                            title={`健康状态：${healthLabel(health[p.id])}`} />
                    )}
                  </span>
                  <span className="provider-meta">{p.model || "未填模型"}</span>
                  <span className="provider-meta">{hostOf(p.base_url)}</span>
                </button>
                <div className="provider-item-actions">
                  {!p.active && (
                    <button type="button" onClick={() => switchProvider(p.id)}
                            disabled={busy || !p.configured}
                            title={p.configured ? "切换为当前供应商" : "请先补全 Base URL、API Key 和模型名"}>
                      切换
                    </button>
                  )}
                  <button type="button" className="danger" onClick={() => removeProvider(p)} disabled={busy}>
                    删除
                  </button>
                </div>
              </div>
            ))}
          </div>
        </aside>

        <section className="model-config-editor">
          <div className="model-config-editor-head">
            <span>{isNew ? "新增供应商" : `编辑供应商：${draft.name || selectedProvider?.name || ""}`}</span>
            {selectedProvider?.active && <span className="provider-active-tag">当前生效</span>}
          </div>

          <div className="model-config-grid">
            <label className="model-config-field">
              <span>供应商名称（可选）</span>
              <input value={draft.name} placeholder="如 TokenRouter"
                     onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
            </label>
            <label className="model-config-field">
              <span>后端协议</span>
              <select value={draft.backend}
                      onChange={(e) => setDraft({ ...draft, backend: e.target.value })}>
                <option value="openai">OpenAI 兼容（chat/completions）</option>
                <option value="responses">OpenAI Responses API</option>
              </select>
            </label>
            <label className="model-config-field">
              <span>Base URL</span>
              <input value={draft.base_url} placeholder="https://your-provider.example.com/v1"
                     onChange={(e) => setDraft({ ...draft, base_url: e.target.value })} />
            </label>
            <label className="model-config-field">
              <span>API Key {draft.api_key && "（已配置，留空则保持不变）"}</span>
              <input type="password" value={draft.api_key} placeholder="sk-..."
                     autoComplete="off"
                     onChange={(e) => setDraft({ ...draft, api_key: e.target.value })} />
            </label>
            <label className="model-config-field">
              <span>模型名</span>
              <input value={draft.model} placeholder="your-model-name"
                     onChange={(e) => setDraft({ ...draft, model: e.target.value })} />
            </label>
            <label className="model-config-field">
              <span>上下文窗口 tokens（可选，留空自动识别）</span>
              <input type="number" min={4000} step={1000}
                     value={draft.context_window ?? ""}
                     placeholder="如 200000；留空按模型名推断（默认 128000）"
                     onChange={(e) => setDraft({ ...draft, context_window: e.target.value })} />
            </label>
            {draft.backend === "responses" && (
              <label className="model-config-field">
                <span>额外请求头（逗号分隔 k=v，可选）</span>
                <input value={Object.entries(draft.headers ?? {}).map(([k, v]) => `${k}=${v}`).join(",")}
                       placeholder="x-actor=local-image-extension"
                       onChange={(e) => {
                         const headers: Record<string, string> = {};
                         e.target.value.split(",").forEach((pair) => {
                           const i = pair.indexOf("=");
                           if (i > 0) headers[pair.slice(0, i).trim()] = pair.slice(i + 1).trim();
                         });
                         setDraft({ ...draft, headers });
                       }} />
              </label>
            )}
          </div>

          <div className="model-config-actions">
            <button type="button" onClick={test}
                    disabled={busy || !draft.base_url.trim() || !draft.model.trim()}>
              测试连接
            </button>
            <button type="button" className="primary" onClick={save}
                    disabled={busy || !draft.base_url.trim() || !draft.model.trim()}>
              保存并生效
            </button>
          </div>
          <p className="model-config-hint">
            保存后该供应商会立即设为当前生效，无需重启。留空 API Key 表示保持该供应商已保存的 key 不变。
            测试连接不会修改当前生效配置。上下文窗口用于按模型对齐自动压缩预算（预算≈窗口的 80%，达到 85% 触发压缩）；留空时按模型名自动推断。
          </p>
        </section>
      </div>

      <section className="model-orchestration" aria-label="模型编排">
        <div className="orchestration-head">
          <div>
            <h3>模型编排</h3>
            <p>按角色分配供应商；主对话失败时按回退链自动切换，上下文不中断。</p>
          </div>
          <button type="button" className="orchestration-refresh" onClick={refresh} disabled={busy}>
            刷新状态
          </button>
        </div>

        <div className="orchestration-grid">
          <div className="orchestration-card">
            <h4>角色分工</h4>
            <div className="role-main-row">
              <span>主对话</span>
              <strong>{activeProvider ? `${activeProvider.name} · ${activeProvider.model}` : "未配置"}</strong>
              <small>在左侧点「切换」更换主供应商</small>
            </div>
            <label className="model-config-field">
              <span>上下文压缩</span>
              <select aria-label="上下文压缩角色" value={roles.compaction}
                      onChange={(e) => setRoles({ ...roles, compaction: e.target.value })}>
                <option value="">跟随主对话</option>
                {assignable.map((p) => (
                  <option key={p.id} value={p.id}>{p.name} · {p.model}</option>
                ))}
              </select>
            </label>
            <label className="model-config-field">
              <span>子代理</span>
              <select aria-label="子代理角色" value={roles.subagent}
                      onChange={(e) => setRoles({ ...roles, subagent: e.target.value })}>
                <option value="">跟随主对话</option>
                {assignable.map((p) => (
                  <option key={p.id} value={p.id}>{p.name} · {p.model}</option>
                ))}
              </select>
            </label>
            <label className="model-config-field">
              <span>视觉（实验，用于截图理解）</span>
              <select aria-label="视觉角色" value={roles.vision}
                      onChange={(e) => setRoles({ ...roles, vision: e.target.value })}>
                <option value="">未指定（关闭视觉通道）</option>
                {assignable.map((p) => (
                  <option key={p.id} value={p.id}>{p.name} · {p.model}</option>
                ))}
              </select>
            </label>
            <p className="orchestration-note">
              留空「跟随主对话」时复用主供应商及其回退链。指定其他供应商后，该角色失败也会按回退链切换。
            </p>
          </div>

          <div className="orchestration-card">
            <h4>主对话自动回退链</h4>
            {fallbackRows.length === 0 ? (
              <p className="orchestration-empty">只有一个可用供应商。再新增并配置一个供应商后，才能加入回退链。</p>
            ) : (
              <div className="fallback-list">
                {fallbackRows.map((p) => {
                  const index = fallbackIds.indexOf(p.id);
                  const checked = index >= 0;
                  return (
                    <div key={p.id} className={`fallback-row${checked ? " is-on" : ""}`}>
                      <label className="fallback-check">
                        <input type="checkbox" checked={checked}
                               disabled={!p.configured}
                               aria-label={`回退 ${p.name}`}
                               onChange={(e) => toggleFallback(p.id, e.target.checked)} />
                        <span className="fallback-order">{checked ? index + 1 : "·"}</span>
                        <span className="fallback-name">{p.name} · {p.model || "未填模型"}</span>
                      </label>
                      {checked && (
                        <span className="fallback-moves">
                          <button type="button" aria-label={`上移 ${p.name}`} disabled={index === 0}
                                  onClick={() => moveFallback(p.id, -1)}>↑</button>
                          <button type="button" aria-label={`下移 ${p.name}`}
                                  disabled={index === fallbackIds.length - 1}
                                  onClick={() => moveFallback(p.id, 1)}>↓</button>
                        </span>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
            <p className="orchestration-note">
              当前主供应商始终第一个尝试；勾选的供应商按上方顺序依次兜底。
              401/402/403/404/429、5xx、超时或断连会自动切换；连续失败会进入冷却，稍后自动重试。
            </p>
            <div className="orchestration-actions">
              <button type="button" onClick={drill} disabled={busy || !activeConfigured}>
                演练回退链
              </button>
              <small>
                模拟主供应商 HTTP 402，不改真实健康/熔断状态、不请求主供应商。
                已保存备用供应商时调用其一次极小请求；没有备用时使用内置模拟备用（不联网）。
              </small>
            </div>
          </div>
        </div>

        {drillResult && (
          <div className={`orchestration-card drill-card ${drillResult.ok ? "is-ok" : "is-fail"}`}
               aria-label="回退演练结果">
            <div className="drill-head">
              <h4>回退演练结果</h4>
              <span className={`drill-badge ${drillResult.ok ? "is-ok" : "is-fail"}`}>
                {drillResult.ok ? "演练通过" : "演练失败"}
              </span>
              <span className="drill-mode">
                {drillResult.mode === "real_fallback"
                  ? "真实备用供应商"
                  : drillResult.mode === "builtin_mock" ? "内置模拟备用（未联网）" : "编排不可用"}
              </span>
            </div>
            <p className="drill-message">{drillResult.message}</p>
            {drillResult.steps.length > 0 && (
              <div className="drill-steps">
                {drillResult.steps.map((step, i) => (
                  <div key={`${step.id}-${i}`}
                       className={`drill-step ${step.ok ? "is-ok" : "is-fail"}${step.simulated ? " is-simulated" : ""}`}>
                    <span className="drill-step-index">{i + 1}</span>
                    <span className="drill-step-dot" aria-hidden="true" />
                    <strong className="drill-step-name">{step.name}</strong>
                    <span className="drill-step-model">{step.model}</span>
                    {step.simulated && <em className="drill-tag">模拟故障</em>}
                    {step.mock && <em className="drill-tag">未联网</em>}
                    <span className="drill-step-status">
                      {step.ok ? `成功 · ${step.latency_ms}ms` : `失败 · ${step.status}`}
                    </span>
                    {!step.ok && step.detail && (
                      <small className="drill-step-detail">{step.detail}</small>
                    )}
                  </div>
                ))}
              </div>
            )}
            {drillResult.ok && drillResult.reply && (
              <p className="drill-reply">备用回复：{drillResult.reply}</p>
            )}
          </div>
        )}

        <div className="orchestration-card health-card">
          <h4>供应商健康（近 7 天）</h4>
          {providers.length === 0 ? (
            <p className="orchestration-empty">暂无供应商。</p>
          ) : (
            <div className="health-grid">
              {providers.map((p) => {
                const h = health[p.id];
                return (
                  <div key={p.id} className={`health-row is-${h?.state ?? "unknown"}`}>
                    <span className="health-dot" aria-hidden="true" />
                    <span className="health-name">{p.name} · {p.model || "未填模型"}</span>
                    <span className="health-state">{healthLabel(h)}</span>
                    <span className="health-metrics" title="近 7 天成功率 · 平均延迟">
                      {healthDetail(h)}
                      {h?.attempts ? ` · ${h.attempts} 次` : ""}
                    </span>
                    {h?.last_error && h.state !== "ok" && (
                      <span className="health-error" title={h.last_error}>{h.last_error}</span>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>

        <div className="model-config-actions">
          <button type="button" className="primary" onClick={saveRouting} disabled={busy}>
            保存编排
          </button>
        </div>
      </section>
    </div>
  );
}