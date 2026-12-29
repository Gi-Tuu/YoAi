import { PageRefresh } from "./PageRefresh";
import { EmptyState } from "./EmptyState";
import { Calendar, Sky, slots, minutes, offset, clock, stamp } from "./ScheduleSky";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ipc } from "../lib/ipc";
import { Collapse } from "./Collapse";
import { Notice } from "./Notice";
import type {
  ScheduleJob, ScheduleJobDraft, ScheduleNotifyTarget, ScheduleRun, ScheduleRunState,
  ScheduleTrigger, ScheduleTriggerKind,
} from "../types/ipc";

const WEEK = ["一", "二", "三", "四", "五", "六", "日"];

const KIND_LABEL: Record<ScheduleTriggerKind, string> = {
  once: "一次", interval: "固定间隔", daily: "每天", weekly: "每周", cron: "cron 表达式", event: "事件触发",
};

const STATE_LABEL: Record<ScheduleRunState, string> = {
  running: "运行中", ok: "成功", failed: "失败", timeout: "超时", interrupted: "中断", skipped: "跳过",
};

const EVENT_LABEL: Record<string, string> = {
  app_started: "应用启动时", goal_created: "新建目标时",
  goal_status_changed: "目标状态变化时", goal_stale: "目标长时间未更新时",
};

type Filter = "all" | "active" | "paused";
type Notice = { ok: boolean; text: string } | null;

// ---------------- 时间辅助 ----------------

const pad = (n: number) => String(n).padStart(2, "0");

/** datetime-local 的值（本地时间，无时区）→ 带本地偏移的 ISO。 */
export function localInputToIso(value: string): string {
  const d = new Date(value);
  if (!value || Number.isNaN(d.getTime())) return "";
  const off = -d.getTimezoneOffset();
  const sign = off >= 0 ? "+" : "-";
  const abs = Math.abs(off);
  const base = value.length === 16 ? `${value}:00` : value.slice(0, 19);
  return `${base}${sign}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`;
}

