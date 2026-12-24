import {GuardSettings} from "../lib/settingsIndex";
import {useContext} from "react";
import {Calm} from "../app/DisplayMode";
/** 模型网关配置页：像 OpenCode 一样保存多个供应商档案，并一键切换当前生效的供应商。
 *  key 只显示脱敏视图（后 4 位），不回传完整 key。 */

import { useCallback, useEffect, useRef, useState } from "react";
import { DeskAction, useDeskAction } from "./DeskAction";
import { ipc } from "../lib/ipc";
import { Notice } from "./Notice";
import type {
  ModelConfigInfo, ModelConfigAckMsg, ModelConfigMsg, ModelProviderInfo,
  ModelHealthInfo, ModelDrillResult, ModelFingerprintResult,
  ModelFingerprintSchedule, ModelFingerprintTrend, ModelFingerprintEventMsg,
} from "../types/ipc";

const FP_VERDICT_LABEL: Record<string, string> = {
  baseline: "基线已建立",
  stable: "与基线一致",
  notice: "轻微偏移",
  suspicious: "明显偏移",
  error: "检测失败",
};

const DEFAULT_SCHEDULE: ModelFingerprintSchedule = {
  enabled: false,
  interval_minutes: 24 * 60,
  samples: 1,
  next_run_at: "",
  last_run_at: "",
  last_attempt_at: "",
  last_ok: null,
  last_verdict: "",
  last_message: "",
};

function intervalParts(minutes: number): { value: string; unit: "hour" | "day" } {
  const m = Number.isFinite(minutes) && minutes > 0 ? minutes : 24 * 60;
  if (m % (24 * 60) === 0) return { value: String(m / (24 * 60)), unit: "day" };
  return { value: String(Math.max(1, Math.round(m / 60))), unit: "hour" };
}

