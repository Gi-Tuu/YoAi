"""业务任务模板：内置「会议纪要跟进」「自定义业务任务」以及持久化的自定义模板。

模板只描述业务步骤和验收标准，不绑定任何外部项目或第三方服务；
执行全部复用 YoAi 自己的智能体、知识库、产物目录和 IM 通道。
"""

from __future__ import annotations

import copy
import re
import uuid
from typing import Any

from yoai.business.models import (
    MAX_STEPS,
    BusinessError,
    BusinessStep,
    BusinessTask,
    clean_inputs,
    _clean_block,
    _clean_line,
)

MEETING_FOLLOWUP_ID = "meeting_followup"
CUSTOM_ID = "custom"
BUILTIN_TEMPLATE_IDS = {MEETING_FOLLOWUP_ID, CUSTOM_ID}
_TEMPLATE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_INPUT_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_INPUT_TYPES = ("text", "textarea", "date")
MAX_TEMPLATE_INPUTS = 20
MAX_TEMPLATE_SUMMARY = 240

_TEMPLATES: list[dict[str, Any]] = [
    {
        "id": MEETING_FOLLOWUP_ID,
        "name": "会议纪要跟进",
        "summary": "会议纪要 → 提取行动项 → 人工确认 → 生成跟进表 → 跟进提醒",
        "description": "把会议纪要转成可执行的行动项清单、跟进表和提醒话术；行动项先经人工确认，再进入后续交付。",
        "builtin": True,
        "steps_count": 3,
        "approval_steps": 1,
        "inputs": [
            {
                "key": "meeting_title", "label": "会议主题", "type": "text", "required": False,
                "placeholder": "例如：12 月产品周会",
            },
            {
                "key": "participants", "label": "参会人", "type": "text", "required": False,
                "placeholder": "可选，例如：张三、李四、王五",
            },
            {
                "key": "due_date", "label": "默认截止时间", "type": "text", "required": False,
                "placeholder": "可选，例如：2026-12-25 或 本周五；未写明时不要猜测",
            },
            {
                "key": "transcript", "label": "会议纪要 / 转写文本", "type": "textarea", "required": True,
                "placeholder": "粘贴完整会议纪要、讨论记录或语音转写文本……",
            },
        ],
    },
    {
        "id": CUSTOM_ID,
        "name": "自定义业务任务",
        "summary": "写清目标、材料与验收标准，由单个执行步骤产出交付物",
        "description": "适合一次性报告、整理、分析等业务任务；输入材料越完整，产出越稳定。",
        "builtin": True,
        "steps_count": 1,
        "approval_steps": 0,
        "inputs": [
            {
                "key": "goal", "label": "任务目标", "type": "textarea", "required": True,
                "placeholder": "例如：整理本周客户反馈，输出问题分类和优先级建议……",
            },
            {
                "key": "context", "label": "补充材料 / 约束", "type": "textarea", "required": False,
                "placeholder": "可选：数据、背景、格式要求、不要做什么……",
            },
            {
                "key": "acceptance", "label": "额外验收标准", "type": "textarea", "required": False,
                "placeholder": "可选：例如必须给出处、不要编造数字、输出表格……",
            },
        ],
    },
]


