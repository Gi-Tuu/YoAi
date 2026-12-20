"""业务任务模型：输入材料、步骤依赖、验收标准、人工确认、产物与运行记录。

纯数据与校验，不做 I/O。设计目标是让智能体不只会聊天，而是能把一条业务链
从输入稳定推进到可验收的交付物。
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from typing import Any

BUSINESS_SESSION_NAME = "💼 业务任务"

TASK_STATUSES = (
    "draft", "queued", "running", "waiting_approval", "completed", "failed", "cancelled",
)
TERMINAL_STATUSES = ("completed", "failed", "cancelled")
ACTIVE_STATUSES = ("queued", "running", "waiting_approval")
STEP_STATUSES = ("pending", "running", "waiting_approval", "completed", "failed", "skipped")
NOTIFY_ON_VALUES = ("completed", "waiting_approval", "failed")
DEFAULT_NOTIFY_ON = ("completed", "waiting_approval", "failed")
NOTIFY_PLATFORMS = ("telegram", "feishu", "dingtalk", "wecom", "discord")
TRIGGER_KINDS = ("manual", "im", "schedule", "event")

MAX_TITLE = 120
MAX_DESCRIPTION = 4000
MAX_ACCEPTANCE = 4000
MAX_STEPS = 20
MAX_PROMPT = 20000
MAX_STEP_OUTPUT = 30000
MAX_STEP_LOGS = 80
MAX_ARTIFACTS = 40
MAX_RUNS = 20
MAX_INPUTS_BYTES = 160_000
MAX_ARTIFACT_BYTES = 2 * 1024 * 1024
MAX_ARTIFACTS_PER_RUN = 12

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_task_id() -> str:
    return "bt_" + uuid.uuid4().hex[:10]


def new_step_id() -> str:
    return "st_" + uuid.uuid4().hex[:8]


def new_run_id() -> str:
    return "br_" + uuid.uuid4().hex[:10]


class BusinessError(ValueError):
    """面向用户的业务任务操作错误。"""


def _clean_line(raw: Any, limit: int, label: str, *, required: bool = False) -> str:
    text = " ".join(str(raw or "").split()).strip()
    if required and not text:
        raise BusinessError(f"{label}不能为空")
    if len(text) > limit:
        raise BusinessError(f"{label}不能超过 {limit} 个字符")
    return text


def _clean_block(raw: Any, limit: int, label: str, *, required: bool = False) -> str:
    text = str(raw or "").strip()
    if required and not text:
        raise BusinessError(f"{label}不能为空")
    if len(text) > limit:
        raise BusinessError(f"{label}不能超过 {limit} 个字符")
    return text


def _clean_bool(raw: Any, default: bool = False) -> bool:
    if raw is None:
        return default
    if isinstance(raw, str):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    return bool(raw)


def clean_inputs(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise BusinessError("输入材料必须是键值对象")
    out: dict[str, Any] = {}
    for key, value in list(raw.items())[:40]:
        name = str(key or "").strip()
        if not name or len(name) > 80:
            raise BusinessError("输入字段名不合法（最长 80 字）")
        if isinstance(value, (dict, list)):
            out[name] = value
        elif isinstance(value, bool):
            out[name] = value
        else:
            out[name] = str(value if value is not None else "")
    try:
        encoded = json.dumps(out, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise BusinessError("输入材料无法序列化") from exc
    if len(encoded) > MAX_INPUTS_BYTES:
        raise BusinessError("输入材料过大（最多约 160KB），请精简后再保存")
    return out


def clean_notify_targets(raw: Any) -> list[str]:
    if isinstance(raw, str):
        items = [part for part in re.split(r"[,，\s]+", raw) if part]
    elif isinstance(raw, (list, tuple, set)):
        items = list(raw)
    elif raw is None:
        items = []
    else:
        items = [raw]
    targets: list[str] = []
    for value in items:
        target = str(value or "").strip()
        if not target:
            continue
        if target == "all":
            pass
        else:
            platform, sep, chat_id = target.partition(":")
            if platform not in NOTIFY_PLATFORMS:
                raise BusinessError(f"未知推送平台：{platform}")
            if platform != "telegram" and sep:
                raise BusinessError(f"{platform} 群机器人不需要填写聊天 ID")
            if platform == "telegram" and sep and not chat_id.strip():
                raise BusinessError("Telegram 推送目标缺少聊天 ID")
            if platform == "telegram" and not sep:
                target = "telegram"
        if target not in targets:
            targets.append(target)
    if len(targets) > 20:
        raise BusinessError("推送目标最多 20 个")
    return targets


@dataclass
class BusinessStep:
    id: str = field(default_factory=new_step_id)
    title: str = ""
    prompt: str = ""
    depends_on: list[str] = field(default_factory=list)
    acceptance: str = ""
    requires_approval: bool = False
    allowed_tools: list[str] = field(default_factory=list)
    status: str = "pending"
    output: str = ""
    error: str = ""
    reason_code: str = ""
    logs: list[dict[str, Any]] = field(default_factory=list)
    started_at: str = ""
    finished_at: str = ""
    attempt: int = 0
    approved_at: str = ""
    approved_by: str = ""
    approval_note: str = ""

    def validate(self) -> None:
        if not _ID_RE.match(self.id or ""):
            raise BusinessError("步骤 id 不合法")
        self.title = _clean_line(self.title, 120, "步骤标题", required=True)
        self.prompt = _clean_block(self.prompt, MAX_PROMPT, "步骤指令", required=True)
        self.acceptance = _clean_block(self.acceptance, MAX_ACCEPTANCE, "验收标准")
        if self.status not in STEP_STATUSES:
            raise BusinessError(f"未知步骤状态：{self.status}")
        deps: list[str] = []
        for dep in self.depends_on or []:
            value = str(dep or "").strip()
            if value and value not in deps:
                deps.append(value)
        self.depends_on = deps
        tools: list[str] = []
        for name in self.allowed_tools or []:
            value = str(name or "").strip()
            if value and value not in tools:
                tools.append(value)
        self.allowed_tools = tools[:20]
        self.output = str(self.output or "")[:MAX_STEP_OUTPUT]
        self.error = str(self.error or "")[:500]
        self.reason_code = str(self.reason_code or "")[:80]
        self.logs = [dict(item) for item in (self.logs or []) if isinstance(item, dict)][-MAX_STEP_LOGS:]

    def reset(self, *, keep_approval: bool = False, keep_attempt: bool = False) -> None:
        self.status = "pending"
        self.output = ""
        self.error = ""
        self.reason_code = ""
        self.logs = []
        self.started_at = ""
        self.finished_at = ""
        if not keep_attempt:
            self.attempt = 0
        if not keep_approval:
            self.approved_at = ""
            self.approved_by = ""
            self.approval_note = ""

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "BusinessStep":
        known = {f.name for f in fields(cls)}
        data = {k: v for k, v in raw.items() if k in known}
        step = cls(**data)
        step.validate()
        return step

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class BusinessTask:
    id: str = field(default_factory=new_task_id)
    title: str = ""
    template_id: str = "custom"
    template_name: str = ""
    description: str = ""
    status: str = "draft"
    project_id: str = ""
    inputs: dict[str, Any] = field(default_factory=dict)
    acceptance: str = ""
    steps: list[BusinessStep] = field(default_factory=list)
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    pending_approval: dict[str, Any] | None = None
    approvals: list[dict[str, Any]] = field(default_factory=list)
    trigger: dict[str, Any] = field(default_factory=lambda: {"kind": "manual"})
    notify_targets: list[str] = field(default_factory=list)
    notify_on: list[str] = field(default_factory=lambda: list(DEFAULT_NOTIFY_ON))
    notify_files: bool = True
    retry_max: int = 0
    retry_backoff_s: int = 60
    retry_state: dict[str, Any] = field(default_factory=dict)
    current_step_id: str = ""
    last_run_id: str = ""
    run_count: int = 0
    runs: list[dict[str, Any]] = field(default_factory=list)
    reason_code: str = ""
    last_error: str = ""
    knowledge_id: str = ""
    created_by: str = "user"
    created_at: str = field(default_factory=now_iso)
    updated_at: str = field(default_factory=now_iso)
    started_at: str = ""
    finished_at: str = ""

    def validate(self) -> None:
        if not _ID_RE.match(self.id or ""):
            raise BusinessError("业务任务 id 不合法")
        self.title = _clean_line(self.title, MAX_TITLE, "任务标题", required=True)
        self.template_id = _clean_line(self.template_id or "custom", 48, "模板 id") or "custom"
        self.template_name = _clean_line(self.template_name, 80, "模板名称")
        self.description = _clean_block(self.description, MAX_DESCRIPTION, "任务说明")
        self.acceptance = _clean_block(self.acceptance, MAX_ACCEPTANCE, "验收标准")
        if self.status not in TASK_STATUSES:
            raise BusinessError(f"未知任务状态：{self.status}")
        self.project_id = _clean_line(self.project_id, 64, "项目 ID")
        self.inputs = clean_inputs(self.inputs)
        if not self.steps:
            raise BusinessError("业务任务至少需要一个步骤")
        if len(self.steps) > MAX_STEPS:
            raise BusinessError(f"业务任务最多 {MAX_STEPS} 个步骤")
        seen: set[str] = set()
        for step in self.steps:
            step.validate()
            if step.id in seen:
                raise BusinessError(f"步骤 id 重复：{step.id}")
            seen.add(step.id)
        for step in self.steps:
            for dep in step.depends_on:
                if dep == step.id:
                    raise BusinessError(f"步骤「{step.title}」不能依赖自己")
                if dep not in seen:
                    raise BusinessError(f"步骤「{step.title}」依赖了不存在的步骤 {dep}")
        self._validate_acyclic()
        self.notify_targets = clean_notify_targets(self.notify_targets)
        modes = [str(m).strip() for m in (self.notify_on or []) if str(m).strip()]
        bad = [m for m in modes if m not in NOTIFY_ON_VALUES]
        if bad:
            raise BusinessError(f"未知推送时机：{bad[0]}")
        self.notify_on = [m for m in NOTIFY_ON_VALUES if m in modes]
        self.notify_files = bool(self.notify_files)
        try:
            self.retry_max = max(0, min(5, int(self.retry_max or 0)))
        except (TypeError, ValueError):
            self.retry_max = 0
        try:
            self.retry_backoff_s = max(5, min(3600, int(self.retry_backoff_s or 60)))
        except (TypeError, ValueError):
            self.retry_backoff_s = 60
        raw_retry = self.retry_state if isinstance(self.retry_state, dict) else {}
        clean_retry: dict[str, Any] = {}
        if raw_retry:
            try:
                attempt = max(0, min(10, int(raw_retry.get("attempt") or 0)))
            except (TypeError, ValueError):
                attempt = 0
            next_at = str(raw_retry.get("next_retry_at") or "").strip()[:64]
            if attempt and next_at:
                clean_retry = {
                    "attempt": attempt,
                    "max": max(0, min(5, int(raw_retry.get("max") or self.retry_max))),
                    "next_retry_at": next_at,
                    "delay_s": max(0, min(86400, int(raw_retry.get("delay_s") or 0))),
                    "reason_code": str(raw_retry.get("reason_code") or "")[:80],
                }
        self.retry_state = clean_retry
        from yoai.business.triggers import clean_trigger
        self.trigger = clean_trigger(self.trigger)
        self.last_error = str(self.last_error or "")[:500]
        self.reason_code = str(self.reason_code or "")[:80]
        self.knowledge_id = str(self.knowledge_id or "")[:64]
        self.artifacts = [dict(a) for a in (self.artifacts or []) if isinstance(a, dict)][-MAX_ARTIFACTS:]
        self.runs = [dict(r) for r in (self.runs or []) if isinstance(r, dict)][-MAX_RUNS:]

    def _validate_acyclic(self) -> None:
        state: dict[str, int] = {}
        by_id = {step.id: step for step in self.steps}

        def visit(sid: str, trail: list[str]) -> None:
            mark = state.get(sid, 0)
            if mark == 2:
                return
            if mark == 1:
                cycle = " → ".join(trail + [sid])
                raise BusinessError(f"步骤依赖存在循环：{cycle}")
            state[sid] = 1
            for dep in by_id[sid].depends_on:
                visit(dep, trail + [sid])
            state[sid] = 2

        for step in self.steps:
            visit(step.id, [])

    def next_ready_step(self) -> BusinessStep | None:
        by_id = {step.id: step for step in self.steps}
        for step in self.steps:
            if step.status != "pending":
                continue
            if all(by_id[dep].status == "completed" for dep in step.depends_on):
                return step
        return None

    def pending_step_count(self) -> int:
        return sum(1 for step in self.steps if step.status == "pending")

    def completed_step_count(self) -> int:
        # waiting_approval 的步骤已经产出结果，进度上计为已完成，便于界面展示 1/3
        return sum(1 for step in self.steps if step.status in ("completed", "waiting_approval"))

    def touch(self) -> None:
        self.updated_at = now_iso()

    def trigger_text(self) -> str:
        try:
            from yoai.business.triggers import describe_trigger
            return describe_trigger(self.trigger)
        except Exception:  # noqa: BLE001
            return "手动 / 智能体调用"

    def summary_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "template_id": self.template_id,
            "template_name": self.template_name,
            "description": self.description[:240],
            "status": self.status,
            "project_id": self.project_id,
            "steps_total": len(self.steps),
            "steps_done": self.completed_step_count(),
            "current_step_id": self.current_step_id,
            "pending_approval": self.pending_approval,
            "reason_code": self.reason_code,
            "last_error": self.last_error,
            "artifact_count": len(self.artifacts),
            "notify_targets": list(self.notify_targets),
            "notify_on": list(self.notify_on),
            "trigger": dict(self.trigger),
            "trigger_text": self.trigger_text(),
            "retry_max": self.retry_max,
            "retry_backoff_s": self.retry_backoff_s,
            "retry_state": dict(self.retry_state),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "last_run_id": self.last_run_id,
            "run_count": self.run_count,
            "knowledge_id": self.knowledge_id,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "BusinessTask":
        known = {f.name for f in fields(cls)}
        data = {k: v for k, v in raw.items() if k in known and k != "steps"}
        steps_raw = raw.get("steps") if isinstance(raw.get("steps"), list) else []
        task = cls(steps=[BusinessStep.from_dict(s) for s in steps_raw if isinstance(s, dict)], **data)
        task.validate()
        return task

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "steps": [step.to_dict() for step in self.steps],
        }


def summary_from_dict(raw: dict[str, Any]) -> dict[str, Any]:
    """兼容旧/外部摘要：补齐前端需要的字段。"""
    if not isinstance(raw, dict):
        return {}
    steps = raw.get("steps") if isinstance(raw.get("steps"), list) else []
    return {
        "id": str(raw.get("id") or ""),
        "title": str(raw.get("title") or "未命名任务"),
        "template_id": str(raw.get("template_id") or "custom"),
        "template_name": str(raw.get("template_name") or ""),
        "description": str(raw.get("description") or ""),
        "status": str(raw.get("status") or "draft"),
        "project_id": str(raw.get("project_id") or ""),
        "steps_total": int(raw.get("steps_total") or len(steps)),
        "steps_done": int(raw.get("steps_done") or sum(
            1 for s in steps if isinstance(s, dict) and s.get("status") == "completed")),
        "current_step_id": str(raw.get("current_step_id") or ""),
        "pending_approval": raw.get("pending_approval") if isinstance(raw.get("pending_approval"), dict) else None,
        "reason_code": str(raw.get("reason_code") or ""),
        "last_error": str(raw.get("last_error") or ""),
        "artifact_count": int(raw.get("artifact_count") or len(raw.get("artifacts") or [])),
        "notify_targets": list(raw.get("notify_targets") or []),
        "notify_on": list(raw.get("notify_on") or []),
        "trigger": raw.get("trigger") if isinstance(raw.get("trigger"), dict) else {"kind": "manual"},
        "trigger_text": str(raw.get("trigger_text") or ""),
        "retry_max": int(raw.get("retry_max") or 0),
        "retry_backoff_s": int(raw.get("retry_backoff_s") or 60),
        "retry_state": raw.get("retry_state") if isinstance(raw.get("retry_state"), dict) else {},
        "created_at": str(raw.get("created_at") or ""),
        "updated_at": str(raw.get("updated_at") or ""),
        "started_at": str(raw.get("started_at") or ""),
        "finished_at": str(raw.get("finished_at") or ""),
        "last_run_id": str(raw.get("last_run_id") or ""),
        "run_count": int(raw.get("run_count") or 0),
        "knowledge_id": str(raw.get("knowledge_id") or ""),
    }