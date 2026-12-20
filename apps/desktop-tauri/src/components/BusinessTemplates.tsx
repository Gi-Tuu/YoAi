import { Blueprint, Stages, route } from "./Workshop";
import { useMemo, useRef, useState } from "react";
import type {
  BusinessTemplate, BusinessTemplateInput, BusinessTemplateStep,
} from "../types/ipc";

type TemplateSaveDraft = Partial<BusinessTemplate> & {
  inputs: BusinessTemplateInput[];
  steps: BusinessTemplateStep[];
};

const INPUT_TYPE_LABEL: Record<string, string> = {
  text: "单行文本", textarea: "多行文本", date: "日期",
};

function newInput(index: number): BusinessTemplateInput {
  return { key: `field_${index}`, label: "", type: "text", required: false, placeholder: "" };
}

function newStepStep(stepId: string): BusinessTemplateStep {
  return {
    id: stepId, title: "", prompt: "", depends_on: [], acceptance: "",
    requires_approval: false, allowed_tools: [],
  };
}

function nextStepId(steps: BusinessTemplateStep[]): string {
  const used = new Set(steps.map((s) => s.id));
  let i = steps.length + 1;
  while (used.has(`st_${i}`)) i += 1;
  return `st_${i}`;
}

export function TemplateManager({ templates, saving, onNew, onCopy, onEdit, onDelete, onClose }: {
  templates: BusinessTemplate[];
  saving: boolean;
  onNew: () => void;
  onCopy: (template: BusinessTemplate) => void;
  onEdit: (template: BusinessTemplate) => void;
  onDelete: (template: BusinessTemplate) => void;
  onClose: () => void;
}) {
  const [confirmId, setConfirmId] = useState("");
  const builtinCount = templates.filter((t) => t.builtin).length;
  const customCount = templates.length - builtinCount;
  return (
    <div className="modal-overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal-card biz-modal biz-template-manager" role="dialog" aria-modal="true" aria-label="业务模板管理">
        <div className="biz-modal-head">
          <div>
            <div className="modal-title">业务模板</div>
            <p>内置模板可直接使用或复制；自定义模板可以编辑输入字段、执行步骤、依赖与人工确认节点。</p>
          </div>
          <button type="button" className="biz-icon-btn" aria-label="关闭" onClick={onClose}>×</button>
        </div>
        <div className="biz-modal-body">
          <div className="biz-tpl-toolbar">
            <span className="biz-hint">共 {templates.length} 个模板：内置 {builtinCount} 个，自定义 {customCount} 个</span>
            <button type="button" className="biz-primary" disabled={saving} onClick={onNew}>＋ 新建自定义模板</button>
          </div>
          <div className="biz-tpl-list">
            {templates.map((t) => (
              <article key={t.id} className="biz-tpl-card" data-template-id={t.id}>
                <div className="biz-tpl-card-main">
                  <div className="biz-tpl-card-head">
                    <strong>{t.name}</strong>
                    <span className={`biz-badge ${t.builtin ? "" : "solid"}`}>{t.builtin ? "内置" : "自定义"}</span>
                  </div>
                  <p>{t.summary || t.description || "未填写说明"}</p>
                  <Stages nodes={t.steps}/><div className="biz-tpl-card-meta">
                    {t.steps_count} 步{t.approval_steps ? ` · ${t.approval_steps} 个人工确认` : ""} · {t.inputs.length} 个输入字段
                  </div>
                </div>
                <div className="biz-tpl-card-actions">
                  <button type="button" disabled={saving} onClick={() => onCopy(t)}>复制</button>
                  {!t.builtin && (
                    <button type="button" disabled={saving} onClick={() => onEdit(t)}>编辑</button>
                  )}
                  {!t.builtin && (confirmId === t.id ? (
                    <>
                      <button type="button" className="biz-danger" disabled={saving}
                              onClick={() => { setConfirmId(""); onDelete(t); }}>确认删除</button>
                      <button type="button" onClick={() => setConfirmId("")}>取消</button>
                    </>
                  ) : (
                    <button type="button" className="biz-danger-ghost" disabled={saving}
                            onClick={() => setConfirmId(t.id)}>删除</button>
                  ))}
                </div>
              </article>
            ))}
          </div>
        </div>
        <div className="biz-modal-actions">
          <button type="button" onClick={onClose}>关闭</button>
        </div>
      </div>
    </div>
  );
}

