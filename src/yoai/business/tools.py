"""智能体可调用的业务任务工具。

权限边界：
- 只读：business_query（action=list/get/templates），可进无人值守白名单；
- 写操作：business_create / business_run / business_approve 需要用户确认，且定时任务永不放行；
- 运行期专用：business_write_artifact 只在业务任务步骤运行期间生效，用来保存交付物。
"""

from __future__ import annotations

import json
from typing import Any

from yoai.business.models import BusinessError
from yoai.business.templates import build_task_from_template, template_list


def _short_json(data: Any, limit: int = 12000) -> str:
    text = json.dumps(data, ensure_ascii=False, indent=2)
    if len(text) > limit:
        return text[:limit] + "\n…（已截断）"
    return text


def business_tool_functions(host: Any) -> dict[str, Any]:
    def business_list(status: str = "", limit: int = 20) -> str:
        """列出业务任务（只读）。可按状态过滤：draft/queued/running/waiting_approval/completed/failed/cancelled。返回 id、标题、状态、进度与失败原因。"""
        wanted = str(status or "").strip()
        try:
            count = max(1, min(50, int(limit or 20)))
        except (TypeError, ValueError):
            count = 20
        tasks = host.store.list()
        if wanted:
            tasks = [t for t in tasks if t.status == wanted]
        rows = []
        for task in tasks[:count]:
            rows.append({
                "id": task.id, "title": task.title, "status": task.status,
                "template_name": task.template_name,
                "progress": f"{task.completed_step_count()}/{len(task.steps)}",
                "current_step_id": task.current_step_id,
                "pending_approval": (task.pending_approval or {}).get("step_id", "") if task.pending_approval else "",
                "reason_code": task.reason_code, "last_error": task.last_error,
                "artifact_count": len(task.artifacts),
                "trigger_text": task.trigger_text(),
                "retry_state": dict(task.retry_state),
                "updated_at": task.updated_at,
            })
        return _short_json({"total": len(tasks), "tasks": rows})

    def business_get(task_id: str) -> str:
        """读取一个业务任务的详情（只读）：步骤状态、每步输出摘要、待确认事项、产物列表和最近错误。"""
        task = host.store.get(str(task_id or "").strip())
        if task is None:
            return f"找不到业务任务：{task_id}"
        data = {
            "id": task.id, "title": task.title, "status": task.status,
            "template_id": task.template_id, "template_name": task.template_name,
            "description": task.description, "acceptance": task.acceptance,
            "progress": f"{task.completed_step_count()}/{len(task.steps)}",
            "pending_approval": task.pending_approval,
            "reason_code": task.reason_code, "last_error": task.last_error,
            "notify_targets": task.notify_targets, "notify_on": task.notify_on,
            "trigger": dict(task.trigger), "trigger_text": task.trigger_text(),
            "retry_max": task.retry_max, "retry_backoff_s": task.retry_backoff_s,
            "retry_state": dict(task.retry_state),
            "recent_runs": [
                {"trigger": r.get("trigger"), "trigger_label": r.get("trigger_label"),
                 "state": r.get("state"), "started_at": r.get("started_at"),
                 "reason_code": r.get("reason_code")}
                for r in task.runs[-5:]
            ],
            "steps": [
                {
                    "id": step.id, "title": step.title, "status": step.status,
                    "depends_on": step.depends_on, "requires_approval": step.requires_approval,
                    "attempt": step.attempt, "error": step.error,
                    "reason_code": step.reason_code,
                    "output_excerpt": step.output[:1200] + ("…" if len(step.output) > 1200 else ""),
                }
                for step in task.steps
            ],
            "artifacts": [
                {"name": a.get("name"), "action": a.get("action"), "size": a.get("size")}
                for a in task.artifacts
            ],
            "knowledge_id": task.knowledge_id,
        }
        return _short_json(data, 16000)

    def business_templates() -> str:
        """列出可用的业务任务模板与每个模板需要填写的输入字段（只读）。"""
        out = []
        for tmpl in template_list(host.store):
            out.append({
                "id": tmpl["id"], "name": tmpl["name"], "summary": tmpl["summary"],
                "builtin": bool(tmpl.get("builtin", False)),
                "steps_count": tmpl["steps_count"], "approval_steps": tmpl["approval_steps"],
                "inputs": [
                    {"key": i["key"], "label": i["label"], "type": i["type"],
                     "required": bool(i.get("required"))}
                    for i in tmpl["inputs"]
                ],
            })
        return _short_json(out)

    def business_query(action: str = "list", task_id: str = "", status: str = "",
                       limit: int = 20) -> str:
        """查询业务任务（只读统一入口）。action=list 列出任务（可按状态过滤：
        draft/queued/running/waiting_approval/completed/failed/cancelled，limit 默认 20）；
        action=get 读取 task_id 的详情（步骤状态/输出摘要/待确认/产物/错误）；
        action=templates 列出可用模板与需要填写的输入字段。"""
        act = str(action or "list").strip().lower()
        if act == "list":
            return business_list(status=status, limit=limit)
        if act == "get":
            return business_get(task_id)
        if act == "templates":
            return business_templates()
        return f"action 只能是 list / get / templates（收到：{action}）"

    def business_create(template_id: str, title: str = "", inputs_json: str = "{}",
                        description: str = "", notify_targets: str = "",
                        retry_max: int = 0, retry_backoff_s: int = 60) -> str:
        """创建业务任务（草稿）。template_id 用 business_query(action='templates') 查到的 id（内置或自定义）；inputs_json 是 JSON 对象字符串，填模板要求的输入（如会议纪要的 transcript）；notify_targets 为逗号分隔的 IM 目标（如 feishu,telegram:123）；retry_max 失败自动重试次数（0-5），retry_backoff_s 重试退避基数秒（5-3600）。"""
        try:
            raw_inputs = json.loads(inputs_json or "{}")
            if not isinstance(raw_inputs, dict):
                return "创建失败：inputs_json 必须是 JSON 对象。"
            targets = [x for x in str(notify_targets or "").replace("，", ",").split(",") if x.strip()]
            task = build_task_from_template(
                str(template_id or "custom").strip(),
                title=str(title or ""), inputs=raw_inputs,
                description=str(description or ""), notify_targets=targets,
                retry_max=retry_max, retry_backoff_s=retry_backoff_s,
                created_by="agent", business_store=host.store,
            )
            host.store.save(task)
            host._schedule_state_push(task)
            return f"已创建业务任务「{task.title}」（id={task.id}，状态=draft）。可以调用 business_run 开始执行。"
        except BusinessError as exc:
            return f"创建失败：{exc}"
        except Exception as exc:  # noqa: BLE001
            return f"创建失败：{type(exc).__name__}: {exc}"

    def business_run(task_id: str, resume: bool = False) -> str:
        """把业务任务加入执行队列。resume=true 用于失败/取消后从已完成步骤之后继续；首次运行用 false。"""
        try:
            return host.enqueue(str(task_id or "").strip(), resume=bool(resume), trigger="agent")
        except BusinessError as exc:
            return f"无法运行：{exc}"

    def business_approve(task_id: str, step_id: str = "", approved: bool = True,
                         note: str = "") -> str:
        """处理业务任务的人工确认节点。approved=true 继续下一步；false 驳回并停止任务；note 填确认或驳回原因。"""
        try:
            return host.approve(
                str(task_id or "").strip(), str(step_id or "").strip(),
                bool(approved), str(note or ""), by="智能体对话",
            )
        except BusinessError as exc:
            return f"无法确认：{exc}"

    def business_write_artifact(name: str, content: str) -> str:
        """业务任务运行期间保存交付物到任务产物目录。name 只写文件名（如「行动项清单.md」），content 为完整文件内容。"""
        return host.write_artifact(str(name or "artifact.md"), str(content or ""))

    return {
        "business_query": business_query,
        "business_create": business_create,
        "business_run": business_run,
        "business_approve": business_approve,
        "business_write_artifact": business_write_artifact,
    }


def business_tool_specs(host: Any) -> list[Any]:
    from yai_core import build_spec
    return [build_spec(fn) for fn in business_tool_functions(host).values()]