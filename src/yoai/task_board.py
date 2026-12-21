"""任务工作台：当前任务的轻量计划与进度（跨轮、跨上下文压缩保留）。

和长期 ``GoalManager`` 的分工：
- Goal 是跨天/跨会话的长期目标，需要用户确认和进度追踪；
- 任务工作台只服务**当前会话里正在做的任务**：目标、步骤状态、备注。
  每一步执行后更新状态，模型在后续轮次（尤其上下文被压缩后）还能看到
  "做到哪了、哪一步失败/阻塞"，减少长任务跑偏。

存储按 ``session_id`` 隔离（来自 ``agent.change_context``），默认 24 小时过期；
步骤全部完成后不再自动注入，模型仍可显式 ``get_task_plan`` 查看。
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from yoai.shared_state import SharedJsonFile, synced

_MAX_STEPS = 20
_MAX_STEP_CHARS = 300
_MAX_GOAL_CHARS = 500
_MAX_NOTES_CHARS = 1000
_DEFAULT_TTL_HOURS = 24.0

_STATUSES = ("pending", "doing", "done", "blocked")
_STATUS_ALIASES = {
    "pending": "pending", "todo": "pending", "待开始": "pending", "未开始": "pending",
    "doing": "doing", "in_progress": "doing", "active": "doing",
    "进行中": "doing", "在做": "doing",
    "done": "done", "completed": "done", "complete": "done",
    "完成": "done", "已完成": "done",
    "blocked": "blocked", "block": "blocked", "阻塞": "blocked", "卡住": "blocked",
}
_STATUS_MARKS = {"pending": "[ ]", "doing": "[~]", "done": "[x]", "blocked": "[!]"}
_STATUS_LABELS = {"pending": "待开始", "doing": "进行中", "done": "已完成", "blocked": "阻塞"}


def task_board_enabled() -> bool:
    return os.environ.get("YOAI_TASK_BOARD", "1").strip().lower() not in (
        "0", "off", "false", "no")


def _ttl_hours() -> float:
    raw = os.environ.get("YOAI_TASK_BOARD_TTL_H", str(_DEFAULT_TTL_HOURS)).strip()
    try:
        value = float(raw)
    except ValueError:
        return _DEFAULT_TTL_HOURS
    return value if value > 0 else _DEFAULT_TTL_HOURS


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_time(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value


def _normalize_status(value: Any) -> str | None:
    raw = str(value or "").strip().lower()
    if raw in _STATUS_ALIASES:
        return _STATUS_ALIASES[raw]
    return _STATUS_ALIASES.get(str(value or "").strip())


def render_board(board: dict[str, Any]) -> str:
    """把工作台渲染成给模型看的紧凑文本。"""
    goal = str(board.get("goal") or "").strip() or "（未填写）"
    steps = board.get("steps") if isinstance(board.get("steps"), list) else []
    done = sum(1 for s in steps if isinstance(s, dict) and s.get("status") == "done")
    lines = [
        "【任务工作台（当前任务进度，跨上下文压缩保留；与当前请求无关可忽略）】",
        f"目标：{goal}",
    ]
    if steps:
        lines.append(f"进度：{done}/{len(steps)} 完成")
        for i, step in enumerate(steps, 1):
            if not isinstance(step, dict):
                continue
            status = str(step.get("status") or "pending")
            mark = _STATUS_MARKS.get(status, "[ ]")
            text = str(step.get("text") or "").strip()
            suffix = f"（{_STATUS_LABELS.get(status, status)}）" if status != "pending" else ""
            lines.append(f"{mark} {i}. {text}{suffix}")
            note = str(step.get("note") or "").strip()
            if note:
                lines.append(f"   备注：{note}")
    else:
        lines.append("步骤：尚未拆分")
    notes = str(board.get("notes") or "").strip()
    if notes:
        lines.append(f"备注：{notes}")
    lines.append("维护：新计划/改步骤用 task_plan_update(action='set')；推进或失败用 task_plan_update(action='update')。")
    return "\n".join(lines)


class TaskBoardStore(SharedJsonFile):
    """按 session 保存任务工作台。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._boards: dict[str, dict[str, Any]] = {}
        self._init_shared()

    def _reset_state(self) -> None:
        self._boards = {}

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            backup = self.path.with_suffix(self.path.suffix + ".corrupt")
            try:
                self.path.replace(backup)
            except OSError:
                pass
            return
        if isinstance(raw, dict):
            self._boards = {
                str(k): v for k, v in raw.items() if isinstance(v, dict)
            }

    def _save(self) -> None:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=".yoai-board-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self._boards, fh, ensure_ascii=False, indent=2, sort_keys=True)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        self._mark_saved()

    @staticmethod
    def _key(session_id: Any) -> str:
        return str(session_id or "").strip() or "default"

    @staticmethod
    def _expired(board: dict[str, Any]) -> bool:
        updated = _parse_time(board.get("updated_at"))
        if updated is None:
            return False
        return _now() - updated > timedelta(hours=_ttl_hours())

    def _active(self, key: str) -> dict[str, Any] | None:
        board = self._boards.get(key)
        if not isinstance(board, dict):
            return None
        if self._expired(board):
            self._boards.pop(key, None)
            self._save()
            return None
        return board

    @synced
    def get(self, session_id: str) -> dict[str, Any] | None:
        board = self._active(self._key(session_id))
        return dict(board) if board is not None else None

    @synced
    def set_plan(
        self, session_id: str, goal: str = "", steps: list[str] | None = None,
        notes: str = "",
    ) -> dict[str, Any]:
        key = self._key(session_id)
        previous = self._active(key)
        prev_status: dict[str, dict[str, Any]] = {}
        if previous is not None:
            for step in previous.get("steps") or []:
                if isinstance(step, dict) and step.get("text"):
                    prev_status[str(step["text"])] = step
        clean_goal = str(goal or "").strip()[:_MAX_GOAL_CHARS]
        clean_steps: list[dict[str, Any]] = []
        for raw in list(steps or [])[:_MAX_STEPS]:
            text = str(raw or "").strip()[:_MAX_STEP_CHARS]
            if not text:
                continue
            old = prev_status.get(text)
            clean_steps.append({
                "text": text,
                "status": str((old or {}).get("status") or "pending"),
                "note": str((old or {}).get("note") or ""),
            })
        raw_notes = str(notes or "").strip()
        if not clean_goal and not clean_steps and not raw_notes:
            existed = self._boards.pop(key, None) is not None
            if existed:
                self._save()
            return {}
        clean_notes = raw_notes[:_MAX_NOTES_CHARS]
        if not clean_notes and previous is not None:
            clean_notes = str(previous.get("notes") or "")[:_MAX_NOTES_CHARS]
        now = _now().isoformat()
        board = {
            "goal": clean_goal,
            "steps": clean_steps,
            "notes": clean_notes,
            "created_at": (previous or {}).get("created_at") or now,
            "updated_at": now,
        }
        self._boards[key] = board
        self._save()
        return dict(board)

    @synced
    def update_step(
        self, session_id: str, step: int, status: str = "done", note: str = "",
    ) -> tuple[bool, str, dict[str, Any] | None]:
        board = self._active(self._key(session_id))
        if board is None:
            return False, "当前没有任务工作台；请先用 task_plan_update(action='set') 建立计划。", None
        steps = board.get("steps") if isinstance(board.get("steps"), list) else []
        try:
            index = int(step)
        except (TypeError, ValueError):
            return False, "step 必须是步骤编号（从 1 开始）。", dict(board)
        if index < 1 or index > len(steps):
            return False, (
                f"步骤编号超出范围：当前共 {len(steps)} 步，请传 1-{len(steps)}。"
                if steps else "当前计划还没有步骤；请先用 task_plan_update(action='set') 添加步骤。"
            ), dict(board)
        normalized = _normalize_status(status)
        if normalized is None:
            return False, (
                f"未知状态 {status!r}；可用：pending / doing / done / blocked"
                "（也认 待开始 / 进行中 / 完成 / 阻塞）。"), dict(board)
        item = steps[index - 1]
        if not isinstance(item, dict):
            item = {"text": str(item), "status": normalized, "note": str(note or "")[:200]}
            steps[index - 1] = item
        else:
            item["status"] = normalized
            if note:
                item["note"] = str(note)[:200]
        board["updated_at"] = _now().isoformat()
        self._boards[self._key(session_id)] = board
        self._save()
        return True, f"已更新第 {index} 步为「{_STATUS_LABELS[normalized]}」。", dict(board)

    @synced
    def clear(self, session_id: str) -> bool:
        key = self._key(session_id)
        existed = self._boards.pop(key, None) is not None
        if existed:
            self._save()
        return existed

    def context_block(self, session_id: str) -> str:
        """给模型看的工作台注入块；没有未完成内容时返回空串。"""
        board = self.get(session_id)
        if board is None:
            return ""
        steps = board.get("steps") if isinstance(board.get("steps"), list) else []
        if steps and all(isinstance(s, dict) and s.get("status") == "done" for s in steps):
            return ""
        return render_board(board)