function formatSnapshotTime(value: string): string {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  return d.toLocaleString("zh-CN", { hour12: false, month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit" });
}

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
  const calm=useContext(Calm);
  const guard=useContext(GuardSettings);
  const [advanced,expandAdvanced]=useState(()=>{try{return localStorage.getItem("yoai.model.advanced")==="1"}catch{return false}});
  const {begin,finish,phase}=useDeskAction();
  const [cfg, setCfg] = useState<ModelConfigInfo>(EMPTY);
  const [section,setSection]=useState<"models"|"routing"|"health">("models");
  const [expanded,setExpanded]=useState(false);
  const [selectedId, setSelectedId] = useState("");
  const [draft, setDraft] = useState<Draft>(EMPTY_DRAFT);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [roles, setRoles] = useState<RoutingRoles>({ compaction: "", subagent: "", vision: "" });
  const [fallbackIds, setFallbackIds] = useState<string[]>([]);
  const [drillResult, setDrillResult] = useState<ModelDrillResult | null>(null);
  const [fingerprintResult, setFingerprintResult] = useState<ModelFingerprintResult | null>(null);
  const [fingerprintSamples, setFingerprintSamples] = useState(3);
  const [fpSchedule, setFpSchedule] = useState<ModelFingerprintSchedule>(DEFAULT_SCHEDULE);
  const [fpTrend, setFpTrend] = useState<ModelFingerprintTrend | null>(null);
  const [fpEnabled, setFpEnabled] = useState(false);
  const [fpIntervalValue, setFpIntervalValue] = useState("1");
  const [fpIntervalUnit, setFpIntervalUnit] = useState<"hour" | "day">("day");
  const pending = useRef<"" | "test" | "save" | "switch" | "delete" | "routing" | "drill"
    | "fingerprint" | "fingerprint_baseline" | "fingerprint_schedule">("");

  const hydrate = useCallback((config: ModelConfigInfo) => {
    const picked = pickActive(config);
    setSelectedId(picked.id);
    setDraft(picked.draft);
    setRoles(rolesFromConfig(config));
    setFallbackIds([...(config.fallback_ids ?? [])]);
    const sched = { ...DEFAULT_SCHEDULE, ...(config.fingerprint_schedule ?? {}) };
    setFpSchedule(sched);
    setFpEnabled(sched.enabled);
    const parts = intervalParts(sched.interval_minutes);
    setFpIntervalValue(parts.value);
    setFpIntervalUnit(parts.unit);
    setFpTrend(config.fingerprint_trend ?? null);
  }, []);

  const refresh = useCallback(() => {
    void ipc.getModelConfig().catch(e=>{finish("refresh",false);setNotice(String(e))});
  }, [finish]);

  useEffect(() => {
    const off = ipc.onMessage((m) => {
      if (m.type === "model.config") {
        finish("refresh");
        const config = { ...EMPTY, ...(m as ModelConfigMsg).config };
        setCfg(config);
        hydrate(config);
      }
      if (m.type === "model.fingerprint_event") {
        const ev = m as ModelFingerprintEventMsg;
        setFingerprintResult(ev.fingerprint);
        setFpSchedule({ ...DEFAULT_SCHEDULE, ...ev.schedule });
        if (ev.trend) setFpTrend(ev.trend);
        setNotice(ev.alert
          ? `定时指纹检测提醒：${ev.fingerprint.message}`
          : `定时指纹检测完成：${ev.fingerprint.message}`);
        return;
      }
      if (m.type === "model.config_ack") {
        const ack = m as ModelConfigAckMsg;
        const action = pending.current;
        finish(action,!!ack.config||!!ack.fingerprint_schedule);
        setNotice(ack.message);
        if (ack.drill) setDrillResult(ack.drill);
        if (ack.fingerprint) setFingerprintResult(ack.fingerprint);
        if (ack.config?.fingerprint_trend) setFpTrend(ack.config.fingerprint_trend);
        if (ack.fingerprint_schedule) {
          const sched = { ...DEFAULT_SCHEDULE, ...ack.fingerprint_schedule };
          setFpSchedule(sched);
          if (action === "fingerprint_schedule") {
            setFpEnabled(sched.enabled);
            const parts = intervalParts(sched.interval_minutes);
            setFpIntervalValue(parts.value);
            setFpIntervalUnit(parts.unit);
          }
        }
        if (action === "fingerprint_baseline") {
          setFingerprintResult((prev) => {
            if (!prev || !prev.snapshot) return prev;
            const s = prev.snapshot;
            return {
              ...prev,
              comparison: {
                verdict: "baseline", baseline_id: s.id, baseline_at: s.created_at,
                baseline_passed: s.passed, baseline_total: s.total,
                baseline_pass_rate: s.pass_rate, passed_delta: 0, pass_rate_delta: 0,
                latency_delta_ms: 0, reasoning_tokens_delta: 0, reasoning_chars_delta: 0,
                refusal_delta: 0, truncated_delta: 0,
                reasons: ["已将本次结果设为基线"], baseline_created: true,
              },
            };
          });
        }
        if (ack.config) {
          const config = { ...EMPTY, ...ack.config };
          setCfg(config);
          // 测试连接 / 测指纹 / 设基线都不覆盖用户正在编辑但还没保存的内容
          if (!["test", "fingerprint", "fingerprint_baseline"].includes(action)) hydrate(config);
        }
        pending.current = "";
        setBusy(false);
      }
      if (m.type === "error" && m.stage === "model") {
        finish(pending.current||"refresh",false);
        setNotice(m.message);
        if (pending.current === "drill") setDrillResult(null);
        if (pending.current === "fingerprint") setFingerprintResult(null);
        pending.current = "";
        setBusy(false);
      }
    });
    refresh();
    return off;
  }, [refresh, hydrate, finish]);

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
    setFingerprintResult(null);
    setNotice("");
  };

  const startNew = () => {
    setExpanded(true);
    setSelectedId(NEW_ID);
    setDraft({ ...EMPTY_DRAFT });
    setFingerprintResult(null);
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
      .catch((e) => { finish(pending.current,false); pending.current = ""; setNotice(String(e)); setBusy(false); });
  };
  const save = () => {
    begin("save");
    pending.current = "save";
    setNotice("正在保存并生效…");
    setBusy(true);
    void ipc.setModelConfig({
      ...draftPayload(),
      provider_id: providerIdForDraft,
      provider_name: draft.name.trim(),
    }).catch((e) => { finish(pending.current,false); pending.current = ""; setNotice(String(e)); setBusy(false); });
  };
  const switchProvider = (id: string) => {
    pending.current = "switch";
    setNotice("正在切换供应商…");
    setBusy(true);
    void ipc.switchModelProvider(id)
      .catch((e) => { finish(pending.current,false); pending.current = ""; setNotice(String(e)); setBusy(false); });
  };
  const removeProvider = (p: ModelProviderInfo) => {
    if (!window.confirm(`确定删除供应商「${p.name}」？保存的 API Key 也会一并删除。`)) return;
    pending.current = "delete";
    setNotice("正在删除供应商…");
    setBusy(true);
    void ipc.deleteModelProvider(p.id)
      .catch((e) => { finish(pending.current,false); pending.current = ""; setNotice(String(e)); setBusy(false); });
  };
  const saveRouting = () => {
    begin("routing");
    pending.current = "routing";
    setNotice("正在保存模型编排…");
    setBusy(true);
    void ipc.setModelRouting({
      roles: { compaction: roles.compaction, subagent: roles.subagent, vision: roles.vision },
      fallback_ids: fallbackIds,
    }).catch((e) => { finish(pending.current,false); pending.current = ""; setNotice(String(e)); setBusy(false); });
  };
  const drill = () => {
    pending.current = "drill";
    setNotice("正在演练回退链…");
    setDrillResult(null);
    setBusy(true);
    void ipc.drillModelFailover("main")
      .catch((e) => { finish(pending.current,false); pending.current = ""; setNotice(String(e)); setBusy(false); });
  };
  const fingerprint = () => {
    pending.current = "fingerprint";
    const eta = fingerprintSamples <= 1 ? "约 20 秒" : fingerprintSamples <= 3 ? "约 1 分钟" : "约 1 分半";
    setNotice(`正在测指纹：8 个固定短探针 × ${fingerprintSamples} 次采样，${eta}…`);
    setFingerprintResult(null);
    setBusy(true);
    void ipc.runModelFingerprint({
      ...draftPayload(),
      provider_id: providerIdForDraft,
      provider_name: draft.name.trim(),
      samples: fingerprintSamples,
    }).catch((e) => { finish(pending.current,false); pending.current = ""; setNotice(String(e)); setBusy(false); });
  };
  const saveFingerprintBaseline = () => {
    if (!fingerprintResult?.snapshot) return;
    pending.current = "fingerprint_baseline";
    setNotice("正在保存指纹基线…");
    setBusy(true);
    void ipc.setModelFingerprintBaseline(fingerprintResult.key, fingerprintResult.snapshot.id)
      .catch((e) => { finish(pending.current,false); pending.current = ""; setNotice(String(e)); setBusy(false); });
  };
  const saveFingerprintSchedule = () => {
    const raw = Number(fpIntervalValue);
    if (!Number.isFinite(raw) || raw <= 0) {
      setNotice("请输入有效的定时间隔");
      return;
    }
    const minutes = Math.round(fpIntervalUnit === "hour" ? raw * 60 : raw * 1440);
    if (minutes < 60 || minutes > 30 * 24 * 60) {
      setNotice("定时间隔需在 1 小时到 30 天之间");
      return;
    }
    begin("fingerprint_schedule");
    pending.current = "fingerprint_schedule";
    setNotice("正在保存指纹定时设置…");
    setBusy(true);
    void ipc.setModelFingerprintSchedule({
      enabled: fpEnabled,
      interval_minutes: minutes,
      samples: 1,
    }).catch((e) => { finish(pending.current,false); pending.current = ""; setNotice(String(e)); setBusy(false); });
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
  const fpSnap = fingerprintResult?.snapshot ?? null;

  const baseline=selectedId===NEW_ID?EMPTY_DRAFT:selectedProvider?draftFromProvider(selectedProvider):draftFromConfig(cfg);
  const changed=JSON.stringify(draft)!==JSON.stringify(baseline);
  const routingChanged=JSON.stringify(roles)!==JSON.stringify(rolesFromConfig(cfg))||JSON.stringify(fallbackIds)!==JSON.stringify(cfg.fallback_ids??[]);
  const savedInterval=intervalParts(fpSchedule.interval_minutes);
  const scheduleChanged=fpEnabled!==fpSchedule.enabled||savedInterval.value!==fpIntervalValue||savedInterval.unit!==fpIntervalUnit;
  const editor=(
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
            <button type="button" onClick={test} aria-busy={busy&&pending.current==="test"}
                    disabled={busy || !draft.base_url.trim() || !draft.model.trim()}>
              {busy&&pending.current==="test"?"正在测试…":"测试连接"}
            </button>
            <button type="button" className="primary" onClick={save}
                    disabled={busy || !draft.base_url.trim() || !draft.model.trim()}>
              <DeskAction name="save" phase={phase}/>保存并生效
            </button>
          </div>
          <p className="model-config-hint">
            保存后立即生效。密钥留空会保留原值，上下文窗口留空时按模型名推断。
          </p>
        </section>
  );
  return (
    <div className="model-config-page" data-settings-dirty={changed||routingChanged||scheduleChanged}>
      <header className="boundary-head">
        <div>
          <h2>模型配置</h2>
          <p>配置保存在本机，已保存的密钥不会回显。</p>
        </div>
        <button type="button" onClick={()=>guard(()=>{begin("refresh");refresh()})} disabled={busy||phase==="refresh:wait"}><DeskAction name="refresh" phase={phase}/>刷新</button>
      </header>
      {notice && (
        <Notice role="status" label="配置提示" onClose={() => setNotice("")}>{notice}</Notice>
      )}

      {calm&&<button className="advanced-toggle" aria-expanded={advanced} onClick={()=>{
        if(advanced)setSection("models");
        try{localStorage.setItem("yoai.model.advanced",advanced?"0":"1")}catch{/* 本次有效 */}
        expandAdvanced(!advanced);
      }}>{advanced?"收起高级配置":"高级配置 · 调度与监测"}</button>}
      {(!calm||advanced)&&<div className="work-tabs" role="group" aria-label="模型管理">
        {([["models","我的模型"],["routing","智能调度"],["health","健康监测"]] as const).map(([id,label])=>
          <button key={id} aria-current={section===id?"page":undefined} onClick={()=>setSection(id)}>{label}</button>)}
      </div>}
      {section==="models"&&<>
      {activeConfigured && (
        <div className="model-config-state" role="status">
          <span>当前已配置：{active?.name ? `${active.name} · ` : ""}
          {activeBackend === "responses" ? "Responses API" : "OpenAI 兼容网关"} · {activeModel}</span>
          {active&&<small className="provider-health">近期调用 · {healthLabel(health[active.id])}</small>}
        </div>
      )}

      <div className="model-config-layout">
        <aside className="provider-sidebar" aria-label="供应商列表">
          <div className="provider-sidebar-head">
            <span>供应商</span>
            <button type="button" className="provider-add" onClick={()=>changed?guard(startNew):startNew()} disabled={busy}>
              + 新增
            </button>
          </div>
          <div className="provider-list">
            {providers.length === 0 && (
              <p className="provider-empty">填写下方信息即可添加第一个供应商。</p>
            )}
            {isNew&&editor}
            {providers.map((p) => (
              <div key={p.id}
                   className={`provider-item${expanded && selectedId === p.id ? " is-selected" : ""}${p.active ? " is-active" : ""}`}>
                <button type="button" className="provider-main" aria-expanded={expanded&&selectedId===p.id} disabled={busy} onClick={()=>{
                  if(selectedId===p.id)setExpanded(!expanded);
                  else {const pick=()=>{selectProvider(p);setExpanded(true)};if(changed)guard(pick);else pick()}
                }}>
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
                  <small>{p.configured?healthLabel(health[p.id]):"待配置"}</small>
                  <span className="provider-caret" aria-hidden="true">⌄</span>
                </button>
                <div className="provider-item-actions">
                  {!p.active && (
                    <button type="button" onClick={() => guard(()=>switchProvider(p.id))}
                            disabled={busy || !p.configured}
                            title={p.configured ? "切换为当前供应商" : "请先补全 Base URL、API Key 和模型名"}>
                      切换
                    </button>
                  )}
                  <button type="button" className="danger" onClick={() => guard(()=>removeProvider(p))} disabled={busy}>
                    删除
                  </button>
                </div>
                {expanded&&selectedId===p.id&&editor}
              </div>
            ))}
          </div>
        </aside>

      </div>

      </>}
      {section==="health"&&<>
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

      <section className="fp-schedule-card">
        <div className="fp-schedule-head"><h3>手动检测</h3></div>
        <div className="model-config-actions">
          <label>检测目标 <select aria-label="指纹检测目标" value={selectedId} disabled={busy}
            onChange={e=>{const p=providers.find(p=>p.id===e.target.value);if(p)selectProvider(p)}}>
            {isNew&&<option value={selectedId}>新增配置</option>}
            {providers.map(p=><option key={p.id} value={p.id}>{p.name} · {p.model}</option>)}
          </select></label>
            <button type="button" onClick={fingerprint}
                    disabled={busy || !draft.base_url.trim() || !draft.model.trim()}
                    title="发送固定短探针，保存行为基线并检测降级/换模型">
              测指纹
            </button>
            <label className="fp-samples-pick" title="每道探针重复采样次数；次数越多越稳，耗时与 token 等比例增加">
              <span>每题采样</span>
              <select aria-label="测指纹采样次数" value={fingerprintSamples} disabled={busy}
                      onChange={(e) => setFingerprintSamples(Number(e.target.value))}>
                <option value={1}>1 次（最快）</option>
                <option value={3}>3 次（推荐）</option>
                <option value={5}>5 次（更稳）</option>
              </select>
            </label>
        </div>
        <p className="model-config-hint">使用当前编辑值向 {hostOf(draft.base_url)||"所选供应商"} 发送固定探针，消耗 token。首次检测建立基线，之后对比行为变化。</p>
      </section>
      <section className="fp-schedule-card" aria-label="指纹定时监控">
        <div className="fp-schedule-head">
          <h3>定时检测</h3>
          <span className={`fp-badge ${fpSchedule.enabled ? "is-stable" : ""}`}>
            {fpSchedule.enabled ? "已开启" : "已关闭"}
          </span>
          <span className="fp-target">
            当前生效：{activeProvider ? `${activeProvider.name} · ${activeProvider.model}` : "未配置"}
          </span>
          {fpSchedule.last_attempt_at && (
            <span className="fp-time">上次 {formatSnapshotTime(fpSchedule.last_attempt_at)}</span>
          )}
        </div>
        <div className="fp-schedule-controls">
          <label className="fp-schedule-toggle">
            <input type="checkbox" checked={fpEnabled} disabled={busy}
                   onChange={(e) => setFpEnabled(e.target.checked)} />
            <span>启用定时检测</span>
          </label>
          <label className="fp-schedule-interval">
            <span>间隔</span>
            <input type="number" min={1} max={fpIntervalUnit === "hour" ? 720 : 30} step={1}
                   aria-label="指纹检测间隔" value={fpIntervalValue} disabled={busy}
                   onChange={(e) => setFpIntervalValue(e.target.value)} />
            <select aria-label="指纹检测间隔单位" value={fpIntervalUnit} disabled={busy}
                    onChange={(e) => setFpIntervalUnit(e.target.value as "hour" | "day")}>
              <option value="hour">小时</option>
              <option value="day">天</option>
            </select>
          </label>
          <button type="button" onClick={saveFingerprintSchedule} disabled={busy}>
            <DeskAction name="fingerprint_schedule" phase={phase}/>保存定时
          </button>
          <span className="fp-schedule-note">
            定时每次 8 次短请求（每题 1 次，最省 token）；开启后从下一周期开始，不会立即消耗 token。
          </span>
        </div>
        <p className="fp-schedule-status">
          {fpSchedule.enabled && fpSchedule.next_run_at
            ? `下次检测：${formatSnapshotTime(fpSchedule.next_run_at)}`
            : "默认关闭；开启后只在到点时自动跑指纹，不会提交对话任务。"}
          {fpSchedule.last_attempt_at && fpSchedule.last_verdict && (
            <>
              {" · "}上次结果：
              <span className={`fp-schedule-verdict is-${fpSchedule.last_verdict}`}>
                {FP_VERDICT_LABEL[fpSchedule.last_verdict] ?? fpSchedule.last_verdict}
              </span>
              {fpSchedule.last_message ? `（${fpSchedule.last_message}）` : ""}
            </>
          )}
        </p>
        {fpTrend && fpTrend.items.length > 0 && (
          <details className="fp-trend">
            <summary>最近 {fpTrend.items.length} 次指纹趋势</summary>
            <div className="fp-trend-list">
              {fpTrend.items.map((item) => (
                <div key={item.id} className="fp-trend-row">
                  <span className="fp-trend-time">{formatSnapshotTime(item.created_at)}</span>
                  <span className={`fp-trend-verdict is-${item.verdict}`}>
                    {FP_VERDICT_LABEL[item.verdict] ?? item.verdict}
                  </span>
                  <span className="fp-trend-bar-wrap" aria-hidden="true">
                    <span className="fp-trend-bar"
                          style={{ width: `${Math.max(0, Math.min(100, item.pass_rate))}%` }} />
                  </span>
                  <span className="fp-trend-num">{item.passed}/{item.total}</span>
                  <span className="fp-trend-meta">{item.avg_latency_ms}ms</span>
                  <span className="fp-trend-meta">{item.avg_completion_tokens} tok/次</span>
                </div>
              ))}
            </div>
          </details>
        )}
      </section>

      {fingerprintResult && (
        <section className={`model-fingerprint-card verdict-${fingerprintResult.comparison?.verdict ?? "error"}`}
                 aria-label="模型指纹结果">
          <div className="fp-head">
            <h3>模型指纹</h3>
            {fingerprintResult.snapshot && fingerprintResult.comparison && (
              <span className={`fp-badge is-${fingerprintResult.comparison.verdict}`}>
                {FP_VERDICT_LABEL[fingerprintResult.comparison.verdict] ?? "已测量"}
              </span>
            )}
            {!fingerprintResult.ok && <span className="fp-badge is-suspicious">测量失败</span>}
            <span className="fp-target">
              {fingerprintResult.provider.name || fingerprintResult.provider.host || "当前供应商"}
              {" · "}{fingerprintResult.provider.model || "未填模型"}
            </span>
            {fingerprintResult.snapshot && (
              <span className="fp-time">{formatSnapshotTime(fingerprintResult.snapshot.created_at)}</span>
            )}
            {fingerprintResult.ok && fingerprintResult.snapshot && (
              <button type="button" className="fp-baseline-btn" onClick={saveFingerprintBaseline}
                      disabled={busy || fingerprintResult.comparison?.verdict === "baseline"}>
                {fingerprintResult.comparison?.verdict === "baseline" ? "已是基线" : "设为基线"}
              </button>
            )}
          </div>
          {!fingerprintResult.ok || !fingerprintResult.snapshot ? (
            <p className="fp-error">{fingerprintResult.message || fingerprintResult.error}</p>
          ) : (
            <>
              <div className="fp-summary">
                <span>
                  通过 <strong>{fingerprintResult.snapshot.passed}/{fingerprintResult.snapshot.total}</strong>
                  {fingerprintResult.snapshot.samples_per_probe && fingerprintResult.snapshot.samples_per_probe > 1
                    ? `（每题 ${fingerprintResult.snapshot.samples_per_probe} 次）` : ""}
                </span>
                <span>平均延迟 <strong>{fingerprintResult.snapshot.avg_latency_ms}ms</strong></span>
                <span>平均输出 <strong>{fingerprintResult.snapshot.avg_completion_tokens ?? fingerprintResult.snapshot.completion_tokens} tok/次</strong></span>
                {((fingerprintResult.snapshot.avg_reasoning_tokens ?? 0) > 0
                  || (fingerprintResult.snapshot.avg_reasoning_chars ?? fingerprintResult.snapshot.reasoning_chars) > 0) && (
                  <span>
                    平均推理 <strong>{(fingerprintResult.snapshot.avg_reasoning_tokens ?? 0) > 0
                      ? `${fingerprintResult.snapshot.avg_reasoning_tokens} tok/次`
                      : `${Math.round(fingerprintResult.snapshot.avg_reasoning_chars ?? fingerprintResult.snapshot.reasoning_chars)} 字/次`}</strong>
                  </span>
                )}
                <span>返回模型 <strong>{fingerprintResult.snapshot.meta.returned_models.join(" / ") || "未返回"}</strong></span>
              </div>
              {fingerprintResult.comparison && (
                <ul className="fp-reasons">
                  {fingerprintResult.comparison.reasons.map((reason, i) => (
                    <li key={i}>{reason}</li>
                  ))}
                </ul>
              )}
              <details className="fp-details">
                <summary>查看 {fingerprintResult.snapshot.probes.length} 个探针详情</summary>
                <div className="fp-probes">
                  {fingerprintResult.snapshot.probes.map((p) => (
                    <div key={p.id} className={`fp-probe ${p.passed ? "is-ok" : "is-fail"}`}>
                      <span className="fp-probe-dot" aria-hidden="true" />
                      <strong className="fp-probe-label">{p.label}</strong>
                      <span className="fp-probe-status">
                        {p.samples > 1 ? `${p.passed_count}/${p.samples} 通过` : (p.passed ? "通过" : "未通过")}
                      </span>
                      <span className="fp-probe-latency">{p.latency_ms}ms</span>
                      <small className="fp-probe-answer">
                        {p.error_count
                          ? `错误 ${p.error_count}/${p.samples}：${p.error}`
                          : `回答：${p.answer || "（空）"}`}
                      </small>
                    </div>
                  ))}
                </div>
              </details>
              <p className="fp-foot">
                裸 API 探针：不带 YoAi 系统提示词、不带工具、temperature 0，每题 {fpSnap?.samples_per_probe ?? 1} 次采样。
                {fingerprintResult.comparison?.baseline_at && ` 基线时间 ${formatSnapshotTime(fingerprintResult.comparison.baseline_at)}。`}
                {` 历史 ${fingerprintResult.history_count} 次。`}
                按通过率与每次请求均值对比；单轮结果仅作筛查，建议在固定时段连续复测确认。
              </p>
            </>
          )}
        </section>
      )}

      </>}
      {section==="routing"&&<section className="model-orchestration" aria-label="模型编排">
        <div className="orchestration-head">
          <div>
            <h3>模型编排</h3>
            <p>按角色分配供应商；主对话失败时按回退链自动切换，上下文不中断。</p>
          </div>
          <button type="button" className="orchestration-refresh" onClick={()=>guard(()=>{begin("refresh");refresh()})} disabled={busy||phase==="refresh:wait"}>
            <DeskAction name="refresh" phase={phase}/>刷新状态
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

        <div className="model-config-actions">
          <button type="button" className="primary" onClick={saveRouting} disabled={busy}>
            <DeskAction name="routing" phase={phase}/>保存编排
          </button>
        </div>
      </section>}
    </div>
  );
}