def _meeting_steps(title: str) -> list[BusinessStep]:
    return [
        BusinessStep(
            id="extract_actions",
            title="提取行动项",
            prompt=(
                "从输入材料中的会议纪要 / 转写文本里提取所有明确的行动项。\n"
                "逐条整理为 Markdown 表格，列固定为：序号 | 行动项 | 负责人 | 截止时间 | 优先级 | 来源片段 | 备注。\n"
                "规则：\n"
                "1. 只写纪要里明确出现的信息；负责人或截止时间没有写明时，分别写「待定」「未明确」，禁止猜测。\n"
                "2. 优先级用 高 / 中 / 低；能判断的依据写进备注，不要凭空抬高级别。\n"
                "3. 合并重复的行动项；有歧义、冲突或缺少负责人的条目，在备注中标记「待确认」。\n"
                "4. 调用 business_write_artifact 将完整清单保存为「行动项清单.md」。\n"
                "5. 最终回答给出简短摘要：共提取多少条、多少条需要确认、主要风险是什么。"
            ),
            acceptance="每条行动项有负责人、截止时间、优先级和来源；未知项明确标记；清单已保存为「行动项清单.md」。",
            requires_approval=True,
        ),
        BusinessStep(
            id="build_followup_table",
            title="生成行动项跟进表",
            prompt=(
                "基于上一步已确认的行动项清单，生成可直接分发的跟进表。\n"
                "1. 调用 business_write_artifact 保存「行动项跟进表.csv」，UTF-8 编码，表头固定为：\n"
                "   序号,行动项,负责人,截止时间,优先级,状态,来源,备注\n"
                "2. 状态列默认填「待开始」；字段内有逗号或换行时按 CSV 规范加双引号转义。\n"
                "3. 同时调用 business_write_artifact 保存一份 Markdown 版「行动项跟进表.md」，内容与 CSV 一致。\n"
                "4. 不得新增未经确认的负责人或截止时间；如果上一步标了「待确认」，在备注中保留。\n"
                "5. 最终回答说明表格行列数、待确认项，以及跟进时最需要先确认的事项。"
            ),
            depends_on=["extract_actions"],
            acceptance="CSV 与 Markdown 跟进表内容一致、列齐全、格式可解析；没有编造负责人或日期。",
        ),
        BusinessStep(
            id="reminder_and_summary",
            title="生成跟进提醒",
            prompt=(
                "基于已确认的行动项和跟进表，生成会议结论摘要与后续跟进提醒。\n"
                "调用 business_write_artifact 保存「跟进提醒.md」，包含：\n"
                "1. 会议一句话摘要；\n"
                "2. 3–5 条最重要的结论或风险；\n"
                "3. 可直接复制到 IM 群里的跟进话术（简洁、按负责人分组，不编造信息）；\n"
                "4. 建议的提醒节奏（例如会前、截止前一天、逾期后），若输入有截止时间则引用它。\n"
                "最终回答给出提醒话术和产物文件名。"
            ),
            depends_on=["build_followup_table"],
            acceptance="提醒文件包含摘要、风险、可直接发送的跟进话术和建议节奏；所有事实可追溯到前序步骤。",
        ),
    ]


def _custom_steps() -> list[BusinessStep]:
    return [
        BusinessStep(
            id="execute",
            title="执行并交付",
            prompt=(
                "根据任务目标、补充材料和验收标准完成这项业务任务。\n"
                "1. 先厘清目标与约束，再产出最终结果；不要把过程性猜测当成事实，不确定时明确标注。\n"
                "2. 如果任务是分析、整理或报告，先调用 business_write_artifact 将完整交付物保存为「业务任务结果.md」；"
                "如果需要表格数据，同时保存为「业务任务结果.csv」。\n"
                "3. 最终回答给出核心结论、产物文件名，以及仍需人工确认的事项。"
            ),
            acceptance="交付物完整、可读、符合验收标准；所有关键结论有依据，不确定处已明确标注。",
        )
    ]


def _step_blueprint(step: BusinessStep) -> dict[str, Any]:
    return {
        "id": step.id, "title": step.title, "prompt": step.prompt,
        "depends_on": list(step.depends_on), "acceptance": step.acceptance,
        "requires_approval": bool(step.requires_approval),
        "allowed_tools": list(step.allowed_tools),
    }


def _builtin_templates() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for meta in _TEMPLATES:
        tmpl = copy.deepcopy(meta)
        steps = _meeting_steps("") if tmpl["id"] == MEETING_FOLLOWUP_ID else _custom_steps()
        tmpl["steps"] = [_step_blueprint(s) for s in steps]
        tmpl["steps_count"] = len(tmpl["steps"])
        tmpl["approval_steps"] = sum(1 for s in tmpl["steps"] if s["requires_approval"])
        out.append(tmpl)
    return out