def task_board_tool_specs(agent_getter: Any) -> list[Any]:
    """两个工具：task_plan_update（action=set/update）/ get_task_plan。"""
    from yai_core import build_spec

    def _store_and_session() -> tuple[TaskBoardStore, str]:
        agent = agent_getter()
        store = agent.task_board
        ctx = getattr(agent, "change_context", None) or {}
        return store, str(ctx.get("session_id") or "default")

    def set_task_plan(goal: str = "", steps: list[str] | None = None, notes: str = "") -> str:
        """为当前任务建立或重写工作台：目标、步骤清单、备注（跨上下文压缩保留）。

        适合多步任务开始前先拆解；执行中用 task_plan_update(action='update') 推进状态。
        重写时同名步骤保留原状态；全部留空可清空工作台。
        不要用它记录长期目标（那用 create_goal）。
        """
        store, sid = _store_and_session()
        board = store.set_plan(sid, goal=goal, steps=steps or [], notes=notes)
        if not board:
            return "已清空任务工作台。"
        return "已保存任务工作台：\n" + render_board(board)

    def update_task_step(step: int, status: str = "done", note: str = "") -> str:
        """更新任务工作台某一步的状态：step 为编号（从 1 开始），
        status 可用 pending/doing/done/blocked（也认 待开始/进行中/完成/阻塞），
        note 可写失败原因、阻塞点或产出摘要。"""
        store, sid = _store_and_session()
        ok, message, board = store.update_step(sid, step, status=status, note=note)
        if not ok:
            return message
        return message + "\n" + render_board(board) if board else message

    def task_plan_update(action: str = "set", goal: str = "", steps: list[str] | None = None,
                         notes: str = "", step: int = 0, status: str = "done",
                         note: str = "") -> str:
        """更新当前会话的任务工作台。action=set 建立或重写计划（goal、steps、notes；
        同名步骤保留原状态；全部留空可清空工作台；不要用它记录长期目标，那用 create_goal）；
        action=update 更新某一步（step 为编号从 1 开始，status 可用 pending/doing/done/blocked
        或 待开始/进行中/完成/阻塞，note 写失败原因、阻塞点或产出摘要）。"""
        act = str(action or "set").strip().lower()
        if act in ("set", "plan", "replace"):
            return set_task_plan(goal=goal, steps=steps, notes=notes)
        if act in ("update", "step"):
            return update_task_step(step=step, status=status, note=note)
        return f"action 只能是 set 或 update（收到：{action}）"

    def get_task_plan() -> str:
        """查看当前会话的任务工作台（目标、各步骤状态与备注）。"""
        store, sid = _store_and_session()
        board = store.get(sid)
        if board is None:
            return "当前没有任务工作台。"
        return render_board(board)

    return [build_spec(task_plan_update), build_spec(get_task_plan)]