export function TemplateEditor({ initial, editingExisting, saving, onSave, onCancel }: {
  initial: BusinessTemplate | null;  // null = 新建空白模板；有值 = 复制或编辑
  editingExisting: boolean;
  saving: boolean;
  onSave: (template: TemplateSaveDraft) => void;
  onCancel: () => void;
}) {
  const templateId = editingExisting ? initial?.id : undefined;
  const [name, setName] = useState(initial?.name ?? "");
  const [summary, setSummary] = useState(initial?.summary ?? "");
  const [description, setDescription] = useState(initial?.description ?? "");
  const [inputs, setInputs] = useState<BusinessTemplateInput[]>(() =>
    (initial?.inputs?.length ? initial.inputs : [newInput(1)]).map((f) => ({ ...f })));
  const [steps, setSteps] = useState<BusinessTemplateStep[]>(() =>
    (initial?.steps?.length ? initial.steps : [newStepStep("st_1")]).map((s) => ({
      ...s, depends_on: [...(s.depends_on ?? [])], allowed_tools: [...(s.allowed_tools ?? [])],
    })));
  const [error, setError] = useState("");
  const dialogRef = useRef<HTMLDivElement>(null);

  const title = editingExisting ? "编辑自定义模板" : "新建自定义模板";

  const otherSteps = useMemo(() => steps.map((s, i) => ({ id: s.id, label: s.title || `步骤 ${i + 1}` })), [steps]);

  function updateInput(index: number, patch: Partial<BusinessTemplateInput>) {
    setInputs((prev) => prev.map((f, i) => i === index ? { ...f, ...patch } : f));
  }

  function addInput() {
    setInputs((prev) => {
      const used = new Set(prev.map((f) => f.key));
      let n = prev.length + 1;
      while (used.has(`field_${n}`)) n += 1;
      return [...prev, newInput(n)];
    });
  }

  function removeInput(index: number) {
    setInputs((prev) => prev.length <= 1 ? prev : prev.filter((_, i) => i !== index));
  }

  function updateStep(index: number, patch: Partial<BusinessTemplateStep>) {
    setSteps((prev) => prev.map((s, i) => i === index ? { ...s, ...patch } : s));
  }

  function addStep() {
    setSteps((prev) => [...prev, newStepStep(nextStepId(prev))]);
  }

  function removeStep(index: number) {
    setSteps((prev) => {
      if (prev.length <= 1) return prev;
      const removed = prev[index]?.id;
      return prev.filter((_, i) => i !== index).map((s) => ({
        ...s, depends_on: s.depends_on.filter((d) => d !== removed),
      }));
    });
  }

  function moveStep(index: number, delta: number) {
    setSteps((prev) => {
      const target = index + delta;
      if (target < 0 || target >= prev.length) return prev;
      const next = [...prev];
      const a = next[index];
      const b = next[target];
      if (!a || !b) return prev;
      next[index] = b;
      next[target] = a;
      return next;
    });
  }

  function toggleDep(index: number, depId: string) {
    setSteps((prev) => prev.map((s, i) => {
      if (i !== index) return s;
      const has = s.depends_on.includes(depId);
      return { ...s, depends_on: has ? s.depends_on.filter((d) => d !== depId) : [...s.depends_on, depId] };
    }));
  }

  function submit() {
    if (!name.trim()) return setError("请填写模板名称");
    if (steps.length === 0) return setError("至少需要一个步骤");
    const cleanInputs: BusinessTemplateInput[] = [];
    const seenKeys = new Set<string>();
    for (let i = 0; i < inputs.length; i += 1) {
      const f = inputs[i]!;
      const key = f.key.trim().toLowerCase();
      if (!/^[a-z][a-z0-9_]{0,39}$/.test(key)) {
        return setError(`第 ${i + 1} 个输入字段的键名不合法：需以小写字母开头，仅含小写字母、数字、下划线，最长 40 位`);
      }
      if (seenKeys.has(key)) return setError(`输入字段键名重复：${key}`);
      seenKeys.add(key);
      if (!f.label.trim()) return setError(`请填写第 ${i + 1} 个输入字段的名称`);
      cleanInputs.push({
        key, label: f.label.trim(), type: f.type || "text",
        required: Boolean(f.required), placeholder: (f.placeholder ?? "").trim(),
      });
    }
    const cleanSteps: BusinessTemplateStep[] = [];
    for (let i = 0; i < steps.length; i += 1) {
      const s = steps[i]!;
      if (!s.title.trim()) return setError(`请填写第 ${i + 1} 个步骤的标题`);
      if (!s.prompt.trim()) return setError(`请填写第 ${i + 1} 个步骤的指令`);
      cleanSteps.push({
        id: s.id || `st_${i + 1}`,
        title: s.title.trim(),
        prompt: s.prompt.trim(),
        acceptance: (s.acceptance ?? "").trim(),
        depends_on: s.depends_on.filter((d) => steps.some((x) => x.id === d && x.id !== s.id)),
        requires_approval: Boolean(s.requires_approval),
        allowed_tools: (s.allowed_tools ?? []).map((x) => x.trim()).filter(Boolean),
      });
    }
    if (!route(steps)) return setError("步骤依赖形成循环或缺少步骤");
    onSave({
      ...(templateId ? { id: templateId } : {}),
      name: name.trim(),
      summary: summary.trim(),
      description: description.trim(),
      inputs: cleanInputs,
      steps: cleanSteps,
      builtin: false,
    });
  }

  return (
    <div className="modal-overlay biz-modal-top" onMouseDown={(e) => { if (e.target === e.currentTarget) onCancel(); }}>
      <div ref={dialogRef} className="modal-card biz-modal biz-template-editor" role="dialog" aria-modal="true" aria-label={title}>
        <div className="biz-modal-head">
          <div>
            <div className="modal-title">{title}</div>
            <p>定义输入材料和交付步骤，保存前可在流程图纸上预演。</p>
          </div>
          <button type="button" className="biz-icon-btn" aria-label="关闭" disabled={saving} onClick={onCancel}>×</button>
        </div>
        <div className="biz-modal-body">
          <div className="biz-form">
            <label>模板名称
              <input aria-label="模板名称" value={name} maxLength={80} placeholder="例如：客户反馈周报"
                     onChange={(e) => setName(e.target.value)} />
            </label>
            <label>一句话说明
              <input aria-label="模板一句话说明" value={summary} maxLength={240}
                     placeholder="会出现在模板卡片上，概括输入和产出" onChange={(e) => setSummary(e.target.value)} />
            </label>
            <label>模板描述
              <textarea aria-label="模板描述" rows={2} value={description} maxLength={4000}
                        placeholder="适用场景、注意事项；会作为任务的默认说明" onChange={(e) => setDescription(e.target.value)} />
            </label>

            <section className="biz-tpl-section" aria-label="输入字段">
              <div className="biz-tpl-section-head">
                <div><b>输入字段</b><small>创建任务时填写；带必填的字段不填不能创建</small></div>
                <button type="button" onClick={addInput}>＋ 添加输入字段</button>
              </div>
              <div className="biz-tpl-inputs">
                {inputs.map((field, index) => (
                  <div className="biz-tpl-input-row" key={index}>
                    <label>键名
                      <input aria-label={`输入键名 ${index + 1}`} value={field.key} maxLength={40}
                             disabled={editingExisting} placeholder="如 transcript"
                             onChange={(e) => updateInput(index, { key: e.target.value })} />
                    </label>
                    <label>名称
                      <input aria-label={`输入名称 ${index + 1}`} value={field.label} maxLength={60}
                             placeholder="如 会议纪要" onChange={(e) => updateInput(index, { label: e.target.value })} />
                    </label>
                    <label>类型
                      <select aria-label={`输入类型 ${index + 1}`} value={field.type}
                              onChange={(e) => updateInput(index, { type: e.target.value as BusinessTemplateInput["type"] })}>
                        {Object.entries(INPUT_TYPE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                      </select>
                    </label>
                    <label>占位提示
                      <input aria-label={`输入占位提示 ${index + 1}`} value={field.placeholder ?? ""} maxLength={200}
                             onChange={(e) => updateInput(index, { placeholder: e.target.value })} />
                    </label>
                    <label className="biz-check biz-tpl-required">
                      <input type="checkbox" aria-label={`必填 ${index + 1}`} checked={Boolean(field.required)}
                             onChange={(e) => updateInput(index, { required: e.target.checked })} />
                      <span>必填</span>
                    </label>
                    <button type="button" className="biz-danger-ghost" aria-label={`删除输入字段 ${index + 1}`}
                            disabled={inputs.length <= 1} onClick={() => removeInput(index)}>删除</button>
                  </div>
                ))}
              </div>
            </section>

            <section className="biz-tpl-section" aria-label="执行步骤">
              <div className="biz-tpl-section-head">
                <div><b>执行步骤</b><small>先执行依赖已满足的第一步，人工确认后继续。</small></div>
                <button type="button" onClick={addStep}>＋ 添加步骤</button>
              </div>
              <Blueprint nodes={steps} move={(i,j)=>moveStep(i,j-i)} select={i=>{
                const card=dialogRef.current?.querySelectorAll<HTMLElement>(".biz-tpl-step-card")[i];
                card?.scrollIntoView?.({block:"center"});
                card?.querySelector("input")?.focus({preventScroll:true});
              }}/>
              <div className="biz-tpl-steps">
                {steps.map((step, index) => (
                  <article className="biz-tpl-step-card" key={step.id}>
                    <div className="biz-tpl-step-head">
                      <strong>步骤 {index + 1}</strong>
                      <span className="biz-step-meta">{step.id}</span>
                      <div className="biz-tpl-step-tools">
                        <button type="button" aria-label={`上移步骤 ${index + 1}`} disabled={index === 0}
                                onClick={() => moveStep(index, -1)}>↑</button>
                        <button type="button" aria-label={`下移步骤 ${index + 1}`} disabled={index === steps.length - 1}
                                onClick={() => moveStep(index, 1)}>↓</button>
                        <button type="button" className="biz-danger-ghost" aria-label={`删除步骤 ${index + 1}`}
                                disabled={steps.length <= 1} onClick={() => removeStep(index)}>删除</button>
                      </div>
                    </div>
                    <label>步骤标题
                      <input aria-label={`步骤标题 ${index + 1}`} value={step.title} maxLength={120}
                             onChange={(e) => updateStep(index, { title: e.target.value })} />
                    </label>
                    <label>步骤指令
                      <textarea aria-label={`步骤指令 ${index + 1}`} rows={4} value={step.prompt}
                                maxLength={20000} placeholder="告诉智能体这一步具体做什么、输出什么；可用 {{字段键名}} 引用任务输入，如 {{repo}}"
                                onChange={(e) => updateStep(index, { prompt: e.target.value })} />
                    </label>
                    <label>步骤验收标准（可选）
                      <textarea aria-label={`步骤验收 ${index + 1}`} rows={2} value={step.acceptance}
                                onChange={(e) => updateStep(index, { acceptance: e.target.value })} />
                    </label>
                    <div className="biz-tpl-step-grid">
                      <label className="biz-check">
                        <input type="checkbox" aria-label={`需要人工确认 ${index + 1}`}
                               checked={step.requires_approval}
                               onChange={(e) => updateStep(index, { requires_approval: e.target.checked })} />
                        <span>本步骤完成后需要人工确认</span>
                      </label>
                      <label>额外允许工具（逗号分隔，可选）
                        <input aria-label={`可用工具 ${index + 1}`} value={step.allowed_tools.join(", ")}
                               placeholder="留空使用默认无人值守白名单"
                               onChange={(e) => updateStep(index, {
                                 allowed_tools: e.target.value.split(/[,，]/).map((x) => x.trim()).filter(Boolean),
                               })} />
                      </label>
                    </div>
                    <div className="biz-tpl-deps">
                      <span>依赖步骤（必须先完成）</span>
                      {otherSteps.filter((o) => o.id !== step.id).length === 0 ? (
                        <small>暂无其他步骤</small>
                      ) : otherSteps.filter((o) => o.id !== step.id).map((o) => (
                        <label key={o.id} className="biz-check">
                          <input type="checkbox" aria-label={`依赖 ${o.label}`}
                                 checked={step.depends_on.includes(o.id)}
                                 onChange={() => toggleDep(index, o.id)} />
                          <span>{o.label}</span>
                        </label>
                      ))}
                    </div>
                  </article>
                ))}
              </div>
            </section>
          </div>
          {error && <div className="biz-form-error" role="alert">{error}</div>}
        </div>
        <div className="biz-modal-actions">
          <button type="button" disabled={saving} onClick={onCancel}>取消</button>
          <button type="button" className="biz-primary" disabled={saving} onClick={submit}>
            {saving ? "保存中…" : "保存模板"}
          </button>
        </div>
      </div>
    </div>
  );
}