def clean_template(raw: Any, *, existing_id: str = "") -> dict[str, Any]:
    """校验并规范化一个自定义业务模板。内置模板不可覆盖。"""
    if not isinstance(raw, dict):
        raise BusinessError("模板定义必须是对象")
    name = _clean_line(raw.get("name"), 80, "模板名称", required=True)
    summary = _clean_line(raw.get("summary"), MAX_TEMPLATE_SUMMARY, "一句话说明")
    description = _clean_block(raw.get("description"), 4000, "模板描述")
    raw_id = str(existing_id or raw.get("id") or "").strip().lower()
    if existing_id:
        if existing_id in BUILTIN_TEMPLATE_IDS:
            raise BusinessError("内置模板不能修改；请复制为自定义模板后再编辑")
        if not _TEMPLATE_ID_RE.match(existing_id):
            raise BusinessError("模板 id 不合法")
        tid = existing_id
    elif raw_id:
        if raw_id in BUILTIN_TEMPLATE_IDS:
            raise BusinessError("内置模板不能覆盖；请更换模板名称或使用复制")
        if not _TEMPLATE_ID_RE.match(raw_id):
            raise BusinessError("模板 id 不合法")
        tid = raw_id
    else:
        tid = "tpl_" + uuid.uuid4().hex[:10]

    raw_inputs = raw.get("inputs") if isinstance(raw.get("inputs"), list) else []
    if len(raw_inputs) > MAX_TEMPLATE_INPUTS:
        raise BusinessError(f"模板输入字段最多 {MAX_TEMPLATE_INPUTS} 个")
    inputs: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for i, item in enumerate(raw_inputs):
        if not isinstance(item, dict):
            raise BusinessError(f"第 {i + 1} 个输入字段格式不正确")
        key = str(item.get("key") or "").strip().lower()
        if not _INPUT_KEY_RE.match(key):
            raise BusinessError(
                f"第 {i + 1} 个输入字段的键名不合法：需以小写字母开头，仅含小写字母、数字、下划线，最长 40 位")
        if key in seen_keys:
            raise BusinessError(f"输入字段键名重复：{key}")
        seen_keys.add(key)
        label = _clean_line(item.get("label"), 60, f"第 {i + 1} 个输入字段名称", required=True)
        typ = str(item.get("type") or "text").strip().lower()
        if typ not in _INPUT_TYPES:
            raise BusinessError(f"输入字段「{label}」类型不支持：{typ}")
        inputs.append({
            "key": key, "label": label, "type": typ,
            "required": bool(item.get("required", False)),
            "placeholder": _clean_line(item.get("placeholder"), 200, f"输入字段「{label}」占位提示"),
        })

    raw_steps = raw.get("steps") if isinstance(raw.get("steps"), list) else []
    if not raw_steps:
        raise BusinessError("自定义模板至少需要一个步骤")
    if len(raw_steps) > MAX_STEPS:
        raise BusinessError(f"自定义模板最多 {MAX_STEPS} 个步骤")
    steps: list[BusinessStep] = []
    used_ids: set[str] = set()
    for i, item in enumerate(raw_steps):
        if not isinstance(item, dict):
            raise BusinessError(f"第 {i + 1} 个步骤格式不正确")
        step_id = str(item.get("id") or f"st_{i + 1}").strip()
        if step_id in used_ids:
            step_id = f"st_{i + 1}"
            while step_id in used_ids:
                step_id = "st_" + uuid.uuid4().hex[:6]
        used_ids.add(step_id)
        step = BusinessStep(
            id=step_id,
            title=str(item.get("title") or ""),
            prompt=str(item.get("prompt") or ""),
            acceptance=str(item.get("acceptance") or ""),
            depends_on=list(item.get("depends_on") or []) if isinstance(item.get("depends_on"), list) else [],
            requires_approval=bool(item.get("requires_approval", False)),
            allowed_tools=list(item.get("allowed_tools") or []) if isinstance(item.get("allowed_tools"), list) else [],
        )
        step.validate()
        steps.append(step)
    # 复用任务级校验：依赖存在性 / 自依赖 / 循环依赖
    BusinessTask(title=name, template_id="custom", steps=steps).validate()

    return {
        "id": tid,
        "name": name,
        "summary": summary,
        "description": description,
        "builtin": False,
        "inputs": inputs,
        "steps": [_step_blueprint(s) for s in steps],
        "steps_count": len(steps),
        "approval_steps": sum(1 for s in steps if s.requires_approval),
    }


def _custom_templates_from_store(store: Any) -> list[dict[str, Any]]:
    if store is None or not hasattr(store, "list_templates"):
        return []
    out: list[dict[str, Any]] = []
    for raw in store.list_templates():
        try:
            tid = str(raw.get("id") or "")
            if tid in BUILTIN_TEMPLATE_IDS:
                continue
            tmpl = clean_template(raw, existing_id=tid)
            tmpl["created_at"] = str(raw.get("created_at") or "")
            tmpl["updated_at"] = str(raw.get("updated_at") or "")
            out.append(tmpl)
        except BusinessError:
            continue
    return out


def template_list(business_store: Any = None) -> list[dict[str, Any]]:
    """返回内置模板 + 已保存的自定义模板（含完整步骤，供前端管理与复制）。"""
    items = _builtin_templates() + _custom_templates_from_store(business_store)
    return copy.deepcopy(items)


def get_template(template_id: str, business_store: Any = None) -> dict[str, Any] | None:
    key = str(template_id or "").strip()
    for item in _builtin_templates():
        if item["id"] == key:
            return copy.deepcopy(item)
    if business_store is not None and hasattr(business_store, "get_template"):
        raw = business_store.get_template(key)
        if isinstance(raw, dict) and key not in BUILTIN_TEMPLATE_IDS:
            try:
                tmpl = clean_template(raw, existing_id=key)
                tmpl["created_at"] = str(raw.get("created_at") or "")
                tmpl["updated_at"] = str(raw.get("updated_at") or "")
                return copy.deepcopy(tmpl)
            except BusinessError:
                return None
    return None


