import { useEffect, useMemo, useRef, useState } from "react";
import { ipc } from "../lib/ipc";
import { Markdown } from "./Markdown";
import { Blueprint, Workshop, Stages } from "./Workshop";
import type {
  BusinessNotifyOn, BusinessStateMsg, BusinessStep, BusinessTask,
  BusinessTaskDraft, BusinessTaskSummary, BusinessTemplate, BusinessTrigger,
  BusinessTriggerEvent, BusinessTriggerKind, ProjectInfo, RuntimeMsg,
  ScheduleNotifyTarget,
} from "../types/ipc";
import { isoToLocalInput, localInputToIso } from "./SchedulerPage";
import { TemplateEditor, TemplateManager } from "./BusinessTemplates";
import "./business.css";

type Notice = { ok: boolean; text: string } | null;
type Filter = "all" | "active" | "waiting_approval" | "completed" | "failed";
type EditorTarget = { mode: "new" } | { mode: "edit"; task: BusinessTask } | null;

const TASK_STATUS_LABEL: Record<string, string> = {
  draft: "草稿", queued: "排队中", running: "执行中", waiting_approval: "待确认",
  completed: "已完成", failed: "失败", cancelled: "已取消",
};
const STEP_STATUS_LABEL: Record<string, string> = {
  pending: "待执行", running: "执行中", waiting_approval: "待确认",
  completed: "已完成", failed: "失败", skipped: "已跳过",
};
const ACTION_LABEL: Record<string, string> = {
  artifact: "工具产物", step_output: "步骤结果", create: "新建", patch: "修改",
};
const COLUMNS: Array<{ key: string; label: string; statuses: string[] }> = [
  { key: "approval", label: "待确认", statuses: ["waiting_approval"] },
  { key: "backlog", label: "待启动 / 排队", statuses: ["draft", "queued"] },
  { key: "running", label: "执行中", statuses: ["running"] },
  { key: "done", label: "已完成", statuses: ["completed"] },
  { key: "failed", label: "失败 / 取消", statuses: ["failed", "cancelled"] },
];
const TRIGGER_KIND_LABEL: Record<BusinessTriggerKind, string> = {
  manual: "手动 / 智能体调用", schedule: "定时触发", event: "事件触发",
};
const BUSINESS_EVENT_LABEL: Record<BusinessTriggerEvent, string> = {
  app_started: "应用启动时", goal_created: "新建目标时", goal_status_changed: "目标状态变化时",
  goal_stale: "目标停滞时", business_task_completed: "业务任务完成时",
  business_task_failed: "业务任务失败时", business_task_waiting_approval: "业务任务待确认时",
  im_message: "收到 IM 消息时",
};
const SCHEDULE_KIND_LABEL: Record<string, string> = {
  once: "一次", interval: "固定间隔", daily: "每天", weekly: "每周", cron: "cron 表达式",
};
const WEEKDAYS = ["一", "二", "三", "四", "五", "六", "日"];
const TRIGGER_RESULT_LABEL: Record<string, string> = {
  queued: "已排队", skipped: "已跳过", error: "出错", completed: "已完成", failed: "失败",
};
const RUN_TRIGGER_LABEL: Record<string, string> = {
  manual: "手动启动", agent: "智能体调用", schedule: "定时触发",
  approval: "人工确认后继续", retry: "手动重试", auto_retry: "自动重试",
  test: "测试触发", im: "IM 指令", event: "事件触发",
};
type TriggerPreview = { ok: boolean; message: string; next_fire_at?: string } | null;

function runTriggerLabel(run: { trigger?: string; trigger_label?: string }): string {
  if (run.trigger_label) return run.trigger_label;
  const base = String(run.trigger || "manual").split(":", 1)[0] || "manual";
  return (RUN_TRIGGER_LABEL as Record<string, string>)[base] || base || "手动启动";
}

function triggerSummary(trigger?: BusinessTrigger, triggerText?: string): string {
  if (triggerText) return triggerText;
  if (!trigger || trigger.kind === "manual") return "手动 / 智能体调用";
  if (trigger.kind === "schedule") return `定时 · ${trigger.schedule_text || trigger.schedule?.kind || "已配置"}`;
  if (trigger.kind === "event") {
    return `事件 · ${trigger.event_text || BUSINESS_EVENT_LABEL[trigger.event as BusinessTriggerEvent] || trigger.event || "已配置"}`;
  }
  return String(trigger.kind);
}

const NOTIFY_ON_OPTIONS: Array<{ value: BusinessNotifyOn; label: string }> = [
  { value: "completed", label: "完成时" },
  { value: "waiting_approval", label: "待确认时" },
  { value: "failed", label: "失败时" },
];

