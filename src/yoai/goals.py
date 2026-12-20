"""YoAi Goal Manager — 跨会话长期目标与进度的持久化存储。

定位：计划书 §3.2 Goal Manager 模块的最小实现。
- 一个目标有 id / title / status / steps / 时间戳。
- status ∈ pending | active | done | cancelled。
- 与 Core 的 Planner 解耦：Core 规划"单次任务怎么执行"，这里管"跨会话要达成什么"。
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from yoai.shared_state import SharedJsonFile, synced

def _stations(goal):
    return goal.get("station_ids") or ["old-" + str(i) for i in range(len(goal.get("steps", [])))]


def _route_snapshot(g, name, reason, at):
    return dict(name=name, reason=reason, at=at, steps=list(g["steps"]), ids=_stations(g),
                checked=list(g.get("checked", [False] * len(g["steps"]))), due=g.get("due", ""))


def _branch(g, request, now):
    """Only replace the unfinished suffix. The server owns identity, history and geometry."""
    if not isinstance(request, dict) or g["status"] not in ("pending", "active"):
        raise ValueError("只能为未结束的目标改道")
    name = str(request.get("name") or "").strip()[:64]
    reason = str(request.get("reason") or "").strip()[:600]
    labels = request.get("steps")
    lane = request.get("lane")
    if not name or not isinstance(labels, list) or len(labels) > 100 or lane not in (-2, -1, 1, 2):
        raise ValueError("请检查路线名称、方向和阶段数量")
    if not all(isinstance(x, str) and 0 < len(x.strip()) <= 240 for x in labels):
        raise ValueError("请填写每个阶段，单项不超过 240 字")
    old = _route_snapshot(g, "", "", now)
    done = [(sid, text) for sid, text, flag in zip(old["ids"], old["steps"], old["checked"]) if flag]
    reserved = {sid for sid, _ in done}
    versions = list(g.get("routes", []))
    if not versions:
        versions.append(_route_snapshot(g, "初始路线", "", g.get("created_at", now)))
    else:
        current = versions[-1]
        versions[-1] = {**current, **_route_snapshot(g, current["name"], current["reason"], current["at"])}
    candidates = {}
    for entry in reversed(versions):
        for sid, text in zip(entry["ids"], entry["steps"]):
            if sid not in reserved and sid not in candidates:
                candidates[sid] = text
    future = []
    for text in labels:
        text = text.strip()
        sid = next((k for k, v in candidates.items() if v == text), None)
        if sid:
            del candidates[sid]
        future.append((sid or uuid.uuid4().hex, text))
    n = len(done)
    marks = _route_marks(g)[:n + 1]
    goal = {**g, "steps":[text for _, text in done + future],
            "station_ids":[sid for sid, _ in done + future],
            "checked":[True] * n + [False] * len(future), "updated_at":now,
            "due":str(request.get("due", g.get("due", "")) or ""),
            "paused":False, "route_marks":marks}
    if goal["due"]:
        from datetime import date
        date.fromisoformat(goal["due"])
    versions.append(dict(_route_snapshot(goal, name, reason, now), fork=marks[-1], lane=lane))
    goal["routes"] = versions
    return goal


def _route_marks(goal):
    count = len(goal["steps"]) + 1
    fixed = goal.get("route_marks", [0])[:count]
    remaining = count + 1 - len(fixed)
    return fixed + [fixed[-1] + (1-fixed[-1])*i/remaining for i in range(1, remaining+1)]


async def propose_routes(model, goal, prompt, drafts):
    """Single text-only request. No tools, journal excerpts or writes."""
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 1200:
        raise ValueError("请用 1200 字以内描述新的要求")
    context = {key:goal.get(key) for key in ("title", "steps", "checked", "due")}
    context["成果数量"] = sum(bool(e.get("file")) for e in goal.get("journey", []))
    context["候选方案"] = drafts
    context["要求"] = prompt
    payload = json.dumps(context, ensure_ascii=False)
    if len(payload) > 24000:
        raise ValueError("计划内容过长，请精简候选阶段")
    messages = [{"role":"system", "content":(
        "你是目标规划助手。参考目标、已完成阶段与用户新约束，给出两到三个差异明确的中文后续方案。"
        "只列未完成的阶段，能沿用的保持原名。不执行任何任务。只输出 JSON 数组，每个对象格式为"
        '{"name":"名称","steps":["一步"],"risk":"风险和取舍","estimate":"预计耗时、每天投入及依据"}。'
        "没有依据的估算写未知。每个方案最多 30 步。")},
        {"role":"user", "content":payload}]
    try:
        result = await model.achat(messages, tools=None, tier="standard")
    except Exception as exc:
        raise RuntimeError("规划模型不可用") from exc
    raw = str(getattr(result, "content", "") or "").strip()
    try:
        options = json.loads(raw[raw.index("["):raw.rindex("]")+1])
    except ValueError:
        raise ValueError("模型未返回可用路线，可手动编辑候选或重新生成") from None
    clean = []
    for option in options:
        if not isinstance(option, dict):
            continue
        steps = option.get("steps")
        if not (isinstance(steps, list) and 0 < len(steps) <= 30 and
                all(isinstance(x, str) and 0 < len(x.strip()) <= 240 for x in steps)):
            continue
        item = {key:str(option.get(key) or "未知")[:240] for key in ("name","risk","estimate")}
        clean.append(dict(item, name=item["name"][:64], steps=[x.strip() for x in steps]))
    if len(clean) < 2:
        raise ValueError("可用方案不足两条，原草稿仍在，请调整要求或手动改道")
    return clean[:3]


def _expedition(before, command, now):
    from copy import deepcopy
    if not isinstance(command, dict) or before["status"] not in ("pending", "active"):
        raise ValueError("请先恢复目标")
    action = command.get("action")
    if before.get("paused") and action != "retire":
        raise ValueError("请先结束休整")
    ids = _stations(before)
    flags = list(before.get("checked", [False] * len(ids)))
    team = deepcopy(before.get("team"))
    goal = dict(before, updated_at=now, station_ids=ids, checked=flags, status="active")
    if action == "start":
        if team or False not in flags:
            raise ValueError("请先添加一个未完成的汇合阶段")
        branches = command.get("branches")
        if not isinstance(branches, list) or not 2 <= len(branches) <= 4:
            raise ValueError("请选择两至四条路线")
        lanes = []
        for raw in branches:
            if not isinstance(raw, dict):
                raise ValueError("无效支线")
            name = str(raw.get("name") or "").strip()
            tasks = raw.get("tasks")
            if not name or len(name) > 50 or any(b["name"] == name for b in lanes):
                raise ValueError("路线名称需填写且不能重复")
            if not isinstance(tasks, list) or not 1 <= len(tasks) <= 20 or not all(
                    isinstance(x, str) and 0 < len(x.strip()) <= 160 for x in tasks):
                raise ValueError("每条路线填写 1 至 20 步，每步最多 160 字")
            lanes.append(dict(name=name, tasks=[x.strip() for x in tasks],
                              required=raw.get("required") is not False, done=[False]*len(tasks)))
        if not any(b["required"] for b in lanes):
            raise ValueError("至少保留一条必经路线")
        i = flags.index(False)
        marks = _route_marks(before)
        team = dict(id=uuid.uuid4().hex, station=ids[i], label=before["steps"][i],
                    start=marks[sum(flags)], end=marks[sum(flags)+1], branches=lanes, at=now)
        caption = "分队出发 · " + team["label"]
    elif not team or team["id"] != command.get("id"):
        raise ValueError("分队已变化，请刷新")
    elif action == "toggle":
        i, j = command.get("lane"), command.get("step")
        if not (type(i) is int and 0 <= i < len(team["branches"]) and
                type(j) is int and 0 <= j < len(team["branches"][i]["tasks"])):
            raise ValueError("步骤不存在")
        branch = team["branches"][i]
        branch["done"][j] = not branch["done"][j]
        caption = branch["name"] + (" · 完成 " if branch["done"][j] else " · 重开 ") + branch["tasks"][j]
    elif action in ("join", "retire"):
        if action == "join":
            if any(b["required"] and not all(b["done"]) for b in team["branches"]):
                raise ValueError("仍有必经路线未抵达")
            flags[ids.index(team["station"])] = True
        goal["expeditions"] = [*before.get("expeditions", []), dict(team, outcome=action, ended=now)]
        caption = ("全队汇合 · " if action == "join" else "收队 · ") + team["label"]
        team = None
    else:
        raise ValueError("未知分队操作")
    goal["team"] = team
    _journal(goal, before, caption=caption)
    return goal


def _frame(goal, caption):
    return dict(at=goal["updated_at"], caption=caption, steps=goal["steps"], ids=_stations(goal),
                checked=goal.get("checked", []), status=goal["status"], paused=goal.get("paused", False),
                marks=goal.get("route_marks", [0]), version=len(goal.get("routes", [])),
                team=goal.get("team"), groups=len(goal.get("expeditions", [])))


def _journal(goal, before, evidence=None, caption=None):
    """Keep the log append-only, including removed stages and previous summits."""
    now = goal["updated_at"]
    log = list(before.get("journey", []))
    old = dict(zip(_stations(before), before.get("checked", [before.get("status") == "done"] * len(_stations(before)))))
    ids = goal["station_ids"] = _stations(goal)
    flags = goal.get("checked", [])
    arrivals = []
    for sid, label, done in zip(ids, goal["steps"], flags):
        if done != old.get(sid, False):
            event = dict(kind="arrive" if done else "undo", at=now, station=sid, label=label)
            log.append(event)
            if done:
                arrivals.append(event)
    if evidence:
        sid = evidence.get("station")
        if sid not in ids or not str(evidence.get("note", "")).strip():
            raise ValueError("请选择阶段并填写进展")
        event = next((e for e in arrivals if e["station"] == sid), None)
        if not event:
            event = dict(at=now, station=sid, label=goal["steps"][ids.index(sid)], kind="note")
            log.append(event)
        for key in ("note", "session", "run", "file"):
            event[key] = str(evidence.get(key) or "")[:600]
    if goal["status"] == "done" and before.get("status") != "done":
        log.append(dict(kind="finish", at=now, label=goal["title"], stages=list(goal["steps"]),
                        file=goal.get("artifact", ""), session=goal.get("session_id", "")))
    if goal.get("paused") != before.get("paused", False) and (goal.get("paused") or before.get("paused")):
        log.append(dict(kind="pause" if goal.get("paused") else "resume", at=now, label=goal["title"]))
    goal["journey"] = log
    frames = list(before.get("reel", []))
    if not frames and before:
        frames.append(_frame(before, "上次记录"))
    if not caption:
        if len(goal.get("routes", [])) > len(before.get("routes", [])):
            caption = "改道 · " + goal["routes"][-1]["name"]
        elif len(log) > len(before.get("journey", [])):
            e = log[-1]
            verb = {"arrive":"抵达", "undo":"重开", "finish":"完成", "pause":"休整",
                    "resume":"出发", "note":"进展"}.get(e["kind"], "记录")
            caption = verb + " · " + e["label"]
        else:
            caption = "调整计划" if before else "启程"
    goal["reel"] = [*frames, _frame(goal, caption)]


VALID_STATUS = ("pending", "active", "done", "cancelled")

# 目标变化监听（S5-1）：定时任务的「新建目标时 / 目标状态变化时」事件从这里来。
# 进程级列表：任何会话的 GoalManager 变化都会通知；回调异常只吞掉，不影响写入。
GoalListener = Callable[..., None]
_LISTENERS: list[GoalListener] = []


def add_goal_listener(listener: GoalListener) -> Callable[[], None]:
    """注册 listener(event, goal, manager, **extra)；返回取消注册的函数。

    event 为 "goal_created" 或 "goal_status_changed"（extra 带 old_status）。
    """
    _LISTENERS.append(listener)

    def remove() -> None:
        if listener in _LISTENERS:
            _LISTENERS.remove(listener)
    return remove


def _notify(event: str, goal: dict[str, Any], manager: "GoalManager", **extra: Any) -> None:
    for listener in list(_LISTENERS):
        try:
            listener(event, dict(goal), manager, **extra)
        except Exception:  # noqa: BLE001 - 监听方出错不能影响目标写入
            pass


class GoalManager(SharedJsonFile):
    """长期目标的 CRUD + 状态流转，JSON 原子写。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._goals: dict[str, dict[str, Any]] = {}
        self._init_shared()   # 多会话共享同一文件：读写前自动同步（见 shared_state.py）

    def _reset_state(self) -> None:
        self._goals = {}

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._goals = raw
        except (json.JSONDecodeError, OSError):
            backup = self.path.with_suffix(self.path.suffix + ".corrupt")
            try:
                self.path.replace(backup)
            except OSError:
                pass
            self._goals = {}

    def _save(self) -> None:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=".yoai-goal-", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self._goals, fh, ensure_ascii=False, indent=2, sort_keys=True)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        self._mark_saved()

    @synced
    def create_goal(self, title: str, steps: list[str] | None = None) -> str:
        """创建一个长期目标，返回目标 id。steps 为可选步骤列表。"""
        goal_id = uuid.uuid4().hex[:8]
        now = datetime.now(timezone.utc).isoformat()
        self._goals[goal_id] = {
            "id": goal_id,
            "title": title,
            "status": "pending",
            "steps": list(steps or []),
            "created_at": now,
            "updated_at": now,
        }
        self._save()
        _notify("goal_created", self._goals[goal_id], self)
        return goal_id

    @synced
    def set_status(self, goal_id: str, status: str) -> bool:
        """变更目标状态。非法状态或不存在 id 返回 False。"""
        if status not in VALID_STATUS:
            return False
        goal = self._goals.get(goal_id)
        if not goal:
            return False
        before = dict(goal)
        old_status = goal.get("status", "")
        if goal.get("team") and status in ("done", "pending"):
            return False
        if status in ("done", "pending") or (status == "active" and old_status == "done"):
            goal["checked"] = [status == "done"] * len(goal.get("steps", []))
        goal["status"] = status
        goal["updated_at"] = datetime.now(timezone.utc).isoformat()
        goal["paused"] = False
        _journal(goal, before)
        self._save()
        if old_status != status:
            _notify("goal_status_changed", goal, self, old_status=old_status)
        return True

    @synced
    def update_steps(self, goal_id: str, steps: list[str],
                     *, mode: str = "replace") -> bool:
        """更新一个目标的步骤列表。目标不存在返回 False。

        mode="replace"：整份替换（默认）；mode="append"：在现有步骤后追加。
        两种方式都会刷新 ``updated_at``——改了步骤说明目标有新进展，
        "停滞 N 天未更新"的计时随之重置（见 scheduler 的 goal_stale 触发）。

        不发事件：调度器的事件名只有 goal_created / goal_status_changed
        （见 scheduler/models.py 的 EVENT_NAMES），改步骤不属于状态变化。
        """
        goal = self._goals.get(goal_id)
        if not goal:
            return False
        before = dict(goal)
        if goal.get("team"):
            return False
        old = goal.get("steps", [])
        flags = goal.get("checked", [goal["status"] == "done"] * len(old))
        by_title: dict[str, list[tuple[bool, str]]] = {}
        for step, flag, sid in zip(old, flags, _stations(goal)):
            by_title.setdefault(step, []).append((flag, sid))
        ids = list(_stations(goal)) if mode == "append" else []
        cleaned, checked = [], []
        for raw in steps or []:
            text = str(raw).strip()
            marked = text[:3].lower() in ("[x]", "[ ]")
            label = text[3:].strip() if marked else text
            if not label:
                continue
            matches = by_title.get(label, [])
            prior, sid = matches.pop(0) if matches and mode != "append" else (False, uuid.uuid4().hex)
            ids.append(sid)
            cleaned.append(label)
            checked.append(text[:3].lower() == "[x]" if marked else prior)
        goal["station_ids"] = ids
        goal["checked"] = flags + checked if mode == "append" else checked
        if mode == "append":
            existing = [str(s) for s in (goal.get("steps") or [])]
            goal["steps"] = existing + cleaned
        else:
            goal["steps"] = cleaned
        goal["updated_at"] = datetime.now(timezone.utc).isoformat()
        _journal(goal, before)
        self._save()
        return True

    @synced
    def save_plan(self, plan: dict[str, Any]) -> str:
        """Commit a complete desktop edit without overwriting intervening agent updates."""
        from datetime import date
        gid = str(plan.get("id") or "")
        prev = self._goals.get(gid)
        if gid and (not prev or plan.get("updated_at") != prev.get("updated_at")):
            raise ValueError("目标已变化，请重新打开后编辑")
        if "expedition" in plan:
            if not prev:
                raise ValueError("请先创建目标")
            goal = _expedition(prev, plan["expedition"], datetime.now(timezone.utc).isoformat())
            status = goal["status"]
        elif "reroute" in plan:
            if prev and prev.get("team"):
                raise ValueError("请先汇合或收队再改道")
            if not prev:
                raise ValueError("请先创建目标")
            goal = _branch(prev, plan["reroute"], datetime.now(timezone.utc).isoformat())
            _journal(goal, prev)
            status = goal["status"]
        else:
            title = str(plan.get("title") or "").strip()
            steps = plan.get("steps", [])
            checked = plan.get("checked", [])
            status = plan.get("status", "pending")
            if not title or status not in VALID_STATUS:
                raise ValueError("请填写目标名称并选择状态")
            if (not isinstance(steps, list) or not isinstance(checked, list) or len(steps) != len(checked)
                    or not all(isinstance(t, str) and t.strip() for t in steps)
                    or not all(isinstance(t, bool) for t in checked)):
                raise ValueError("请检查阶段名称与进度")
            due = str(plan.get("due") or "")
            if due:
                date.fromisoformat(due)
            gid = gid or uuid.uuid4().hex[:8]
            now = datetime.now(timezone.utc).isoformat()
            goal = {**(prev or {}), "id": gid, "title": title, "status": status,
                    "steps": [t.strip() for t in steps], "checked": checked, "due": due,
                    "created_at": prev["created_at"] if prev else now, "updated_at": now}
            if status == "done" or (status == "pending" and prev and prev["status"] != "pending"):
                goal["checked"] = [status == "done"] * len(steps)
            for key in ("project_id", "session_id", "job_id", "artifact"):
                goal[key] = str(plan.get(key) or "")
            ids = plan.get("station_ids", _stations(prev or {}))[:len(steps)]
            ids = list(ids) + [uuid.uuid4().hex for _ in range(len(steps) - len(ids))]
            if not all(isinstance(x, str) and x and len(x) <= 64 for x in ids) or len(set(ids)) != len(ids):
                raise ValueError("阶段标识重复或无效")
            goal["station_ids"] = ids
            goal["paused"] = bool(plan.get("paused")) and status in ("active", "pending")
            days = plan.get("reminder_days", 7)
            if days not in (0, 3, 7, 14, 30):
                raise ValueError("提醒周期无效")
            goal["reminder_days"] = days
            if prev and prev.get("team") and (
                    status in ("pending", "done") or ids != _stations(prev) or steps != prev["steps"]
                    or goal["checked"] != prev.get("checked")):
                raise ValueError("请在并行路线中推进，先汇合或收队再修改主线")
            _journal(goal, prev or {}, plan.get("evidence"))
        self._goals[gid] = goal
        try:
            self._save()
        except Exception:
            if prev:
                self._goals[gid] = prev
            else:
                del self._goals[gid]
            raise
        if not prev:
            _notify("goal_created", goal, self)
        elif prev["status"] != status:
            _notify("goal_status_changed", goal, self, old_status=prev["status"])
        return gid

    @synced
    def get_goal(self, goal_id: str) -> dict[str, Any] | None:
        """按 id 取目标详情。"""
        return self._goals.get(goal_id)

    @synced
    def list_goals(self, status: str = "", *, journey: bool = False) -> list[dict[str, Any]]:
        """列出目标，可按 status 过滤。"""
        goals = list(self._goals.values())
        if status:
            goals = [g for g in goals if g["status"] == status]
        if not journey:
            goals = [{k: v for k, v in g.items() if k not in ("journey", "routes", "route_marks", "reel", "expeditions")} for g in goals]
        return sorted(goals, key=lambda g: g["created_at"])

    @synced
    def active_goals(self) -> list[dict[str, Any]]:
        """列出所有进行中（pending / active）的目标。"""
        return [g for g in self.list_goals() if g["status"] in ("pending", "active")]

    @synced
    def count(self) -> int:
        """统计目标总数。"""
        return len(self._goals)