def validate_template_inputs(template_id: str, inputs: dict[str, Any] | None,
                             business_store: Any = None) -> dict[str, Any]:
    """清理并校验模板输入；编辑已有任务时复用，避免必填材料被清空。"""
    tmpl = get_template(template_id, business_store)
    if tmpl is None:
        raise BusinessError(f"未知业务模板：{template_id}")
    data = clean_inputs(inputs or {})
    for field_spec in tmpl["inputs"]:
        if field_spec.get("required"):
            raw = str(data.get(field_spec["key"], "") or "").strip()
            if not raw:
                raise BusinessError(f"请填写「{field_spec['label']}」")
    return data


def _steps_from_template(tmpl: dict[str, Any]) -> list[BusinessStep]:
    steps: list[BusinessStep] = []
    for raw in tmpl.get("steps") or []:
        if not isinstance(raw, dict):
            continue
        step = BusinessStep(
            id=str(raw.get("id") or ""),
            title=str(raw.get("title") or ""),
            prompt=str(raw.get("prompt") or ""),
            depends_on=list(raw.get("depends_on") or []),
            acceptance=str(raw.get("acceptance") or ""),
            requires_approval=bool(raw.get("requires_approval", False)),
            allowed_tools=list(raw.get("allowed_tools") or []),
        )
        step.validate()
        steps.append(step)
    return steps


def build_task_from_template(
    template_id: str,
    *,
    title: str = "",
    inputs: dict[str, Any] | None = None,
    description: str = "",
    acceptance: str = "",
    project_id: str = "",
    notify_targets: list[str] | None = None,
    notify_on: list[str] | None = None,
    notify_files: bool = True,
    retry_max: int = 0,
    retry_backoff_s: int = 60,
    created_by: str = "user",
    task_id: str = "",
    business_store: Any = None,
) -> BusinessTask:
    tmpl = get_template(template_id, business_store)
    if tmpl is None:
        raise BusinessError(f"未知业务模板：{template_id}")
    data = validate_template_inputs(template_id, inputs, business_store)
    is_builtin = template_id in BUILTIN_TEMPLATE_IDS
    if template_id == MEETING_FOLLOWUP_ID:
        steps = _meeting_steps(title)
        meeting_title = str(data.get("meeting_title") or "").strip()
        final_title = _clean_line(title or meeting_title or "会议纪要跟进", 120, "任务标题", required=True)
        final_description = _clean_block(
            description or "从会议纪要提取行动项，人工确认后生成跟进表与提醒。", 4000, "任务说明")
    elif template_id == CUSTOM_ID:
        steps = _custom_steps()
        goal = str(data.get("goal") or "").strip()
        final_title = _clean_line(title or (goal[:36] if goal else "自定义业务任务"), 120, "任务标题", required=True)
        final_description = _clean_block(description or goal, 4000, "任务说明")
        if not acceptance and str(data.get("acceptance") or "").strip():
            acceptance = str(data["acceptance"])
    else:
        steps = _steps_from_template(tmpl)
        first_input = next((str(v).strip() for v in data.values() if str(v).strip()), "")
        title_fallback = first_input.splitlines()[0][:36] if first_input else tmpl["name"]
        final_title = _clean_line(title or title_fallback, 120, "任务标题", required=True)
        final_description = _clean_block(
            description or str(data.get("goal") or data.get("context") or first_input or tmpl.get("description") or tmpl["name"]),
            4000, "任务说明")
        if not acceptance and str(data.get("acceptance") or "").strip():
            acceptance = str(data["acceptance"])
    default_acceptance = (
        "所有步骤按验收标准完成并产出文件。" if template_id == MEETING_FOLLOWUP_ID
        else ("按模板步骤与验收标准完整交付。" if not is_builtin else "")
    )
    task = BusinessTask(
        title=final_title or tmpl["name"],
        template_id=template_id,
        template_name=tmpl["name"],
        description=final_description,
        inputs=data,
        acceptance=_clean_block(acceptance or default_acceptance, 4000, "验收标准"),
        steps=steps,
        project_id=project_id,
        notify_targets=list(notify_targets or []),
        notify_on=list(notify_on if notify_on is not None else ["completed", "waiting_approval", "failed"]),
        notify_files=notify_files,
        retry_max=retry_max,
        retry_backoff_s=retry_backoff_s,
        created_by=created_by,
    )
    if task_id:
        task.id = task_id
    task.validate()
    return task