function fmtTime(iso?: string): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  const pad = (n: number) => String(n).padStart(2, "0");
  const now = new Date();
  const sameYear = d.getFullYear() === now.getFullYear();
  const date = `${sameYear ? "" : d.getFullYear() + "-"}${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  return `${date} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function fmtSize(size?: number): string {
  if (size === undefined || size === null || Number.isNaN(size)) return "";
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / 1024 / 1024).toFixed(1)} MB`;
}

function templateLabel(task: Pick<BusinessTaskSummary, "template_name" | "template_id">): string {
  return task.template_name || task.template_id || "自定义";
}

function matchesFilter(task: BusinessTaskSummary, filter: Filter): boolean {
  if (filter === "all") return true;
  if (filter === "active") return task.status === "queued" || task.status === "running";
  if (filter === "waiting_approval") return task.status === "waiting_approval";
  if (filter === "completed") return task.status === "completed";
  return task.status === "failed" || task.status === "cancelled";
}

function StatusPill({ status, step = false }: { status: string; step?: boolean }) {
  const label = (step ? STEP_STATUS_LABEL : TASK_STATUS_LABEL)[status] ?? status;
  return <span className={`biz-st biz-st-${status}`}>{label}</span>;
}

function ProgressBar({ done, total }: { done: number; total: number }) {
  const pct = total > 0 ? Math.max(0, Math.min(100, Math.round(done / total * 100))) : 0;
  return (
    <div className="biz-progress" role="progressbar" aria-valuemin={0} aria-valuemax={total}
         aria-valuenow={done} aria-label={`已完成 ${done}/${total} 步`}>
      <i style={{ width: `${pct}%` }} />
    </div>
  );
}

// ---------------- 新建 / 编辑弹窗 ----------------

function TaskEditor({ initial, templates, notifyTargets, projects, saving, triggerPreview, onSave, onCancel, onPreviewTrigger }: {
  initial: EditorTarget;
  templates: BusinessTemplate[];
  notifyTargets: ScheduleNotifyTarget[];
  projects: ProjectInfo[];
  saving: boolean;
  triggerPreview: TriggerPreview;
  onSave: (draft: BusinessTaskDraft) => void;
  onCancel: () => void;
  onPreviewTrigger: (trigger: BusinessTrigger) => void;
}) {
  const editing = initial?.mode === "edit" ? initial.task : null;
  const [templateId, setTemplateId] = useState(editing?.template_id || templates[0]?.id || "meeting_followup");
  const [title, setTitle] = useState(editing?.title ?? "");
  const [description, setDescription] = useState(editing?.description ?? "");
  const [inputs, setInputs] = useState<Record<string, string>>(() => {
    const out: Record<string, string> = {};
    for (const [key, value] of Object.entries(editing?.inputs ?? {})) {
      out[key] = typeof value === "string" ? value : JSON.stringify(value);
    }
    return out;
  });
  const [projectId, setProjectId] = useState(editing?.project_id ?? "");
  const [targets, setTargets] = useState<string[]>(editing?.notify_targets ?? []);
  const [notifyOn, setNotifyOn] = useState<BusinessNotifyOn[]>(
    editing?.notify_on ?? ["completed", "waiting_approval", "failed"]);
  const [notifyFiles, setNotifyFiles] = useState(editing?.notify_files ?? true);
  const [retryMax, setRetryMax] = useState(String(editing?.retry_max ?? 0));
  const [retryBackoff, setRetryBackoff] = useState(String(editing?.retry_backoff_s ?? 60));
  const initTrigger = editing?.trigger;
  const initSched = initTrigger?.kind === "schedule" ? initTrigger.schedule : undefined;
  const initEventParams = (initTrigger?.kind === "event" ? initTrigger.params : {}) ?? {};
  const [triggerKind, setTriggerKind] = useState<BusinessTriggerKind>(initTrigger?.kind ?? "manual");
  const [triggerEnabled, setTriggerEnabled] = useState(initTrigger?.enabled ?? true);
  const [schedKind, setSchedKind] = useState<string>(initSched?.kind ?? "weekly");
  const [onceAt, setOnceAt] = useState(isoToLocalInput(initSched?.at));
  const [everyMinutes, setEveryMinutes] = useState(String(Math.round((initSched?.every_s ?? 1800) / 60)));
  const [fireTime, setFireTime] = useState(initSched?.time || "09:00");
  const [weekdays, setWeekdays] = useState<number[]>(initSched?.weekdays ?? [4]);
  const [cronExpr, setCronExpr] = useState(initSched?.expr ?? "");
  const [triggerTz, setTriggerTz] = useState(initSched?.tz ?? "");
  const [misfire, setMisfire] = useState<"run_once" | "skip">(initTrigger?.misfire ?? "run_once");
  const [eventName, setEventName] = useState<BusinessTriggerEvent>(
    (initTrigger?.event as BusinessTriggerEvent | undefined) ?? "business_task_completed");
  const [evPlatform, setEvPlatform] = useState(String(initEventParams.platform ?? ""));
  const [evChatType, setEvChatType] = useState(String(initEventParams.chat_type ?? ""));
  const [evChatId, setEvChatId] = useState(String(initEventParams.chat_id ?? ""));
  const [evContains, setEvContains] = useState(String(initEventParams.contains ?? ""));
  const [evDays, setEvDays] = useState(String(initEventParams.days ?? "3"));
  const [error, setError] = useState("");
  const dialogRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    dialogRef.current?.querySelector<HTMLElement>("input:not([type='checkbox']):not([type='radio']),textarea,select")?.focus();
  }, []);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onCancel(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onCancel]);

  useEffect(() => {
    if (templates.length > 0 && !templates.some((t) => t.id === templateId)) {
      setTemplateId(templates[0]!.id);
    }
  }, [templates, templateId]);

  const template = templates.find((t) => t.id === templateId) ?? templates[0];
  const allTargets: ScheduleNotifyTarget[] = [
    ...notifyTargets,
    ...targets.filter((id) => !notifyTargets.some((t) => t.id === id))
      .map((id) => ({ id, label: `${id}（当前未配置）`, platform: "", ready: false })),
  ];

  function pickTemplate(id: string) {
    if (editing) return;
    setTemplateId(id);
    setInputs({});
    setError("");
  }

  function toggleTarget(id: string) {
    setTargets((prev) => prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]);
  }

  function toggleNotifyOn(mode: BusinessNotifyOn) {
    setNotifyOn((prev) => prev.includes(mode) ? prev.filter((x) => x !== mode) : [...prev, mode]);
  }

  function buildTrigger(): BusinessTrigger | null {
    let trigger: BusinessTrigger;
    if (triggerKind === "schedule") {
      let schedule: NonNullable<BusinessTrigger["schedule"]>;
      if (schedKind === "once") {
        const at = localInputToIso(onceAt);
        if (!at) { setError("请选择一次性定时触发的时间"); return null; }
        schedule = { kind: "once", at };
      } else if (schedKind === "interval") {
        const minutes = Number(everyMinutes);
        if (!Number.isFinite(minutes) || minutes < 5) { setError("固定间隔至少 5 分钟"); return null; }
        schedule = { kind: "interval", every_s: Math.round(minutes * 60) };
      } else if (schedKind === "daily") {
        if (!fireTime) { setError("请选择每天触发时刻"); return null; }
        schedule = { kind: "daily", time: fireTime };
      } else if (schedKind === "weekly") {
        if (weekdays.length === 0) { setError("每周触发至少选择一天"); return null; }
        if (!fireTime) { setError("请选择每周触发时刻"); return null; }
        schedule = { kind: "weekly", weekdays: [...weekdays].sort((a, b) => a - b), time: fireTime };
      } else {
        if (!cronExpr.trim()) { setError("请填写 cron 表达式"); return null; }
        schedule = { kind: "cron", expr: cronExpr.trim() };
      }
      if (triggerTz.trim()) schedule.tz = triggerTz.trim();
      trigger = { kind: "schedule", enabled: triggerEnabled, misfire, schedule };
    } else if (triggerKind === "event") {
      const params: Record<string, string | number | boolean> = {};
      if (eventName === "im_message") {
        if (evPlatform.trim()) params.platform = evPlatform.trim();
        if (evChatType) params.chat_type = evChatType;
        if (evChatId.trim()) params.chat_id = evChatId.trim();
        if (evContains.trim()) params.contains = evContains.trim();
      } else if (eventName === "goal_stale") {
        const days = Number(evDays);
        if (!Number.isFinite(days) || days < 1) { setError("目标停滞天数至少为 1"); return null; }
        params.days = days;
      }
      trigger = { kind: "event", enabled: triggerEnabled, event: eventName, params };
    } else {
      trigger = { kind: "manual" };
    }
    return trigger;
  }

  function submit() {
    if (!template) return setError("没有可用的业务模板");
    const clean: Record<string, string> = {};
    for (const field of template.inputs) {
      const value = (inputs[field.key] ?? "").trim();
      if (field.required && !value) {
        setError(`请填写「${field.label}」`);
        return;
      }
      if (value) clean[field.key] = value;
    }
    const trigger = buildTrigger();
    if (!trigger) return;
    const retryMaxN = Number(retryMax);
    if (!Number.isInteger(retryMaxN) || retryMaxN < 0 || retryMaxN > 5) return setError("自动重试次数需为 0–5 的整数");
    const retryBackoffN = Number(retryBackoff);
    if (!Number.isFinite(retryBackoffN) || retryBackoffN < 5 || retryBackoffN > 3600) return setError("重试退避基数需为 5–3600 秒");
    const draft: BusinessTaskDraft = {
      ...(editing ? { id: editing.id } : {}),
      template_id: templateId,
      title: title.trim(),
      description: description.trim(),
      project_id: projectId,
      inputs: clean,
      notify_targets: [...targets],
      notify_on: [...notifyOn],
      notify_files: notifyFiles,
      trigger,
      retry_max: retryMaxN,
      retry_backoff_s: Math.round(retryBackoffN),
    };
    onSave(draft);
  }

  return (
    <div className="modal-overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) onCancel(); }}>
      <div ref={dialogRef} className="modal-card biz-modal" role="dialog" aria-modal="true"
           aria-label={editing ? "编辑业务任务" : "新建业务任务"}>
        <div className="biz-modal-head">
          <div>
            <div className="modal-title">{editing ? "编辑业务任务" : "新建业务任务"}</div>
            <p>把目标、材料、验收和人工确认节点一次说清，执行时按步骤推进。</p>
          </div>
          <button type="button" className="biz-icon-btn" aria-label="关闭" disabled={saving} onClick={onCancel}>×</button>
        </div>

        <div className="biz-modal-body">
          {!editing && (
            <section className="biz-pick-template" aria-label="选择业务模板">
              {templates.map((t) => (
                <button key={t.id} type="button" className={`biz-template-card ${t.id === templateId ? "on" : ""}`}
                        aria-pressed={t.id === templateId} onClick={() => pickTemplate(t.id)}>
                  <span className="biz-template-name">{t.name}</span>
                  <span className="biz-template-summary">{t.summary}</span>
                  <Stages nodes={t.steps}/><span className="biz-template-meta">{t.steps_count} 步{t.approval_steps ? ` · ${t.approval_steps} 个人工确认` : ""}</span>
                </button>
              ))}
            </section>
          )}

          {template && (
            <div className="biz-form">
              <label>任务标题
                <input value={title} maxLength={120} onChange={(e) => setTitle(e.target.value)}
                       placeholder={templateId === "meeting_followup" ? "留空则使用会议主题，如：12 月产品周会跟进" : "留空则使用任务目标摘要"} />
              </label>
              {template.inputs.map((field) => (
                <label key={field.key} className={field.required ? "required" : ""}>
                  <span className="biz-field-label">{field.label}{field.required && <em>必填</em>}</span>
                  {field.type === "textarea" ? (
                    <textarea rows={field.key === "transcript" ? 8 : 3} value={inputs[field.key] ?? ""}
                              placeholder={field.placeholder}
                              onChange={(e) => setInputs((prev) => ({ ...prev, [field.key]: e.target.value }))} />
                  ) : (
                    <input type={field.type} value={inputs[field.key] ?? ""} placeholder={field.placeholder}
                           onChange={(e) => setInputs((prev) => ({ ...prev, [field.key]: e.target.value }))} />
                  )}
                </label>
              ))}
              <label>任务说明（可选）
                <textarea rows={2} value={description} onChange={(e) => setDescription(e.target.value)}
                          placeholder="留空会由模板自动生成；也可以补充背景或约束" />
              </label>
              {projects.length > 0 && (
                <label>归属项目
                  <select value={projectId} onChange={(e) => setProjectId(e.target.value)}>
                    <option value="">不归属项目（全局）</option>
                    {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                  </select>
                </label>
              )}

              <section className="biz-trigger" aria-label="触发方式">
                <div className="biz-notify-head">
                  <b>触发方式</b>
                  <small>定时触发按本机时区计算；事件触发只在匹配到事件时自动排队执行。</small>
                </div>
                <div className="biz-trigger-row">
                  <label>何时启动
                    <select aria-label="业务触发方式" value={triggerKind}
                            onChange={(e) => setTriggerKind(e.target.value as BusinessTriggerKind)}>
                      {(Object.keys(TRIGGER_KIND_LABEL) as BusinessTriggerKind[]).map((k) => (
                        <option key={k} value={k}>{TRIGGER_KIND_LABEL[k]}</option>
                      ))}
                    </select>
                  </label>
                  {triggerKind !== "manual" && (
                    <label className="biz-check biz-trigger-enabled">
                      <input type="checkbox" checked={triggerEnabled}
                             onChange={(e) => setTriggerEnabled(e.target.checked)} />
                      <span>启用自动触发</span>
                    </label>
                  )}
                </div>
                {triggerKind === "schedule" && (
                  <div className="biz-trigger-grid">
                    <label>频率
                      <select aria-label="定时频率" value={schedKind} onChange={(e) => setSchedKind(e.target.value)}>
                        {Object.entries(SCHEDULE_KIND_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                      </select>
                    </label>
                    {schedKind === "once" && (
                      <label>执行时间
                        <input aria-label="一次性执行时间" type="datetime-local" value={onceAt}
                               onChange={(e) => setOnceAt(e.target.value)} />
                      </label>
                    )}
                    {schedKind === "interval" && (
                      <label>每隔（分钟，至少 5）
                        <input aria-label="间隔分钟" type="number" min={5} value={everyMinutes}
                               onChange={(e) => setEveryMinutes(e.target.value)} />
                      </label>
                    )}
                    {(schedKind === "daily" || schedKind === "weekly") && (
                      <label>时刻
                        <input aria-label="触发时刻" type="time" value={fireTime}
                               onChange={(e) => setFireTime(e.target.value)} />
                      </label>
                    )}
                    {schedKind === "cron" && (
                      <label>cron 表达式
                        <input aria-label="cron 表达式" value={cronExpr} placeholder="0 9 * * 5"
                               onChange={(e) => setCronExpr(e.target.value)} />
                      </label>
                    )}
                    <label>时区（可选）
                      <input aria-label="触发时区" value={triggerTz} placeholder="Asia/Shanghai"
                             onChange={(e) => setTriggerTz(e.target.value)} />
                    </label>
                    <label>错过窗口
                      <select aria-label="错过执行窗口策略" value={misfire}
                              onChange={(e) => setMisfire(e.target.value as "run_once" | "skip")}>
                        <option value="run_once">补跑一次</option>
                        <option value="skip">超过 5 分钟就跳过</option>
                      </select>
                    </label>
                  </div>
                )}
                {triggerKind === "schedule" && schedKind === "weekly" && (
                  <div className="biz-week" role="group" aria-label="每周触发日">
                    {WEEKDAYS.map((label, index) => (
                      <button key={label} type="button" aria-pressed={weekdays.includes(index)}
                              className={weekdays.includes(index) ? "on" : ""}
                              onClick={() => setWeekdays((prev) =>
                                prev.includes(index) ? prev.filter((x) => x !== index) : [...prev, index])}>
                        {label}
                      </button>
                    ))}
                  </div>
                )}
                {triggerKind === "event" && (
                  <div className="biz-trigger-grid">
                    <label>触发事件
                      <select aria-label="业务触发事件" value={eventName}
                              onChange={(e) => setEventName(e.target.value as BusinessTriggerEvent)}>
                        {(Object.keys(BUSINESS_EVENT_LABEL) as BusinessTriggerEvent[]).map((k) => (
                          <option key={k} value={k}>{BUSINESS_EVENT_LABEL[k]}</option>
                        ))}
                      </select>
                    </label>
                    {eventName === "im_message" && (
                      <>
                        <label>平台（可选）
                          <input aria-label="IM 平台" value={evPlatform} placeholder="telegram / wecom / dingtalk / feishu"
                                 onChange={(e) => setEvPlatform(e.target.value)} />
                        </label>
                        <label>会话类型（可选）
                          <select aria-label="IM 会话类型" value={evChatType}
                                  onChange={(e) => setEvChatType(e.target.value)}>
                            <option value="">不限</option>
                            <option value="private">单聊</option>
                            <option value="group">群聊</option>
                          </select>
                        </label>
                        <label>会话 ID（可选）
                          <input aria-label="IM 会话 ID" value={evChatId} placeholder="留空表示任意会话"
                                 onChange={(e) => setEvChatId(e.target.value)} />
                        </label>
                        <label>包含关键词（可选）
                          <input aria-label="IM 关键词" value={evContains} placeholder="如：会议纪要"
                                 onChange={(e) => setEvContains(e.target.value)} />
                        </label>
                      </>
                    )}
                    {eventName === "goal_stale" && (
                      <label>停滞天数
                        <input aria-label="目标停滞天数" type="number" min={1} value={evDays}
                               onChange={(e) => setEvDays(e.target.value)} />
                      </label>
                    )}
                  </div>
                )}
                {triggerKind !== "manual" && (
                  <div className="biz-trigger-preview-row">
                    <button type="button" onClick={() => {
                      setError("");
                      const built = buildTrigger();
                      if (built) onPreviewTrigger(built);
                    }}>预览下次触发</button>
                    {triggerPreview && (
                      <span role="status" className={`biz-trigger-preview ${triggerPreview.ok ? "ok" : "bad"}`}>
                        {triggerPreview.ok
                          ? (triggerPreview.next_fire_at
                            ? `下次触发：${fmtTime(triggerPreview.next_fire_at)}（${triggerPreview.message}）`
                            : `触发规则有效：${triggerPreview.message}`)
                          : triggerPreview.message}
                      </span>
                    )}
                  </div>
                )}
              </section>

              <section className="biz-retry" aria-label="失败自动重试">
                <div className="biz-notify-head">
                  <b>失败自动重试</b>
                  <small>智能体超时、空输出等可恢复失败会按退避时间自动从断点重试；人工驳回不会自动重试。</small>
                </div>
                <div className="biz-trigger-grid">
                  <label>最多自动重试次数
                    <select aria-label="自动重试次数" value={retryMax} onChange={(e) => setRetryMax(e.target.value)}>
                      {[0, 1, 2, 3, 4, 5].map((n) => <option key={n} value={String(n)}>{n === 0 ? "不自动重试" : `最多 ${n} 次`}</option>)}
                    </select>
                  </label>
                  <label>退避基数（秒）
                    <input aria-label="重试退避秒" type="number" min={5} max={3600} value={retryBackoff}
                           disabled={retryMax === "0"}
                           onChange={(e) => setRetryBackoff(e.target.value)} />
                  </label>
                </div>
                {retryMax !== "0" && (
                  <small className="biz-hint">第 1 次等待 {retryBackoff || "60"} 秒，之后每次翻倍（单次最多 1 小时）。</small>
                )}
              </section>

              <section className="biz-notify" aria-label="结果推送到 IM">
                <div className="biz-notify-head">
                  <b>结果推送到 IM</b>
                  <small>不选目标也可以先在任务中心查看产物，完成后再手动推送。</small>
                </div>
                {allTargets.length === 0 ? (
                  <p className="biz-hint">还没有配置可用的消息通道；可到「设置 → 消息通道」配置 Telegram 或群机器人。</p>
                ) : (
                  <div className="biz-targets">
                    {allTargets.map((target) => (
                      <label key={target.id} className={`biz-check ${!target.ready ? "dim" : ""}`}>
                        <input type="checkbox" checked={targets.includes(target.id)}
                               onChange={() => toggleTarget(target.id)} />
                        <span>{target.label}{!target.ready && <small>（未启用）</small>}</span>
                      </label>
                    ))}
                  </div>
                )}
                <div className="biz-notify-when">
                  <span>推送时机</span>
                  {NOTIFY_ON_OPTIONS.map((item) => (
                    <label key={item.value} className="biz-check">
                      <input type="checkbox" checked={notifyOn.includes(item.value)}
                             onChange={() => toggleNotifyOn(item.value)} />
                      <span>{item.label}</span>
                    </label>
                  ))}
                  <label className="biz-check">
                    <input type="checkbox" checked={notifyFiles} onChange={(e) => setNotifyFiles(e.target.checked)} />
                    <span>附带产物文件</span>
                  </label>
                </div>
              </section>
            </div>
          )}
          {error && <div className="biz-form-error" role="alert">{error}</div>}
        </div>

        <div className="biz-modal-actions">
          <button type="button" disabled={saving} onClick={onCancel}>取消</button>
          <button type="button" className="biz-primary" disabled={saving} onClick={submit}>{saving ? "保存中…" : editing ? "保存修改" : "创建任务"}</button>
        </div>
      </div>
    </div>
  );
}

// ---------------- 详情面板 ----------------

function StepCard({ step, index, stepTitles, open, onToggle }: {
  step: BusinessStep; index: number; stepTitles: Record<string, string>;
  open: boolean; onToggle: (open: boolean) => void;
}) {
  return (
    <li className={`biz-step biz-step-${step.status}`}>
      <div className="biz-step-head">
        <span className="biz-step-num">{String(index + 1).padStart(2, "0")}</span>
        <strong>{step.title}</strong>
        <StatusPill status={step.status} step />
        {step.requires_approval && <span className="biz-badge">人工确认</span>}
        {step.attempt > 1 && <span className="biz-step-meta">第 {step.attempt} 次尝试</span>}
      </div>
      {step.depends_on.length > 0 && (
        <div className="biz-step-meta">依赖：{step.depends_on.map((id) => stepTitles[id] || id).join("、")}</div>
      )}
      {step.error && <div className="biz-step-error" role="alert">{step.error}{step.reason_code && <code>{step.reason_code}</code>}</div>}
      {step.output && (
        <details className="biz-disclosure" open={open}
                 onToggle={(e) => onToggle((e.currentTarget as HTMLDetailsElement).open)}>
          <summary>查看步骤输出</summary>
          <div className="biz-md"><Markdown text={step.output} local /></div>
        </details>
      )}
      {step.logs.length > 0 && (
        <details className="biz-disclosure">
          <summary>工具与日志（{step.logs.length}）</summary>
          <ul className="biz-logs">
            {step.logs.map((log, i) => (
              <li key={`${log.at}-${i}`} className={`biz-log biz-log-${log.kind}`}>
                <span className="biz-log-time">{fmtTime(log.at).slice(-5)}</span>
                <span className="biz-log-kind">{log.kind === "artifact" ? "产物" : log.kind === "tool" ? "工具" : log.kind === "error" ? "错误" : log.kind === "denied" ? "拒绝" : "记录"}</span>
                <span>{log.text}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </li>
  );
}

function TaskDetail({ task, notifyTargets, onOpenSession, sessionId, actionBusy, onBack, onEdit, onDelete, onRun, onRetry, onCancel, onApprove, onPush, onOpenArtifact, onToggleTrigger, onTestTrigger }: {
  task: BusinessTask;
  notifyTargets: ScheduleNotifyTarget[];
  sessionId: string;
  onOpenSession?: (sid: string) => void;
  actionBusy: boolean;
  onBack?: () => void;
  onEdit: () => void;
  onDelete: () => void;
  onRun: (resume: boolean) => void;
  onRetry: () => void;
  onCancel: () => void;
  onApprove: (approved: boolean, note: string) => void;
  onPush: () => void;
  onOpenArtifact: (path: string) => void;
  onToggleTrigger: (enabled: boolean) => void;
  onTestTrigger: () => void;
}) {
  const [note, setNote] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const routeRef = useRef<HTMLOListElement>(null);
  const [openSteps, setOpenSteps] = useState<Record<string, boolean>>({});
  useEffect(() => {
    setNote("");
    setConfirmDelete(false);
  }, [task.id, task.status, task.pending_approval?.step_id]);

  const pending = task.pending_approval;
  const running = task.status === "running" || task.status === "queued";
  const canEdit = ["draft", "failed", "cancelled"].includes(task.status);
  const canDelete = !running;
  const targetLabels = task.notify_targets.map((id) =>
    notifyTargets.find((t) => t.id === id)?.label ?? id);
  const notifySummary = targetLabels.length > 0 ? targetLabels.join("、") : "未配置";
  const hasContent = task.artifacts.length > 0 || task.steps.some((s) => s.output);
  const trigger = task.trigger;
  const triggerKind = trigger?.kind ?? "manual";
  const triggerEnabled = trigger?.enabled !== false;
  const triggerLabel = triggerSummary(trigger, task.trigger_text);
  const lastResult = trigger?.last_result ? (TRIGGER_RESULT_LABEL[trigger.last_result] ?? trigger.last_result) : "";
  const triggerNote = trigger?.last_skip_reason || trigger?.last_error || "";
  const retryState = task.retry_state ?? {};
  const retryScheduled = task.status === "failed" && Boolean(retryState.next_retry_at);

  return (
    <div className="biz-detail-inner">
      {onBack && (
        <button type="button" className="biz-back" onClick={onBack}>← 返回任务列表</button>
      )}
      <Workshop status={task.status} done={task.steps.filter(s=>s.status==="completed").length} total={task.steps.length}/>
      <div className="biz-detail-top">
        <div className="biz-detail-title">
          <span className="biz-tpl">{templateLabel(task)}</span>
          <h3>{task.title}</h3>
          <div className="biz-detail-meta">创建 {fmtTime(task.created_at)} · 更新 {fmtTime(task.updated_at)} · 运行 {task.run_count} 次</div>
        </div>
        <StatusPill status={task.status} />
      </div>

      {task.description && <p className="biz-desc">{task.description}</p>}

      {task.status === "failed" && (
        <div className="biz-alert bad" role="alert">
          <strong>执行失败{task.reason_code ? `（${task.reason_code}）` : ""}</strong>
          {task.last_error && <span>{task.last_error}</span>}
        </div>
      )}

      {pending && (
        <section className="biz-approval" aria-label="人工确认">
          <div className="biz-approval-head">
            <span className="biz-badge solid">待人工确认</span>
            <strong>{pending.title}</strong>
          </div>
          <p className="biz-approval-hint">{pending.hint || "确认后才会继续执行后续步骤。"}</p>
          <div className="biz-approval-summary"><Markdown text={pending.summary} local /></div>
          <textarea rows={2} value={note} placeholder="确认备注（可选，例如：行动项归属已核对）"
                    onChange={(e) => setNote(e.target.value)} />
          <div className="biz-approval-actions">
            <button type="button" className="biz-primary" disabled={actionBusy}
                    onClick={() => onApprove(true, note)}>确认并继续</button>
            <button type="button" className="biz-danger" disabled={actionBusy}
                    onClick={() => onApprove(false, note)}>驳回并停止</button>
          </div>
        </section>
      )}

      <div className="biz-actions">
        {(task.status === "draft") && (
          <button type="button" className="biz-primary" disabled={actionBusy} onClick={() => onRun(false)}>开始执行</button>
        )}
        {task.status === "queued" && <button type="button" disabled>排队中…</button>}
        {task.status === "running" && (
          <button type="button" className="biz-danger" disabled={actionBusy} onClick={onCancel}>取消运行</button>
        )}
        {task.status === "waiting_approval" && (
          <button type="button" className="biz-danger" disabled={actionBusy} onClick={onCancel}>取消任务</button>
        )}
        {(task.status === "failed" || task.status === "cancelled") && (
          <button type="button" className="biz-primary" disabled={actionBusy} onClick={onRetry}>从断点重试</button>
        )}
        {task.status === "completed" && (
          <button type="button" className="biz-primary" disabled={actionBusy} onClick={() => onRun(false)}>重新运行</button>
        )}
        {task.notify_targets.length > 0 && hasContent && !running && (
          <button type="button" disabled={actionBusy} onClick={onPush}>推送到 IM</button>
        )}
        {triggerKind !== "manual" && !running && task.status !== "waiting_approval" && (
          <button type="button" disabled={actionBusy} onClick={onTestTrigger}>测试触发</button>
        )}
        {triggerKind !== "manual" && (
          <button type="button" disabled={actionBusy} onClick={() => onToggleTrigger(!triggerEnabled)}>
            {triggerEnabled ? "暂停自动触发" : "启用自动触发"}
          </button>
        )}
        {canEdit && <button type="button" disabled={actionBusy} onClick={onEdit}>编辑</button>}
        {task.knowledge_id && <span className="biz-archived">已归档到知识库</span>}
        {canDelete && (confirmDelete ? (
          <button type="button" className="biz-danger" disabled={actionBusy}
                  onClick={() => { setConfirmDelete(false); onDelete(); }}>确认删除？</button>
        ) : (
          <button type="button" className="biz-danger-ghost" disabled={actionBusy} onClick={() => setConfirmDelete(true)}>删除</button>
        ))}
      </div>
      {task.status === "completed" && sessionId && onOpenSession && (
        <button type="button" className="biz-link-btn" onClick={() => onOpenSession(sessionId)}>打开业务执行会话 →</button>
      )}

      <div className="biz-facts">
        <div><span>触发方式</span><b title={triggerLabel}>{triggerLabel}{triggerKind !== "manual" && !triggerEnabled ? "（已暂停）" : ""}</b></div>
        {triggerKind === "schedule" && (
          <div><span>下次触发</span><b>{triggerEnabled ? fmtTime(trigger?.next_fire_at) : "—"}</b></div>
        )}
        {triggerKind !== "manual" && (
          <div><span>最近触发</span><b>{trigger?.last_fired_at ? `${fmtTime(trigger.last_fired_at)}${lastResult ? ` · ${lastResult}` : ""}` : "尚未触发"}</b></div>
        )}
        <div><span>自动重试</span><b>{(task.retry_max ?? 0) > 0 ? `最多 ${task.retry_max} 次 · 退避基数 ${task.retry_backoff_s ?? 60} 秒` : "未开启"}</b></div>
        <div><span>IM 推送</span><b title={notifySummary}>{notifySummary}</b></div>
        <div><span>进度</span><b>{task.steps.filter((s) => s.status === "completed" || s.status === "waiting_approval").length} / {task.steps.length} 步</b></div>
        <div><span>最近运行</span><b>{task.last_run_id || "—"}</b></div>
      </div>
      {triggerKind !== "manual" && triggerNote && (
        <div className="biz-trigger-note" role="status">
          {trigger?.last_skip_reason ? `上次跳过：${trigger.last_skip_reason}` : `触发出错：${trigger?.last_error}`}
        </div>
      )}
      {retryScheduled && (
        <div className="biz-trigger-note retry" role="status">
          将在 {fmtTime(retryState.next_retry_at)} 自动重试（第 {retryState.attempt ?? 1}/{retryState.max ?? task.retry_max ?? 1} 次，退避 {retryState.delay_s ?? task.retry_backoff_s ?? 60} 秒）
        </div>
      )}

      <Blueprint nodes={task.steps} select={i=>{
        setOpenSteps(prev=>({...prev,[task.steps[i]!.id]:true}));
        routeRef.current?.children[i]?.scrollIntoView?.({block:"nearest"});
      }}/>
      <h4 className="biz-section-title">执行步骤</h4>
      <ol ref={routeRef} className="biz-steps">
        {task.steps.map((step, index) => (
          <StepCard key={step.id} step={step} index={index}
                    stepTitles={Object.fromEntries(task.steps.map((s) => [s.id, s.title]))}
                    open={openSteps[step.id] ?? (step.id === pending?.step_id)}
                    onToggle={(open) => setOpenSteps((prev) => ({ ...prev, [step.id]: open }))} />
        ))}
      </ol>

      <h4 className="biz-section-title">产物文件 <span>{task.artifacts.length}</span></h4>
      {task.artifacts.length === 0 ? (
        <p className="biz-hint">还没有产物。步骤完成后，智能体保存的文件和步骤结果会自动出现在这里。</p>
      ) : (
        <ul className="biz-artifacts">
          {task.artifacts.map((a, i) => (
            <li key={`${a.path}-${i}`}>
              <div className="biz-artifact-main">
                <strong title={a.path}>{a.name}</strong>
                <span className="biz-artifact-meta">
                  {ACTION_LABEL[a.action ?? ""] ?? a.action ?? "产物"}{a.size !== undefined ? ` · ${fmtSize(a.size)}` : ""}
                </span>
              </div>
              <div className="biz-artifact-actions">
                <button type="button" onClick={() => onOpenArtifact(a.path)}>打开</button>
                <button type="button" onClick={() => void navigator.clipboard?.writeText(a.path).catch(() => {})}>复制路径</button>
              </div>
            </li>
          ))}
        </ul>
      )}

      {task.runs.length > 0 && (
        <>
          <h4 className="biz-section-title">运行记录</h4>
          <ul className="biz-runs">
            {[...task.runs].reverse().slice(0, 6).map((run) => (
              <li key={run.run_id}>
                <span className={`biz-st biz-st-${run.state === "ok" ? "completed" : run.state === "failed" ? "failed" : run.state === "waiting_approval" ? "waiting_approval" : run.state === "cancelled" ? "cancelled" : "running"}`}>
                  {run.state === "ok" ? "成功" : run.state === "waiting_approval" ? "待确认" : run.state === "running" ? "运行中" : run.state === "failed" ? "失败" : run.state}
                </span>
                <span className="biz-run-trigger">{runTriggerLabel(run)}</span>
                <span className="biz-run-meta">{run.steps_done ?? 0}/{run.steps_total ?? task.steps.length} 步 · {fmtTime(run.started_at)}</span>
                {run.reason_code && <code>{run.reason_code}</code>}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

// ---------------- 页面 ----------------

export function BusinessPage({ projects = [], onOpenSession, initialTask }: {
  initialTask?: string;
  projects?: ProjectInfo[];
  onOpenSession?: (sid: string) => void;
}) {
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [tasks, setTasks] = useState<BusinessTaskSummary[]>([]);
  const [templates, setTemplates] = useState<BusinessTemplate[]>([]);
  const [notifyTargets, setNotifyTargets] = useState<ScheduleNotifyTarget[]>([]);
  const [sessionId, setSessionId] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(initialTask??null);
  const [detail, setDetail] = useState<BusinessTask | null>(null);
  const [filter, setFilter] = useState<Filter>("all");
  const [view, setView] = useState<"board" | "list">("board");
  const [query, setQuery] = useState("");
  const [editor, setEditor] = useState<EditorTarget>(null);
  const [triggerPreview, setTriggerPreview] = useState<TriggerPreview>(null);
  const [templateManagerOpen, setTemplateManagerOpen] = useState(false);
  const [templateEditor, setTemplateEditor] = useState<{ template: BusinessTemplate | null; editingExisting: boolean } | null>(null);
  const [tplBusy, setTplBusy] = useState(false);
  const [notice, setNotice] = useState<Notice>(null);
  const [busy, setBusy] = useState(false);
  const noticeTimer = useRef<number | null>(null);
  const saveTimer = useRef<number | null>(null);
  const tplTimer = useRef<number | null>(null);
  const selectedRef = useRef<string | null>(null);
  const detailRef = useRef<BusinessTask | null>(null);
  selectedRef.current = selectedId;
  detailRef.current = detail;

  function showNotice(ok: boolean, text: string) {
    setNotice({ ok, text });
    if (noticeTimer.current !== null) window.clearTimeout(noticeTimer.current);
    noticeTimer.current = window.setTimeout(() => setNotice(null), 4200);
  }

  function handleMsg(m: RuntimeMsg) {
    if (m.type === "business.state") {
      const msg = m as BusinessStateMsg;
      setEnabled(msg.enabled);
      setTasks(msg.tasks ?? []);
      setTemplates(msg.templates ?? []);
      setNotifyTargets(msg.notify_targets ?? []);
      setSessionId(msg.session_id ?? "");
      const current = selectedRef.current;
      if (current && !(msg.tasks ?? []).some((t) => t.id === current)) {
        setSelectedId(null);
        setDetail(null);
      }
      return;
    }
    if (m.type === "business.task") {
      if (m.task) {
        const current = selectedRef.current;
        if (!current || m.task.id === current) {
          setSelectedId(m.task.id);
          setDetail(m.task);
        }
      } else {
        if (m.error) {
          showNotice(false, m.error);
          if (selectedRef.current) setSelectedId(null);
        }
        setDetail(null);
      }
      return;
    }
    if (m.type === "business.ack") {
      if (m.command === "business.trigger_preview") {
        setTriggerPreview({ ok: m.ok, message: m.message, next_fire_at: m.next_fire_at });
        return;
      }
      if (m.command === "business.template_save" || m.command === "business.template_delete") {
        if (tplTimer.current !== null) { window.clearTimeout(tplTimer.current); tplTimer.current = null; }
        setTplBusy(false);
        if (m.command === "business.template_save" && m.ok) setTemplateEditor(null);
        if (m.message) showNotice(m.ok, m.message);
        return;
      }
      if (m.command === "business.save") {
        if (saveTimer.current !== null) { window.clearTimeout(saveTimer.current); saveTimer.current = null; }
        setBusy(false);
        if (m.ok) {
          setEditor(null);
          if (m.task_id) {
            setSelectedId(m.task_id);
            void ipc.getBusinessTask(m.task_id);
          }
        }
      }
      if (m.ok && m.command === "business.delete") {
        setSelectedId(null);
        setDetail(null);
      }
      if (m.message) showNotice(m.ok, m.message);
      return;
    }
    if (m.type === "business.log") {
      const current = detailRef.current;
      if (!current || current.id !== m.task_id) return;
      setDetail((prev) => {
        if (!prev || prev.id !== m.task_id) return prev;
        return {
          ...prev,
          steps: prev.steps.map((step) => {
            if (step.id !== m.step_id) return step;
            const exists = step.logs.some((l) => l.at === m.log.at && l.text === m.log.text && l.kind === m.log.kind);
            if (exists) return step;
            return { ...step, logs: [...step.logs, m.log].slice(-80) };
          }),
        };
      });
    }
  }

  useEffect(() => {
    const off = ipc.onMessage(handleMsg);
    if(initialTask)void ipc.getBusinessTask(initialTask).catch(e=>{
      setSelectedId(null);showNotice(false,String(e));
    });
    void ipc.getBusinessState().catch((e) => showNotice(false, String(e)));
    return () => {
      off();
      if (noticeTimer.current !== null) window.clearTimeout(noticeTimer.current);
      if (saveTimer.current !== null) window.clearTimeout(saveTimer.current);
      if (tplTimer.current !== null) window.clearTimeout(tplTimer.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function selectTask(id: string) {
    if (selectedId === id && detail?.id === id) return;
    setSelectedId(id);
    setDetail(null);
    void ipc.getBusinessTask(id);
  }

  function refresh() {
    void ipc.getBusinessState();
    if (selectedId) void ipc.getBusinessTask(selectedId);
  }

  function saveTask(draft: BusinessTaskDraft) {
    setBusy(true);
    if (saveTimer.current !== null) window.clearTimeout(saveTimer.current);
    saveTimer.current = window.setTimeout(() => {
      saveTimer.current = null;
      setBusy(false);
      showNotice(false, "保存超时：后台没有响应，请检查连接后重试");
    }, 10000);
    void ipc.saveBusinessTask(draft).catch((e) => {
      if (saveTimer.current !== null) { window.clearTimeout(saveTimer.current); saveTimer.current = null; }
      setBusy(false);
      showNotice(false, String(e));
    });
  }

  function openNewEditor() {
    setTriggerPreview(null);
    setEditor({ mode: "new" });
  }

  function saveTemplate(draft: Partial<BusinessTemplate>) {
    setTplBusy(true);
    if (tplTimer.current !== null) window.clearTimeout(tplTimer.current);
    tplTimer.current = window.setTimeout(() => {
      tplTimer.current = null;
      setTplBusy(false);
      showNotice(false, "保存模板超时：后台没有响应，请检查连接后重试");
    }, 10000);
    void ipc.saveBusinessTemplate(draft).catch((e) => {
      if (tplTimer.current !== null) { window.clearTimeout(tplTimer.current); tplTimer.current = null; }
      setTplBusy(false);
      showNotice(false, String(e));
    });
  }

  function deleteTemplate(tpl: BusinessTemplate) {
    setTplBusy(true);
    if (tplTimer.current !== null) window.clearTimeout(tplTimer.current);
    tplTimer.current = window.setTimeout(() => {
      tplTimer.current = null;
      setTplBusy(false);
      showNotice(false, "删除模板超时：后台没有响应，请检查连接后重试");
    }, 10000);
    void ipc.deleteBusinessTemplate(tpl.id).catch((e) => {
      if (tplTimer.current !== null) { window.clearTimeout(tplTimer.current); tplTimer.current = null; }
      setTplBusy(false);
      showNotice(false, String(e));
    });
  }

  const counts = useMemo(() => ({
    all: tasks.length,
    active: tasks.filter((t) => matchesFilter(t, "active")).length,
    waiting_approval: tasks.filter((t) => matchesFilter(t, "waiting_approval")).length,
    completed: tasks.filter((t) => matchesFilter(t, "completed")).length,
    failed: tasks.filter((t) => matchesFilter(t, "failed")).length,
  }), [tasks]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return tasks.filter((t) => {
      if (!matchesFilter(t, filter)) return false;
      if (!q) return true;
      return [t.title, t.description, templateLabel(t), t.last_error, t.reason_code]
        .some((v) => String(v || "").toLowerCase().includes(q));
    });
  }, [tasks, filter, query]);

  const detailTask = detail && detail.id === selectedId ? detail : null;

  const actions = detailTask ? {
    edit: () => { setTriggerPreview(null); setTemplateEditor(null); setTemplateManagerOpen(false); setEditor({ mode: "edit", task: detailTask }); },
    remove: () => { setBusy(true); void ipc.deleteBusinessTask(detailTask.id).finally(() => setBusy(false)); },
    run: (resume: boolean) => { void ipc.runBusinessTask(detailTask.id, resume).catch((e) => showNotice(false, String(e))); },
    retry: () => { void ipc.retryBusinessTask(detailTask.id).catch((e) => showNotice(false, String(e))); },
    cancel: () => { void ipc.cancelBusinessTask(detailTask.id).catch((e) => showNotice(false, String(e))); },
    approve: (approved: boolean, note: string) => {
      const stepId = detailTask.pending_approval?.step_id ?? "";
      setBusy(true);
      void ipc.approveBusinessTask(detailTask.id, stepId, approved, note)
        .catch((e) => showNotice(false, String(e))).finally(() => setBusy(false));
    },
    push: () => { void ipc.pushBusinessTask(detailTask.id).catch((e) => showNotice(false, String(e))); },
    openArtifact: (path: string) => { void ipc.openBusinessArtifact(detailTask.id, path).catch((e) => showNotice(false, String(e))); },
    toggleTrigger: (enabled: boolean) => {
      setBusy(true);
      void ipc.toggleBusinessTrigger(detailTask.id, enabled)
        .catch((e) => showNotice(false, String(e))).finally(() => setBusy(false));
    },
    testTrigger: () => {
      setBusy(true);
      void ipc.testBusinessTrigger(detailTask.id)
        .catch((e) => showNotice(false, String(e))).finally(() => setBusy(false));
    },
  } : null;

  return (
    <div className="biz-page">
      <header className="boundary-head biz-head">
        <div>
          <h2>业务任务</h2>
          <p className="yard-label"><span className="mill">百工坊</span><span className="dock">星港</span>　{counts.waiting_approval ? `有 ${counts.waiting_approval} 项等你确认` : "从任务图纸到成果交付"}</p>
        </div>
        <div className="biz-head-actions">
          {sessionId && onOpenSession && (
            <button type="button" onClick={() => onOpenSession(sessionId)}>打开业务会话</button>
          )}
          <button type="button" onClick={() => setTemplateManagerOpen(true)}>模板管理</button>
          <button type="button" onClick={refresh}>↻ 刷新</button>
          <button type="button" className="biz-primary" onClick={openNewEditor}>＋ 新建业务任务</button>
        </div>
      </header>

      {enabled === false && (
        <div className="biz-banner" role="status">
          业务任务模块已关闭：移除环境变量 <code>YOAI_BUSINESS=0</code> 后重启 YoAi。
        </div>
      )}
      {notice && (
        <div className={`biz-notice ${notice.ok ? "ok" : "bad"}`} role="status">
          <span>{notice.text}</span>
          <button type="button" aria-label="关闭提示" onClick={() => setNotice(null)}>×</button>
        </div>
      )}

      <div className="biz-stats" role="tablist" aria-label="按状态筛选">
        {([
          ["all", "全部任务"], ["active", "进行中"], ["waiting_approval", "待确认"],
          ["completed", "已完成"], ["failed", "失败 / 取消"],
        ] as Array<[Filter, string]>).map(([key, label]) => (
          <button key={key} type="button" role="tab" aria-selected={filter === key}
                  className={`biz-stat ${filter === key ? "on" : ""}`} onClick={() => setFilter(key)}>
            <span>{label}</span><b>{counts[key]}</b>
          </button>
        ))}
      </div>

      <div className="biz-toolbar">
        <div className="biz-view-switch" role="group" aria-label="视图">
          <button type="button" aria-pressed={view === "board"} className={view === "board" ? "on" : ""}
                  onClick={() => setView("board")}>看板</button>
          <button type="button" aria-pressed={view === "list"} className={view === "list" ? "on" : ""}
                  onClick={() => setView("list")}>列表</button>
        </div>
        <input className="biz-search" aria-label="搜索业务任务" value={query}
               placeholder="搜索标题、模板或失败原因…" onChange={(e) => setQuery(e.target.value)} />
        <span className="biz-count">显示 {filtered.length} / {tasks.length}</span>
      </div>

      <div className={`biz-layout ${selectedId ? "has-detail" : ""}`}>
        <section className="biz-list-pane" aria-label="业务任务列表">
          {tasks.length === 0 ? (
            <div className="biz-empty">
              <Workshop status="draft"/><h3>还没有业务任务</h3><p>选一份模板，填入材料，开始第一次交付。</p>
              <button type="button" className="biz-primary" onClick={openNewEditor}>＋ 新建业务任务</button>
            </div>
          ) : filtered.length === 0 ? (
            <div className="biz-empty"><p>当前筛选下没有任务。</p><button type="button" onClick={() => { setFilter("all"); setQuery(""); }}>清除筛选</button></div>
          ) : view === "board" ? (
            <div className="biz-board">
              {COLUMNS.map((col) => {
                const items = filtered.filter((t) => col.statuses.includes(t.status));
                if (!items.length) return null;
                return (
                  <div key={col.key} className="biz-column" data-column={col.key}>
                    <div className="biz-column-head"><span>{col.label}</span><b>{items.length}</b></div>
                    <div className="biz-column-body">
                      {items.map((task) => (
                        <button key={task.id} type="button" data-task-id={task.id}
                                className={`biz-card ${selectedId === task.id ? "sel" : ""} ${task.status === "waiting_approval" ? "needs" : ""}`}
                                aria-pressed={selectedId === task.id} onClick={() => selectTask(task.id)}>
                          <Workshop status={task.status} done={task.steps_done} total={task.steps_total}/>
                          <div className="biz-card-top">
                            <span className="biz-tpl">{templateLabel(task)}</span>
                            <StatusPill status={task.status} />
                          </div>
                          <strong className="biz-card-title">{task.title}</strong>
                          {task.pending_approval && (
                            <span className="biz-card-approval">待确认：{task.pending_approval.title}</span>
                          )}
                          {task.last_error && task.status === "failed" && (
                            <span className="biz-card-error">{task.reason_code || "失败"} · {task.last_error}</span>
                          )}
                          <ProgressBar done={task.steps_done} total={task.steps_total} />
                          <div className="biz-card-meta">
                            <span>{task.steps_done}/{task.steps_total} 步</span>
                            <span>{task.artifact_count} 个产物</span>
                            <span>{fmtTime(task.updated_at)}</span>
                          </div>
                        </button>
                      ))}
                    </div>
                  </div>
                );
              })}
            </div>
          ) : (
            <div className="biz-table">
              <div className="biz-table-head">
                <span>任务</span><span>状态</span><span>进度</span><span>产物</span><span>更新时间</span>
              </div>
              {filtered.map((task) => (
                <button key={task.id} type="button" data-task-id={task.id}
                        className={`biz-row ${selectedId === task.id ? "sel" : ""}`}
                        aria-pressed={selectedId === task.id} onClick={() => selectTask(task.id)}>
                  <span className="biz-row-title">
                    <strong>{task.title}</strong>
                    <small>{templateLabel(task)}{task.last_error ? ` · ${task.last_error}` : ""}</small>
                  </span>
                  <StatusPill status={task.status} />
                  <span className="biz-row-progress"><ProgressBar done={task.steps_done} total={task.steps_total} /><small>{task.steps_done}/{task.steps_total}</small></span>
                  <span>{task.artifact_count}</span>
                  <span>{fmtTime(task.updated_at)}</span>
                </button>
              ))}
            </div>
          )}
        </section>

        <aside className="biz-detail" aria-label="任务详情">
          {detailTask && actions ? (
            <TaskDetail key={detailTask.id} task={detailTask} notifyTargets={notifyTargets} sessionId={sessionId}
                        onOpenSession={onOpenSession} actionBusy={busy}
                        onBack={() => { setSelectedId(""); setDetail(null); }}
                        onEdit={actions.edit} onDelete={actions.remove}
                        onRun={actions.run} onRetry={actions.retry} onCancel={actions.cancel}
                        onApprove={actions.approve} onPush={actions.push} onOpenArtifact={actions.openArtifact}
                        onToggleTrigger={actions.toggleTrigger} onTestTrigger={actions.testTrigger} />
          ) : selectedId ? (
            <div className="biz-detail-empty"><p>正在载入任务详情…</p></div>
          ) : (
            <div className="biz-detail-empty">
              <Workshop status="draft"/>
              <h3>选择或新建一个业务任务</h3>
              <p>任务详情会展示每一步的状态、工具日志、人工确认、产物文件和运行记录。</p>
              <button type="button" className="biz-primary" onClick={openNewEditor}>＋ 新建业务任务</button>
            </div>
          )}
        </aside>
      </div>

      {editor && (
        <TaskEditor initial={editor} templates={templates} notifyTargets={notifyTargets}
                    projects={projects} saving={busy} triggerPreview={triggerPreview}
                    onSave={saveTask} onCancel={() => { setEditor(null); setTriggerPreview(null); }}
                    onPreviewTrigger={(trig) => {
                      setTriggerPreview(null);
                      void ipc.previewBusinessTrigger(trig).catch((e) => showNotice(false, String(e)));
                    }} />
      )}
      {templateManagerOpen && (
        <TemplateManager templates={templates} saving={tplBusy}
                         onNew={() => setTemplateEditor({ template: null, editingExisting: false })}
                         onCopy={(tpl) => setTemplateEditor({
                           template: { ...tpl, name: `${tpl.name} 副本`, builtin: false },
                           editingExisting: false,
                         })}
                         onEdit={(tpl) => setTemplateEditor({ template: tpl, editingExisting: true })}
                         onDelete={deleteTemplate}
                         onClose={() => { setTemplateManagerOpen(false); setTemplateEditor(null); }} />
      )}
      {templateEditor && (
        <TemplateEditor initial={templateEditor.template} editingExisting={templateEditor.editingExisting}
                        saving={tplBusy} onSave={saveTemplate}
                        onCancel={() => setTemplateEditor(null)} />
      )}
    </div>
  );
}