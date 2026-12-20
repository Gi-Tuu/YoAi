"""内置业务任务模板：首批提供「会议纪要跟进」样板链与自定义任务。

模板只描述业务步骤和验收标准，不绑定任何外部项目或第三方服务；
执行全部复用 YoAi 自己的智能体、知识库、产物目录和 IM 通道。
"""

from __future__ import annotations

import copy
from typing import Any

from yoai.business.models import (
    BusinessError,
    BusinessStep,
    BusinessTask,
    clean_inputs,
    _clean_block,
    _clean_line,
)

MEETING_FOLLOWUP_ID = "meeting_followup"
CUSTOM_ID = "custom"

_TEMPLATES: list[dict[str, Any]] = [
    {
        "id": MEETING_FOLLOWUP_ID,
        "name": "会议纪要跟进",
        "summary": "会议纪要 → 提取行动项 → 人工确认 → 生成跟进表 → 跟进提醒",
        "description": "把会议纪要转成可执行的行动项清单、跟进表和提醒话术；行动项先经人工确认，再进入后续交付。",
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


def template_list() -> list[dict[str, Any]]:
    return copy.deepcopy(_TEMPLATES)


def get_template(template_id: str) -> dict[str, Any] | None:
    key = str(template_id or "").strip()
    for item in _TEMPLATES:
        if item["id"] == key:
            return copy.deepcopy(item)
    return None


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


def validate_template_inputs(template_id: str, inputs: dict[str, Any] | None) -> dict[str, Any]:
    """清理并校验模板输入；编辑已有任务时复用，避免必填材料被清空。"""
    tmpl = get_template(template_id)
    if tmpl is None:
        raise BusinessError(f"未知业务模板：{template_id}")
    data = clean_inputs(inputs or {})
    for field_spec in tmpl["inputs"]:
        if field_spec.get("required"):
            raw = str(data.get(field_spec["key"], "") or "").strip()
            if not raw:
                raise BusinessError(f"请填写「{field_spec['label']}」")
    return data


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
    created_by: str = "user",
    task_id: str = "",
) -> BusinessTask:
    tmpl = get_template(template_id)
    if tmpl is None:
        raise BusinessError(f"未知业务模板：{template_id}")
    data = validate_template_inputs(template_id, inputs)
    if template_id == MEETING_FOLLOWUP_ID:
        steps = _meeting_steps(title)
        meeting_title = str(data.get("meeting_title") or "").strip()
        final_title = _clean_line(title or meeting_title or "会议纪要跟进", 120, "任务标题", required=True)
        final_description = _clean_block(
            description or f"从会议纪要提取行动项，人工确认后生成跟进表与提醒。", 4000, "任务说明")
    else:
        steps = _custom_steps()
        goal = str(data.get("goal") or "").strip()
        final_title = _clean_line(title or (goal[:36] if goal else "自定义业务任务"), 120, "任务标题", required=True)
        final_description = _clean_block(description or goal, 4000, "任务说明")
        if not acceptance and str(data.get("acceptance") or "").strip():
            acceptance = str(data["acceptance"])
    task = BusinessTask(
        title=final_title or tmpl["name"],
        template_id=template_id,
        template_name=tmpl["name"],
        description=final_description,
        inputs=data,
        acceptance=_clean_block(acceptance or ("所有步骤按验收标准完成并产出文件。" if template_id == MEETING_FOLLOWUP_ID else ""), 4000, "验收标准"),
        steps=steps,
        project_id=project_id,
        notify_targets=list(notify_targets or []),
        notify_on=list(notify_on if notify_on is not None else ["completed", "waiting_approval", "failed"]),
        notify_files=notify_files,
        created_by=created_by,
    )
    if task_id:
        task.id = task_id
    task.validate()
    return task