/** ISO → datetime-local 的值（本地时间）。 */
export function isoToLocalInput(iso: string | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function fmt(iso: string | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}` +
    `（周${WEEK[(d.getDay() + 6) % 7]}）`;
}

function reasonLabel(reason: string): string {
  if (reason === "schedule") return "定时";
  if (reason === "misfire") return "补跑";
  if (reason === "manual") return "手动";
  if (reason === "retry_interrupted") return "中断重跑";
  if (reason.startsWith("event:")) return EVENT_LABEL[reason.slice(6)] ?? "事件";
  return reason;
}

// ---------------- 表单 ----------------

interface FormState {
  id: string;
  name: string;
  prompt: string;
  enabled: boolean;
  kind: ScheduleTriggerKind;
  at: string;            // datetime-local
  everyMinutes: string;
  time: string;
  weekdays: number[];
  expr: string;
  event: string;
  staleDays: string;
  tz: string;
  activeHours: string;
  idleOnly: boolean;
  scratch: string;
  allowedTools: string;
  notifyTargets: string[];
  notifyOn: ("ok" | "failed")[];
  notifyFiles: boolean;
  watchMode: boolean;
  watchCooldownMin: string;
  probeUrls?: string;
  probeMethod?: string;
  probeHeaders?: string;
  probeBody?: string;
  probeTlsWarn?: boolean;
  probeSlowCheck?: boolean;
}

function formatProbeHeaders(raw: unknown): string {
  if (!raw || typeof raw !== "object") return "";
  return Object.entries(raw as Record<string, unknown>).map(([k, v]) => `${k}: ${String(v ?? "")}`).join("\n");
}

export function parseProbeHeaders(text: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const line of String(text || "").split(/\r?\n/)) {
    const s = line.trim();
    if (!s) continue;
    const idx = s.indexOf(":");
    if (idx <= 0) continue;
    const k = s.slice(0, idx).trim();
    const v = s.slice(idx + 1).trim();
    if (k && !/[\r\n]/.test(v)) out[k] = v;
  }
  return out;
}

/** 线上守望开箱模板：共用「正常只回 NO_REPLY，异常输出简短原因」契约，收敛与去重由后端机制处理。 */
export const WATCH_TEMPLATES: { key: string; label: string; name: string; everyMinutes: string; prompt: string; probeUrls?: string }[] = [
  {
    key: "site",
    label: "🌐 网站 / API 零Token探针守望",
    name: "网站/API 零Token探针守望",
    everyMinutes: "10",
    probeUrls: "https://github.com",
    prompt:
      "这是「零 Token 纯探针先行」任务：平时由纯代码机械探针直接检查下方填写的 URL（HTTP 状态码、延迟、可达性，国内直连失败自动试本机代理），一切正常时 0 Token 直接结束，根本不会唤醒你。\n" +
      "只有机械探针发现连接失败、HTTP 4xx/5xx、超时等异常时才会把你叫醒，并在上方附上实测结果。请基于探针事实简明分析原因（如 CDN/证书/服务宕机/网络波动），用不超过 3 行中文给出告警与建议；若你判断是误报，只回复 NO_REPLY。",
  },
  {
    key: "github",
    label: "🐙 GitHub 新 Issue / PR 守望",
    name: "GitHub 仓库动态守望",
    everyMinutes: "30",
    prompt:
      "请用 web_fetch 抓取 https://api.github.com/repos/Gi-Tuu/YoAi/issues（可换成你要盯的 owner/repo，不要带 ? 查询参数）。\n" +
      "检查返回 JSON 中 issues 列表里的标题与创建时间：若没有未关闭的新 issue（或只有 PR），只回复 NO_REPLY；\n" +
      "若发现近 24 小时内新建的非 PR 外部 issue 或值得关注的 bug 反馈，用不超过 4 行列出标题、链接与一句话摘要。" +
      "若 web_fetch 返回 ok=false，只有 error 含连接超时/网络错误/HTTP 5xx 时才报告接口异常，其余情况回复 NO_REPLY。",
  },
  {
    key: "custom",
    label: "🛠 自定义线上指标守望",
    name: "自定义线上守望",
    everyMinutes: "15",
    prompt:
      "请检查以下线上指标（在此写清网址或检查方法与异常阈值，只使用只读的 web_fetch / web_search 工具，URL 不带查询参数）：\n" +
      "1. 检查对象：https://github.com\n2. 异常条件：连接失败、超时或内容显示服务维护中。\n" +
      "一切正常时只回复 NO_REPLY；只有触发异常条件时才用不超过 3 行中文说明发生了什么、影响和建议处理。",
  },
];

function emptyForm(): FormState {
  return {
    id: "", name: "", prompt: "", enabled: true, kind: "daily", at: "", everyMinutes: "30",
    time: "09:00", weekdays: [0, 1, 2, 3, 4], expr: "", event: "app_started", staleDays: "3",
    tz: "", activeHours: "", idleOnly: true, scratch: "", allowedTools: "",
    notifyTargets: [], notifyOn: ["ok", "failed"], notifyFiles: true,
    watchMode: false, watchCooldownMin: "30", probeUrls: "",
    probeMethod: "GET", probeHeaders: "", probeBody: "", probeTlsWarn: false, probeSlowCheck: false,
  };
}

function formFromJob(job: ScheduleJob): FormState {
  const t = job.trigger;
  return {
    id: job.id, name: job.name, prompt: job.prompt, enabled: job.enabled, kind: t.kind,
    at: isoToLocalInput(t.at), everyMinutes: String(Math.round((t.every_s ?? 1800) / 60)),
    time: t.time || "09:00", weekdays: t.weekdays ?? [], expr: t.expr ?? "",
    event: t.event || "app_started", staleDays: String((t.params?.days as number | undefined) ?? 3),
    tz: t.tz ?? "", activeHours: job.active_hours, idleOnly: job.idle_only,
    scratch: job.scratch ?? "", allowedTools: job.allowed_tools.join(", "),
    notifyTargets: [...(job.notify_targets ?? [])],
    notifyOn: [...(job.notify_on ?? ["ok", "failed"])],
    notifyFiles: job.notify_files ?? true,
    watchMode: Boolean(job.watch_mode),
    watchCooldownMin: String(Math.max(1, Math.round((job.watch_cooldown_s ?? 1800) / 60))),
    probeUrls: ((job.probe as { urls?: string[] } | undefined)?.urls ?? []).join("\n"),
    probeMethod: String(job.probe?.method || "GET"),
    probeHeaders: formatProbeHeaders(job.probe?.headers),
    probeBody: String(job.probe?.body || ""),
    probeTlsWarn: Number(job.probe?.tls_warn_days || 0) > 0,
    probeSlowCheck: Number(job.probe?.slowdown_factor || 0) > 0,
  };
}

export function draftFromForm(f: FormState): ScheduleJobDraft {
  let trigger: ScheduleTrigger;
  switch (f.kind) {
    case "once": trigger = { kind: "once", at: localInputToIso(f.at) }; break;
    case "interval": trigger = { kind: "interval", every_s: Math.round(Number(f.everyMinutes) * 60) }; break;
    case "daily": trigger = { kind: "daily", time: f.time }; break;
    case "weekly": trigger = { kind: "weekly", weekdays: [...f.weekdays].sort(), time: f.time }; break;
    case "cron": trigger = { kind: "cron", expr: f.expr.trim() }; break;
    default:
      trigger = { kind: "event", event: f.event,
                  params: f.event === "goal_stale" ? { days: Number(f.staleDays) } : {} };
  }
  if (f.tz.trim()) trigger.tz = f.tz.trim();
  const draft: ScheduleJobDraft = {
    name: f.name.trim(), prompt: f.prompt.trim(), enabled: f.enabled, trigger,
    active_hours: f.activeHours.trim(),
    idle_only: f.watchMode ? false : f.idleOnly,
    // 清单留空 = 没有清单（照常运行）；有内容才作为检查清单附在任务后面
    scratch: f.scratch.trim() ? f.scratch : null,
    allowed_tools: f.allowedTools.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean),
    notify_targets: [...f.notifyTargets],
    notify_on: f.watchMode ? ["failed"] : [...f.notifyOn],
    notify_files: f.watchMode ? false : f.notifyFiles,
    watch_mode: f.watchMode,
    watch_cooldown_s: Math.max(60, Math.round(Number(f.watchCooldownMin || "30") * 60) || 1800),
    ...(f.watchMode ? { misfire: "skip" as const } : {}),
    probe: (() => {
      const urls = String(f.probeUrls ?? "").split(/[\s,，]+/).map((s) => s.trim()).filter((s) => s.startsWith("http://") || s.startsWith("https://"));
      if (!urls.length) return {};
      const method = String(f.probeMethod || "GET").toUpperCase();
      return {
        urls: urls.slice(0, 10),
        method: ["GET", "POST", "PUT", "HEAD"].includes(method) ? method : "GET",
        headers: parseProbeHeaders(f.probeHeaders || ""),
        body: method === "POST" || method === "PUT" ? String(f.probeBody || "") : "",
        tls_warn_days: f.probeTlsWarn ? 14 : 0,
        slowdown_factor: f.probeSlowCheck ? 3 : 0,
      };
    })(),
  };
  if (f.id) draft.id = f.id;
  return draft;
}

function JobForm({ initial, readOnly, notifyTargets, onSave, onCancel }: {
  initial: FormState; readOnly: boolean; notifyTargets: ScheduleNotifyTarget[];
  onSave: (draft: ScheduleJobDraft) => void; onCancel: () => void;
}) {
  const [phrase,setPhrase]=useState("");
  const [hint,setHint]=useState("");
  function parse(){
    const match=phrase.trim().match(/^(每天|每周[一二三四五六日天]|工作日|明天|今天)\s*(上午|早上|下午|晚上|中午)?\s*([零一二两三四五六七八九十\d]+)(?:点(半|\d{1,2}分?)?|[:：](\d{2}))[，,、\s]*(.+)$/);
    if(!match)return setHint("试试「每周五晚上八点，帮我整理本周工作」");
    const [,cycle="",period="",num="",part,min,body=""]=match;
    const h=Number(num.replace("十二","12").replace("十一","11").replace("十","10").replace("两","2").replace(/[零一二三四五六七八九]/g,c=>String("零一二三四五六七八九".indexOf(c))));
    const mm=part==="半"?30:parseInt(part||min||"0");
    if(h>23||mm>59||!body.trim())return setHint("请检查任务时间和内容");
    const hour=h+(["晚上","下午","中午"].includes(period)&&h<12?12:0);
    const time=pad(hour)+":"+pad(mm);
    const once=["明天","今天"].includes(cycle);
    const at=stamp(offset(new Date(),cycle==="今天"?0:1))+"T"+time;
    setF(old=>({...old,kind:once?"once":cycle==="每天"?"daily":"weekly",time,at,
      weekdays:cycle==="工作日"?[0,1,2,3,4]:cycle.startsWith("每周")?["一二三四五六日".indexOf(cycle.charAt(2).replace("天","日"))]:old.weekdays,
      name:body.slice(0,24),prompt:body,tz:""}));
    setHint(cycle+" "+time+" · 请核对下方草稿后创建");
  }
  const [f, setF] = useState<FormState>(initial);
  useEffect(() => setF(initial), [initial]);
  const set = <K extends keyof FormState>(key: K, value: FormState[K]) =>
    setF((prev) => ({ ...prev, [key]: value }));
  const toggleDay = (d: number) =>
    set("weekdays", f.weekdays.includes(d) ? f.weekdays.filter((x) => x !== d) : [...f.weekdays, d]);
  const toggleNotifyTarget = (id: string) =>
    set("notifyTargets", f.notifyTargets.includes(id) ? f.notifyTargets.filter((x) => x !== id) : [...f.notifyTargets, id]);
  const toggleNotifyOn = (mode: "ok" | "failed") =>
    set("notifyOn", f.notifyOn.includes(mode) ? f.notifyOn.filter((x) => x !== mode) : [...f.notifyOn, mode]);
  const allTargets: ScheduleNotifyTarget[] = [
    ...notifyTargets,
    ...f.notifyTargets.filter((id) => !notifyTargets.some((t) => t.id === id))
      .map((id) => ({ id, label: `${id}（当前未配置）`, platform: "", ready: false })),
  ];

  return (
    <form className="sched-form" onSubmit={(e) => { e.preventDefault(); if (!readOnly) onSave(draftFromForm(f)); }}>
      <fieldset disabled={readOnly}>
        {!initial.id&&<><div className="sched-row">
          <input style={{flex:1,minWidth:0}} aria-label="一句话新建" value={phrase} placeholder="每周五晚上八点，帮我整理本周工作" onChange={e=>setPhrase(e.target.value)}
            onKeyDown={e=>{if(e.key==="Enter"){e.preventDefault();parse()}}}/>
          <button type="button" onClick={parse}>生成草稿</button>
        </div><small>{hint}</small></>}
        {!initial.id && (
          <div className="sched-watch-presets" style={{ margin: "6px 0 10px", display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}>
            <small className="sched-dim">线上守望模板：</small>
            {WATCH_TEMPLATES.map((tpl) => (
              <button
                key={tpl.key}
                type="button"
                data-testid={`watch-tpl-${tpl.key}`}
                onClick={() => {
                  const tgIds = notifyTargets.filter((t) => t.platform === "telegram").map((t) => t.id);
                  const targets = tgIds.length ? tgIds : ["telegram"];
                  setF((old) => ({
                    ...old,
                    name: tpl.name, prompt: tpl.prompt, kind: "interval", everyMinutes: tpl.everyMinutes,
                    watchMode: true, watchCooldownMin: "30", idleOnly: false,
                    probeUrls: tpl.probeUrls ?? "",
                    probeMethod: "GET", probeHeaders: "", probeBody: "",
                    probeTlsWarn: false, probeSlowCheck: false,
                    notifyTargets: Array.from(new Set([...old.notifyTargets, ...targets])),
                  }));
                  setHint("已填入守望模板：请把检查地址/仓库改成你要盯的对象后保存；平时安静，有异常才推 Telegram 和手机。");
                }}
              >
                {tpl.label}
              </button>
            ))}
          </div>
        )}
        <label>名称
          <input aria-label="任务名称" value={f.name} onChange={(e) => set("name", e.target.value)} />
        </label>
        <label>任务内容
          <textarea aria-label="任务内容" rows={4} value={f.prompt}
                    placeholder="写成不依赖当前对话的完整指令，例如：列出我进行中的目标，每个给一句今天的建议。"
                    onChange={(e) => set("prompt", e.target.value)} />
        </label>

        <div className="sched-row">
          <label>触发方式
            <select aria-label="触发方式" value={f.kind}
                    onChange={(e) => set("kind", e.target.value as ScheduleTriggerKind)}>
              {(Object.keys(KIND_LABEL) as ScheduleTriggerKind[]).map((k) => (
                <option key={k} value={k}>{KIND_LABEL[k]}</option>
              ))}
            </select>
          </label>
          {f.kind === "once" && (
            <label>时间
              <input aria-label="运行时间" type="datetime-local" value={f.at}
                     onChange={(e) => set("at", e.target.value)} />
            </label>
          )}
          {f.kind === "interval" && (
            <label>每隔（分钟，至少 5）
              <input aria-label="间隔分钟" type="number" min={5} value={f.everyMinutes}
                     onChange={(e) => set("everyMinutes", e.target.value)} />
            </label>
          )}
          {(f.kind === "daily" || f.kind === "weekly") && (
            <label>时刻
              <input aria-label="时刻" type="time" value={f.time} onChange={(e) => set("time", e.target.value)} />
            </label>
          )}
          {f.kind === "cron" && (
            <label>表达式
              <input aria-label="cron 表达式" value={f.expr} placeholder="30 9 * * 1-5"
                     onChange={(e) => set("expr", e.target.value)} />
            </label>
          )}
          {f.kind === "event" && (
            <label>事件
              <select aria-label="事件" value={f.event} onChange={(e) => set("event", e.target.value)}>
                {Object.entries(EVENT_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
            </label>
          )}
          {f.kind === "event" && f.event === "goal_stale" && (
            <label>天数
              <input aria-label="停滞天数" type="number" min={1} value={f.staleDays}
                     onChange={(e) => set("staleDays", e.target.value)} />
            </label>
          )}
        </div>

        {f.kind === "weekly" && (
          <div className="sched-week" role="group" aria-label="星期">
            {WEEK.map((w, i) => (
              <button key={w} type="button" aria-pressed={f.weekdays.includes(i)}
                      className={f.weekdays.includes(i) ? "on" : ""} onClick={() => toggleDay(i)}>
                {w}
              </button>
            ))}
          </div>
        )}
        {f.kind === "cron" && <p className="sched-hint">cron 表达式由后端的 croniter 解析，需要先安装 croniter。</p>}

        <div className="sched-check" style={{ padding: "8px 10px", border: "1px solid var(--border, rgba(128,128,128,.2))", borderRadius: 8, marginBottom: 8 }}>
          <label className="sched-check" style={{ fontWeight: 600 }}>
            <input type="checkbox" aria-label="线上守望模式" checked={f.watchMode}
                   onChange={(e) => set("watchMode", e.target.checked)} />
            🌐 线上守望模式（平时安静，异常才推送）
          </label>
          {f.watchMode && (
            <div style={{ marginTop: 6, paddingLeft: 24 }}>
              <small className="sched-dim">正常时只回 NO_REPLY 不推送；异常自动推 Telegram / 手机并去重防刷屏；恢复正常自动报平安。</small>
              <label style={{ display: "block", marginTop: 8 }}>
                <span style={{ fontSize: 12 }}>零 Token 纯探针 URL（可选，一行一个，最多 10 个）</span>
                <textarea
                  aria-label="零Token探针URL"
                  rows={2}
                  style={{ width: "100%", marginTop: 4 }}
                  placeholder={"https://your-site.com\nhttps://api.example.com/health"}
                  value={f.probeUrls ?? ""}
                  onChange={(e) => set("probeUrls", e.target.value)}
                />
                <small className="sched-dim">填了 URL 后：每轮先用纯代码查 HTTP 状态与可达性，正常时 0 Token 完全不调用模型；只有异常才叫醒模型分析并推送。留空则每次都用模型检查。</small>
                <details style={{ marginTop: 6 }}>
                  <summary style={{ cursor: "pointer", fontSize: 12 }}>高级探针（POST/请求头、证书临期与变慢预警）</summary>
                  <div style={{ marginTop: 8, display: "grid", gap: 8 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <span style={{ fontSize: 12 }}>请求方式</span>
                      <select aria-label="探针请求方法" value={f.probeMethod || "GET"}
                              onChange={(e) => set("probeMethod", e.target.value)}>
                        <option value="GET">GET</option>
                        <option value="POST">POST</option>
                        <option value="PUT">PUT</option>
                        <option value="HEAD">HEAD</option>
                      </select>
                    </div>
                    {(f.probeMethod === "POST" || f.probeMethod === "PUT") && (
                      <label style={{ display: "block" }}>
                        <span style={{ fontSize: 12 }}>请求体（JSON 字符串）</span>
                        <input aria-label="探针请求体" style={{ width: "100%", marginTop: 4 }}
                               placeholder='{"ping":1}'
                               value={f.probeBody || ""} onChange={(e) => set("probeBody", e.target.value)} />
                      </label>
                    )}
                    <label style={{ display: "block" }}>
                      <span style={{ fontSize: 12 }}>自定义请求头（每行 Key: Value，仅本地请求使用）</span>
                      <textarea aria-label="探针请求头" rows={2} style={{ width: "100%", marginTop: 4 }}
                                placeholder={"Authorization: Bearer ..."}
                                value={f.probeHeaders || ""} onChange={(e) => set("probeHeaders", e.target.value)} />
                    </label>
                    <label className="sched-check">
                      <input type="checkbox" aria-label="探针证书临期预警" checked={Boolean(f.probeTlsWarn)}
                             onChange={(e) => set("probeTlsWarn", e.target.checked)} />
                      HTTPS 证书少于 14 天到期时预警（纯代码查证书，正常 0 Token）
                    </label>
                    <label className="sched-check">
                      <input type="checkbox" aria-label="探针变慢预警" checked={Boolean(f.probeSlowCheck)}
                             onChange={(e) => set("probeSlowCheck", e.target.checked)} />
                      响应变慢检测（满 4 次基线后，耗时超近期中位数 3 倍且 &gt;1.5 秒时预警）
                    </label>
                  </div>
                </details>
              </label>
              <label style={{ display: "inline-flex", alignItems: "center", gap: 6, marginLeft: 10 }}>
                <span style={{ fontSize: 12 }}>相同告警冷却（分钟）</span>
                <input aria-label="守望冷却分钟" type="number" min={1} style={{ width: 64 }}
                       value={f.watchCooldownMin} onChange={(e) => set("watchCooldownMin", e.target.value)} />
              </label>
            </div>
          )}
        </div>

        <div className="sched-notify" aria-label="结果推送到 IM">
          <div className="sched-notify-head">
            <b>结果推送到 IM</b>
            <small>可选；不选时只保存在 YoAi 会话里</small>
          </div>
          {allTargets.length === 0 ? (
            <p className="sched-hint">还没有可用的消息通道。先到「设置 → 消息通道」配置并启用平台，这里就能选择推送目标。</p>
          ) : (
            <div className="sched-targets">
              {allTargets.map((t) => (
                <label key={t.id} className="sched-check" title={t.id}>
                  <input type="checkbox" checked={f.notifyTargets.includes(t.id)}
                         onChange={() => toggleNotifyTarget(t.id)} />
                  {t.label}{!t.ready && <small>（未连接）</small>}
                </label>
              ))}
            </div>
          )}
          {f.notifyTargets.length > 0 && !f.watchMode && (
            <div className="sched-notify-when">
              <span>推送时机</span>
              <label className="sched-check">
                <input type="checkbox" checked={f.notifyOn.includes("ok")}
                       onChange={() => toggleNotifyOn("ok")} />成功时
              </label>
              <label className="sched-check">
                <input type="checkbox" checked={f.notifyOn.includes("failed")}
                       onChange={() => toggleNotifyOn("failed")} />失败 / 超时 / 中断时
              </label>
              <label className="sched-check">
                <input type="checkbox" checked={f.notifyFiles}
                       onChange={(e) => set("notifyFiles", e.target.checked)} />附带产物文件
              </label>
            </div>
          )}
          {f.notifyTargets.length > 0 && <p className="sched-hint">
            失败通知会带重试入口；Telegram / Discord / 企业微信支持直接发送产物文件，飞书 / 钉钉会把文本类产物内联到消息里。
          </p>}
        </div>

        <details className="sched-advanced">
          <summary>高级设置</summary>
          <div className="sched-row">
            <label>执行时间窗
              <input aria-label="执行时间窗" value={f.activeHours} placeholder="08:00-23:00（留空不限）"
                     onChange={(e) => set("activeHours", e.target.value)} />
            </label>
            <label>时区
              <input aria-label="时区" value={f.tz} placeholder="留空 = 本机时区"
                     onChange={(e) => set("tz", e.target.value)} />
            </label>
          </div>
          <label className="sched-check">
            <input type="checkbox" checked={f.idleOnly} onChange={(e) => set("idleOnly", e.target.checked)} />
            只在我没有对话时运行
          </label>
          <label>检查清单（可选）
            <textarea aria-label="检查清单" rows={3} value={f.scratch} placeholder="- 进行中的目标里有没有 3 天没进展的？"
                      onChange={(e) => set("scratch", e.target.value)} />
          </label>
          <label>额外放行的工具（逗号分隔）
            <input aria-label="额外放行工具" value={f.allowedTools} onChange={(e) => set("allowedTools", e.target.value)} />
          </label>
          <p className="sched-hint">
            定时运行时没人在场，默认只能用只读和记忆类工具。这里可以额外放行，但执行命令、写文件、删除记忆、
            MCP / 技能写操作、管理定时任务这些工具始终不会放行。
          </p>
        </details>

        <label className="sched-check">
          <input type="checkbox" checked={f.enabled} onChange={(e) => set("enabled", e.target.checked)} />
          开启
        </label>
      </fieldset>
      <div className="sched-actions">
        <button type="submit" disabled={readOnly}>{f.id ? "保存" : "创建"}</button>
        <button type="button" onClick={onCancel}>{f.id ? "关闭" : "取消"}</button>
      </div>
    </form>
  );
}

// ---------------- 运行记录 ----------------

const RUNS_PREVIEW = 5;

/** 运行记录收纳：默认只展开最近 5 条，更多点一次再看。 */
function RunsSection({ title, runs, showJob }: { title: string; runs: ScheduleRun[]; showJob: boolean }) {
  const [showAll, setShowAll] = useState(false);
  const visible = showAll ? runs : runs.slice(0, RUNS_PREVIEW);
  return (
    <Collapse title={`${title}（${runs.length}）`} defaultOpen>
      <RunList runs={visible} showJob={showJob} />
      {runs.length > RUNS_PREVIEW && (
        <button type="button" className="boundary-trigger" onClick={() => setShowAll((v) => !v)}>
          {showAll ? `只看最近 ${RUNS_PREVIEW} 条` : `展开全部 ${runs.length} 条`}
        </button>
      )}
    </Collapse>
  );
}

function RunList({ runs, showJob }: { runs: ScheduleRun[]; showJob: boolean }) {
  if (runs.length === 0) return <EmptyState kind="dial" text="还没有运行记录。"/>;
  return (
    <ul className="sched-runs">
      {runs.map((r) => (
        <li key={`${r.run_id}-${r.state}`}>
          <div className="sched-run-head">
            <span className={`sched-state st-${r.state}`}>{r.quiet && r.state === "ok" ? "安静" : STATE_LABEL[r.state]}</span>
            {showJob && <b>{r.job_name || r.job_id}</b>}
            <span className="sched-dim">{fmt(r.started_at)} · {reasonLabel(r.reason)}</span>
          </div>
          {r.summary && !r.quiet && <div className="sched-summary">{r.summary}</div>}
          {r.denied_tools.length > 0 && (
            <div className="sched-denied">被拒绝的工具：{r.denied_tools.join("、")}</div>
          )}
          {!!r.artifacts?.length && (
            <div className="sched-artifacts">产物：{r.artifacts.map((a) => a.name).join("、")}</div>
          )}
        </li>
      ))}
    </ul>
  );
}

// ---------------- 页面 ----------------

export function SchedulerPage({ initialJob,onOpenSession }: { initialJob?:string; onOpenSession?: (sessionId: string) => void }) {
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [loaded,setLoaded] = useState(false);
  const [jobs, setJobs] = useState<ScheduleJob[]>([]);
  const [session, setSession] = useState({ id: "", name: "⏰ 定时任务" });
  const [notifyTargets, setNotifyTargets] = useState<ScheduleNotifyTarget[]>([]);
  const [selected, selectId] = useState<string | null>(initialJob??null);   // job id / "new" / null
  const [filter, setFilter] = useState<Filter>("all");
  const [query, setQuery] = useState("");
  const [runs, setRuns] = useState<ScheduleRun[]>([]);
  const [notice, setNotice] = useState<Notice>(null);
  const [confirmDelete, setConfirmDelete] = useState("");

  const runsKey = useRef("");            // 当前右侧在看哪个任务的记录（"" = 全部）

  const loadRuns = useCallback((jobId: string) => {
    runsKey.current = jobId;
    void ipc.getScheduleRuns(jobId, 20);
  }, []);

  useEffect(() => {
    const off = ipc.onMessage((m) => {
      if (m.type === "schedule.state") {
        setEnabled(m.enabled);
        setLoaded(true);
        setJobs(m.jobs);
        setSession({ id: m.session_id, name: m.session_name || "⏰ 定时任务" });
        setNotifyTargets(m.notify_targets ?? []);
      } else if (m.type === "schedule.runs") {
        if ((m.job_id || "") === runsKey.current) setRuns(m.runs);
      } else if (m.type === "schedule.ack") {
        setNotice({ ok: m.ok, text: m.message });
        if (m.ok && m.command === "schedule.save") setSelected(null);
        if (m.ok && m.command === "schedule.delete") setSelected(null);
      } else if (m.type === "schedule.run_finished" || m.type === "schedule.run_interrupted") {
        if (runsKey.current === "" || runsKey.current === m.run.job_id) loadRuns(runsKey.current);
        if (m.run.state === "failed" || m.run.state === "timeout") {
          setNotice({ ok: false, text: `「${m.run.job_name}」${STATE_LABEL[m.run.state]}：${m.run.summary.slice(0, 80)}` });
        }
      } else if (m.type === "schedule.run_started") {
        if (runsKey.current === "" || runsKey.current === m.run.job_id) loadRuns(runsKey.current);
      } else if (m.type === "schedule.job_disabled") {
        setNotice({ ok: false, text: `「${m.job.name}」已自动停用：${m.job.disabled_reason}` });
      }
    });
    void ipc.getScheduleState();
    return off;
  }, [loadRuns]);

  // 选中变化时切换右侧的运行记录
  useEffect(() => {
    if (selected === "new") return;
    loadRuns(selected ?? "");
  }, [selected, loadRuns]);

  const readOnly = enabled !== true;
  const visible = useMemo(() => jobs.filter((j) => {
    if (filter === "active" && !j.enabled) return false;
    if (filter === "paused" && j.enabled) return false;
    const q = query.trim();
    return !q || j.name.includes(q) || j.prompt.includes(q);
  }), [jobs, filter, query]);
  const current = selected && selected !== "new" ? jobs.find((j) => j.id === selected) ?? null : null;
  const formInitial = useMemo(() => (current ? formFromJob(current) : emptyForm()),
    // 只在换任务时重置表单；同一任务的状态刷新不覆盖正在编辑的内容
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [current?.id, selected]);

  const save = (draft: ScheduleJobDraft) => {
    setNotice(null);
    void ipc.saveScheduleJob(draft);
  };

  const [now,setNow]=useState(()=>new Date());
  const [date,setDate]=useState<Date|null>(null);
  const [hot,hover]=useState("");
  const [fold,setFold]=useState(false);
  const [choice,setChoice]=useState<{job:ScheduleJob;source:string;target:string}|null>(null);
  const [rescheduled,setRescheduled]=useState<FormState|null>(null);
  const [move,setMove]=useState<{id:string;day:string;time:string}|null>(null);
  function setSelected(id:string|null){selectId(id);setRescheduled(null);setConfirmDelete("")}
  const startDrag=useRef(0);
  useEffect(()=>{
    const timer=setInterval(()=>setNow(old=>{const next=new Date();return Math.floor(+old/60000)===Math.floor(+next/60000)?old:next}),1000);
    return ()=>clearInterval(timer);
  },[]);
  const day=date??now;
  const points=useMemo(()=>visible.flatMap(job=>slots(job,day).map(m=>({m,job}))).sort((a,b)=>a.m-b.m),[visible,day]);
  const [pickedTime,pickTime]=useState<{id:string;day:string;m:number}|null>(null);
  const rows=visible.map(job=>{
    const times=points.filter(p=>p.job===job);
    const point=times.find(p=>pickedTime?.id===job.id&&pickedTime.day===stamp(day)&&pickedTime.m===p.m)??times.find(p=>p.m>=minutes(now)&&stamp(day)===stamp(now))??times[0];
    return {job,point,times,group:!job.enabled?3:job.trigger.kind==="event"?2:point?0:1};
  }).sort((a,b)=>a.group-b.group||(a.point?.m??0)-(b.point?.m??0));
  const conflict=choice&&choice.source.slice(0,10)!==choice.target.slice(0,10)&&choice.target&&slots(choice.job,new Date(choice.target)).includes(minutes(new Date(choice.target)));
  const editor=(
        <section className="sched-detail">
          {selected === "new" && (
            <>
              <h3>新建任务</h3>
              <JobForm initial={formInitial} readOnly={readOnly} notifyTargets={notifyTargets}
                       onSave={save} onCancel={() => setSelected(null)} />
            </>
          )}
          {current && (
            <>
              <div className="sched-detail-head">
                <h3>{current.name}</h3>
                <div className="sched-actions">
                  {current.running ? (
                    <button type="button" disabled={readOnly} onClick={() => void ipc.cancelScheduleRun(current.id)}>停止运行</button>
                  ) : (
                    <button type="button" disabled={readOnly} onClick={() => void ipc.runScheduleNow(current.id)}>立即运行</button>
                  )}
                  {confirmDelete === current.id ? (
                    <button type="button" className="sched-danger" disabled={readOnly}
                            onClick={() => { setConfirmDelete(""); void ipc.deleteScheduleJob(current.id); }}>
                      确认删除？
                    </button>
                  ) : (
                    <button type="button" disabled={readOnly} onClick={() => setConfirmDelete(current.id)}>删除</button>
                  )}
                </div>
              </div>
              {Object.keys(current.state?.moves??{}).length>0&&<div className="dial-warning">
                {Object.entries(current.state!.moves!).map(([a,b])=><div key={a}>单次改期 · {fmt(a)} → {fmt(b)}</div>)}
                修改周期规则后将清除这些改期。
              </div>}
              {current.disabled_reason && <div className="sched-denied">{current.disabled_reason}</div>}
              {rescheduled&&<p className="dial-warning">改期草稿 · {rescheduled.kind==="once"?rescheduled.at.replace("T"," "):"保存将修改整个重复计划的时间 "+rescheduled.time+"，请核对周期"}</p>}
              <JobForm initial={rescheduled??formInitial} readOnly={readOnly} notifyTargets={notifyTargets}
                       onSave={save} onCancel={() => setSelected(null)} />
              <RunsSection title="运行记录" runs={runs} showJob={false} />
            </>
          )}
          {selected === null && (
            <RunsSection title="最近运行" runs={runs} showJob />
          )}
          {selected && selected !== "new" && !current && (
            <div className="side-empty">这个任务已经不存在了。</div>
          )}
        </section>
  );
  return (
    <div className="sched-page">
      <header className="boundary-head">
        <div>
          <h2>定时任务</h2>
          <p>结果发到「{session.name}」· 仅可使用只读和记忆工具</p>
        </div>
        <div className="sched-head-actions">
          {session.id && onOpenSession && (
            <button type="button" onClick={() => onOpenSession(session.id)}>打开结果会话</button>
          )}
          <PageRefresh source="schedule" />
          <button type="button" disabled={readOnly} onClick={() => setSelected("new")}>＋ 新建</button>
        </div>
      </header>

      {enabled === false && (
        <div className="sched-banner" role="status">
          定时任务已关闭：移除环境变量 <code>YOAI_SCHEDULER=0</code> 后重启 YoAi。现在只能查看，不能修改。
        </div>
      )}
      {notice && (
        <Notice kind={notice.ok ? "ok" : "error"} onClose={() => setNotice(null)}>{notice.text}</Notice>
      )}

      {choice&&<div className="modal-overlay" onMouseDown={e=>{if(e.target===e.currentTarget)setChoice(null)}}>
        <section role="dialog" aria-modal="true" aria-label="调整执行时间" className="modal-card dial-choice" onKeyDown={e=>{if(e.key==="Escape")setChoice(null)}}>
          <small>{choice.job.schedule_text}</small>
          <h3>{choice.job.name}</h3>
          <label>从 {choice.source.replace("T"," ")} 调整到
            <input type="datetime-local" value={choice.target} onChange={e=>setChoice({...choice,target:e.target.value})}/>
          </label>
          <button autoFocus disabled={readOnly||!!conflict||!choice.target||choice.target===choice.source||+new Date(choice.source)<=Date.now()||+new Date(choice.target)<=Date.now()} onClick={()=>{
            void ipc.moveScheduleOnce(choice.job.id,localInputToIso(choice.source),localInputToIso(choice.target));
            setChoice(null);
          }}>仅这一次<small>保留原周期及其他日期的安排</small></button>
          {conflict&&<small>这个时间已有该任务，请换一个时刻。</small>}
          {(!choice.target||+new Date(choice.source)<=Date.now()||+new Date(choice.target)<=Date.now())&&<small>单次改期仅适用于未来的计划和时间。</small>}
          <button disabled={readOnly||!choice.target} onClick={()=>{
            const draft=formFromJob(choice.job);
            draft.time=choice.target.slice(11,16);
            if(draft.kind==="weekly"){
              const weekday=(s:string)=>(new Date(s).getDay()+6)%7;
              const orig=Object.entries(choice.job.state?.moves??{}).find(([,v])=>+new Date(v)===+new Date(choice.source))?.[0]??choice.source;
              draft.weekdays=Array.from(new Set(draft.weekdays.map(w=>w===weekday(orig)?weekday(choice.target):w)));
            }
            setChoice(null);setSelected(choice.job.id);setRescheduled(draft);
          }}>整个周期<small>打开周期草稿，核对后保存。更换周期规则会清除单次改期。</small></button>
          <button onClick={()=>setChoice(null)}>取消</button>
        </section>
      </div>}
      {selected==="new"&&editor}
      <Calendar day={day} today={now} jobs={visible} pick={d=>setDate(stamp(d)===stamp(now)?null:d)}/>
      {!fold&&<Sky points={points} live={minutes(now)} hot={hot} hover={hover} open={id=>{
        setSelected(id);
        document.getElementById("scheduled-"+id)?.scrollIntoView({block:"nearest",behavior:"smooth"});
      }}/>}
      <div className="dial-legend">
        <span>{stamp(day)} · {points.length} 次计划 · 本地时间 · cron 仅显示下一次</span>
        <button onClick={()=>setFold(!fold)}>{fold?"展开时间盘":"收起时间盘"}</button>
      </div>
      <div className="sched-layout">
        <section className="sched-list">
          <div className="sched-filters" role="tablist">
            {(["all", "active", "paused"] as Filter[]).map((k) => (
              <button key={k} type="button" role="tab" aria-selected={filter === k}
                      className={filter === k ? "on" : ""} onClick={() => setFilter(k)}>
                {{ all: "全部", active: "开启", paused: "暂停" }[k]}
              </button>
            ))}
            <input aria-label="搜索任务" placeholder="搜索" value={query} onChange={(e) => setQuery(e.target.value)} />
          </div>
          {visible.length === 0 && (
            <EmptyState loading={!loaded} retry={!loaded?()=>void ipc.getScheduleState():undefined} kind={jobs.length?"search":"dial"}
              text={!loaded?"正在读取日程…":jobs.length?"没有符合条件的任务。":"还没有定时任务。"}
              hint={loaded&&!jobs.length?"也可以直接在对话里说「每天 9 点提醒我看目标」。":undefined}/>
          )}
          {rows.map(({job:j,point,times,group},index) => {
            const movable=point&&!j.trigger.tz&&["daily","weekly","once"].includes(j.trigger.kind)&&!readOnly;
            return <article id={"scheduled-"+j.id} key={j.id}>
            {group!==rows[index-1]?.group&&<h4>{["当日计划","其他日期","事件触发","已暂停"][group]}</h4>}
            {point&&stamp(day)===stamp(now)&&point.m>=minutes(now)&&(rows[index-1]?.point?.m??-1)<minutes(now)&&<div className="dial-now">现在 · {clock(minutes(now))}</div>}
            <div onMouseEnter={()=>hover(j.id)} onMouseLeave={()=>hover("")} className={hot===j.id?"dial-highlight":""}>
            <div key={j.id} className={`sched-item ${selected === j.id ? "sel" : ""} ${j.enabled ? "" : "off"}`}>
              {point&&<button className="dial-handle" disabled={!movable} title={movable?"上下拖动调整时间，Shift 精确到分钟，拖至日历改日期":"按触发规则执行"}
                onPointerDown={e=>{if(e.button!==0)return;startDrag.current=e.clientY;e.currentTarget.setPointerCapture(e.pointerId)}}
                onPointerMove={e=>{
                  if(!e.currentTarget.hasPointerCapture(e.pointerId))return;
                  if(Math.abs(e.clientY-startDrag.current)<3&&!move)return;
                  const dest=document.elementFromPoint(e.clientX,e.clientY)?.closest<HTMLElement>("[data-day]")?.dataset.day;

                  const step=e.shiftKey?1:5;
                  const m=dest?point.m:Math.min(1439,Math.max(0,Math.round((point.m+(e.clientY-startDrag.current)*step)/step)*step));
                  setMove({id:j.id,day:dest??stamp(day),time:clock(m)});
                }}
                onPointerCancel={()=>setMove(null)}
                onPointerUp={()=>{
                  if(move?.id!==j.id)return;
                  const source=stamp(day)+"T"+clock(point.m);
                  const target=move.day+"T"+move.time;
                  setMove(null);
                  if(source===target)return;
                  if(j.trigger.kind!=="once"){setChoice({job:j,source,target});return;}
                  setSelected(j.id);
                  setRescheduled({...formFromJob(j),at:target});
                }}>{move?.id===j.id?move.time:clock(point.m)}</button>}
              <button type="button" className="sched-item-main" aria-expanded={selected===j.id} onClick={() => setSelected(selected===j.id?null:j.id)}>
                <span className="sched-item-name">{j.name}</span>
                <span className="sched-dim">{j.schedule_text}</span>
                <span className="sched-dim">
                  {j.running ? "运行中…" : j.waiting ? "等待空闲" : j.enabled ? `下次 ${fmt(j.next_fire_at)}` : (j.disabled_reason || "已暂停")}
                  {j.watch_mode && " · 🌐守望"}
                  {(j.probe?.urls?.length ?? 0) > 0 && (j.state?.probe_last?.summary ? ` · ${j.state.probe_last.summary}` : " · 零Token探针")}
                  {!!j.notify_targets?.length && ` · 推送 ${j.notify_targets.length} 个通道`}
                </span>
              </button>
              <div className="sched-item-side">
                {j.last_state && <span className={`sched-state st-${j.last_state}`}>{STATE_LABEL[j.last_state]}</span>}
                <label className="sched-switch" title={j.enabled ? "暂停" : "开启"}>
                  <input type="checkbox" aria-label={`开关 ${j.name}`} checked={j.enabled} disabled={readOnly}
                         onChange={(e) => void ipc.toggleScheduleJob(j.id, e.target.checked)} />
                </label>
              </div>
            </div>
            </div>
            {times.length>1&&j.trigger.kind!=="interval"&&<div className="dial-times">选择执行时刻
              {times.map(p=><button key={p.m} aria-pressed={point===p} onClick={()=>pickTime({id:j.id,day:stamp(day),m:p.m})}>{clock(p.m)}</button>)}
            </div>}
            {selected===j.id&&editor}
            </article>;
          })}
        </section>
        {(!selected||(selected!=="new"&&!current))&&editor}


      </div>
    </div>
  );
}
