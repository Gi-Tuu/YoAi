"""业务任务中心：模板、持久化、执行、审批、重试、归档与通知。"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai.business.host import BusinessHost  # noqa: E402
from yoai.business.models import BUSINESS_SESSION_NAME, BusinessError, BusinessStep  # noqa: E402
from yoai.business.store import BusinessStore  # noqa: E402
from yoai.business.templates import (  # noqa: E402
    MEETING_FOLLOWUP_ID, build_task_from_template, template_list,
)


class Obj:
    def __init__(self, **kw) -> None:
        for key, value in kw.items():
            setattr(self, key, value)


class Ev:
    def __init__(self, name, data) -> None:
        self.type = Obj(value=name)
        self.data = data


class FakeAgent:
    def __init__(self) -> None:
        self.core = Obj(policy=Obj(mode="auto", allowed=set()),
                        executor=Obj(policy=None))
        self.prompts: list[str] = []
        self.responder = None
        self.astream_calls = 0

    async def astream(self, prompt):
        self.prompts.append(prompt)
        self.astream_calls += 1
        events = self.responder(prompt) if self.responder is not None else [
            ("delta", {"text": "步骤完成"}),
            ("done", {"final_text": "步骤完成", "status": "ok"}),
        ]
        for name, data in events:
            yield Ev(name, data)


class FakeSessions:
    def __init__(self) -> None:
        self._s: dict[str, Obj] = {}
        self._agents: dict[str, FakeAgent] = {}
        self._current = ""
        self._counter = 0
        self.touched: list[str] = []
        self.create("新会话")

    def create(self, name=""):
        self._counter += 1
        sid = f"s{self._counter}"
        self._s[sid] = Obj(id=sid, name=name)
        self._current = sid
        return self._s[sid]

    def get(self, sid):
        return self._s.get(sid)

    def list_sessions(self):
        return list(self._s.values())

    @property
    def current(self):
        return self._s.get(self._current)

    def switch(self, sid):
        self._current = sid
        return True

    def agent_for(self, sid=None):
        sid = sid or self._current
        if sid not in self._s:
            raise KeyError(sid)
        return self._agents.setdefault(sid, FakeAgent())

    def touch(self, sid=None, *, delta=1):
        self.touched.append(sid)


def make_host(tmp_path, **kw):
    sessions = kw.pop("sessions", None) or FakeSessions()
    sent: list[dict] = []
    calls = {"notify": [], "archive": [], "history": 0}

    async def send(msg):
        sent.append(msg)

    async def notify(payload):
        calls["notify"].append(payload)
        return [{"target": t, "ok": True} for t in payload.get("targets", [])]

    async def archive(task):
        calls["archive"].append(task)
        return "k-business-1"

    def history():
        calls["history"] += 1

    host = BusinessHost(
        tmp_path, sessions, send,
        is_busy=lambda: False,
        channel_factory=lambda cb: cb,
        policy_factory=lambda allowed: Obj(mode="auto", allowed=set(allowed)),
        clean_text=lambda s: s,
        on_history_changed=history,
        notify_push=notify,
        archive_provider=archive,
        targets_provider=lambda: [{"id": "feishu", "label": "飞书群机器人"}],
        **kw,
    )
    return host, sessions, sent, calls


def wait_until(predicate, timeout=3.0):
    async def _wait():
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while loop.time() < end:
            if predicate():
                return
            await asyncio.sleep(0.01)
        raise AssertionError("等待条件超时")
    return _wait()


def make_meeting_task(host, notify=False):
    return build_task_from_template(
        MEETING_FOLLOWUP_ID,
        title="产品周会跟进",
        inputs={"meeting_title": "产品周会", "transcript": "张三负责周五前提交方案，李四跟进设计稿。"},
        notify_targets=["feishu"] if notify else [],
        notify_on=["completed", "waiting_approval", "failed"],
    )


def ready_responder(host, log=None):
    def responder(prompt: str):
        if log is not None:
            log.append(prompt)
        if "业务任务 · 产品周会跟进 · 步骤 1/3" in prompt or "步骤 1/3" in prompt:
            host.write_artifact("行动项清单.md", "| 序号 | 行动项 |\n|---|---|\n| 1 | 提交方案 |\n")
            return [("delta", {"text": "第 1 步摘要：提取 1 条行动项"}),
                    ("done", {"final_text": "第 1 步摘要：提取 1 条行动项", "status": "ok"})]
        if "步骤 2/3" in prompt:
            host.write_artifact("行动项跟进表.csv", "序号,行动项,负责人,截止时间,优先级,状态,来源,备注\n")
            host.write_artifact("行动项跟进表.md", "| 序号 | 行动项 |\n|---|---|\n| 1 | 提交方案 |\n")
            return [("tool_call", {"tool": "business_write_artifact"}),
                    ("done", {"final_text": "第 2 步摘要：生成 CSV 与 Markdown", "status": "ok"})]
        if "步骤 3/3" in prompt:
            host.write_artifact("跟进提醒.md", "提醒：周五前确认方案。")
            return [("done", {"final_text": "第 3 步摘要：跟进提醒已生成", "status": "ok"})]
        return [("done", {"final_text": "步骤完成", "status": "ok"})]
    return responder


# ---------------- 模板与存储 ----------------

def test_templates_and_task_validation(tmp_path):
    templates = template_list()
    assert {t["id"] for t in templates} >= {MEETING_FOLLOWUP_ID, "custom"}
    meeting = next(t for t in templates if t["id"] == MEETING_FOLLOWUP_ID)
    assert meeting["steps_count"] == 3 and meeting["approval_steps"] == 1
    task = build_task_from_template(MEETING_FOLLOWUP_ID, inputs={"transcript": "讨论了方案"})
    assert [s.id for s in task.steps] == ["extract_actions", "build_followup_table", "reminder_and_summary"]
    assert task.steps[0].requires_approval is True
    assert task.steps[1].depends_on == ["extract_actions"]
    assert task.to_dict()["steps"][0]["status"] == "pending"

    try:
        build_task_from_template(MEETING_FOLLOWUP_ID, inputs={})
    except BusinessError as exc:
        assert "会议纪要" in str(exc)
    else:
        raise AssertionError("缺少会议纪要应被拒绝")

    a = BusinessStep(id="a", title="A", prompt="do a", depends_on=["b"])
    b = BusinessStep(id="b", title="B", prompt="do b", depends_on=["a"])
    bad = build_task_from_template("custom", inputs={"goal": "x"})
    bad.steps = [a, b]
    try:
        bad.validate()
    except BusinessError as exc:
        assert "循环" in str(exc)
    else:
        raise AssertionError("循环依赖应被拒绝")


def test_store_roundtrip_and_corrupt_recovery(tmp_path):
    store = BusinessStore(tmp_path / "business")
    task = make_meeting_task(None)
    store.save(task)
    loaded = store.get(task.id)
    assert loaded is not None and loaded.title == "产品周会跟进"
    assert len(store.list()) == 1
    (store.tasks_dir / "broken.json").write_text("{not json", encoding="utf-8")
    assert len(store.list()) == 1
    assert (store.tasks_dir / "broken.json.corrupt").exists()
    assert store.delete(task.id) is True
    assert store.get(task.id) is None


# ---------------- 执行主链 ----------------

def test_dedicated_session_created_without_switching_user(tmp_path):
    host, sessions, _sent, _calls = make_host(tmp_path)
    assert sessions.current.id == "s1"
    assert sessions.get(host.session_id).name == BUSINESS_SESSION_NAME
    host2, _s, _x, _y = make_host(tmp_path, sessions=sessions)
    assert host2.session_id == host.session_id
    assert len(sessions.list_sessions()) == 2


def test_meeting_followup_waits_for_approval_then_completes(tmp_path):
    async def run():
        host, sessions, sent, calls = make_host(tmp_path)
        await host.start()
        task = make_meeting_task(host, notify=True)
        host.store.save(task)
        agent = sessions.agent_for(host.session_id)
        agent.responder = ready_responder(host)
        host.enqueue(task.id)

        await wait_until(lambda: host.store.get(task.id).status == "waiting_approval")
        waiting = host.store.get(task.id)
        assert waiting.completed_step_count() == 1
        assert waiting.steps[0].status == "waiting_approval"
        assert waiting.steps[0].output.startswith("第 1 步摘要")
        assert waiting.pending_approval and waiting.pending_approval["step_id"] == "extract_actions"
        assert any(a["name"] == "行动项清单.md" for a in waiting.artifacts)
        assert any(a["action"] == "step_output" and a["name"].startswith("01_") for a in waiting.artifacts)
        assert calls["notify"] and calls["notify"][-1]["state"] == "waiting_approval"
        assert calls["notify"][-1]["targets"] == ["feishu"]
        assert agent.core.policy.allowed >= {"business_write_artifact", "business_query"}
        assert "business_write_artifact" in agent.prompts[0] or "产物" in agent.prompts[0]

        msg = host.approve(task.id, "extract_actions", True, "行动项确认无误")
        assert "继续" in msg
        await wait_until(lambda: host.store.get(task.id).status == "completed")

        done = host.store.get(task.id)
        assert done.completed_step_count() == 3
        assert all(s.status == "completed" for s in done.steps)
        assert done.reason_code == "" and done.pending_approval is None
        names = {a["name"] for a in done.artifacts}
        assert {"行动项清单.md", "行动项跟进表.csv", "行动项跟进表.md", "跟进提醒.md"} <= names
        assert all(Path(a["path"]).is_file() for a in done.artifacts)
        assert done.knowledge_id == "k-business-1"
        assert calls["archive"] and calls["archive"][-1]["status"] == "completed"
        assert calls["notify"][-1]["state"] == "completed"
        assert len(calls["notify"][-1]["files"]) >= 4
        assert done.approvals and done.approvals[-1]["approved"] is True
        assert done.steps[0].approved_by == "本机用户"
        states = [r["state"] for r in done.runs]
        assert "waiting_approval" in states and states[-1] == "completed"
        assert any(m["type"] == "business.state" and m["tasks"] for m in sent)
        assert any(m["type"] == "business.log" and m["log"]["kind"] == "artifact" for m in sent)
        assert any(m["type"] == "business.task" and m["task"] and m["task"]["status"] == "completed" for m in sent)
        await host.shutdown()
    asyncio.run(run())


def test_approval_rejection_stops_and_preserves_first_step(tmp_path):
    async def run():
        host, sessions, _sent, calls = make_host(tmp_path)
        await host.start()
        task = make_meeting_task(host)
        host.store.save(task)
        sessions.agent_for(host.session_id).responder = ready_responder(host)
        host.enqueue(task.id)
        await wait_until(lambda: host.store.get(task.id).status == "waiting_approval")
        host.approve(task.id, "", False, "行动项归属不对")
        failed = host.store.get(task.id)
        assert failed.status == "failed" and failed.reason_code == "approval_rejected"
        assert failed.steps[0].status == "failed"
        assert failed.pending_approval is None
        assert failed.approvals[-1]["approved"] is False
        assert calls["notify"] == []  # 未配置推送目标
        await host.shutdown()
    asyncio.run(run())


def test_failure_retry_resumes_without_rerunning_completed_steps(tmp_path):
    async def run():
        host, sessions, _sent, _calls = make_host(tmp_path)
        await host.start()
        task = make_meeting_task(host)
        host.store.save(task)
        agent = sessions.agent_for(host.session_id)
        prompts: list[str] = []

        def flaky(prompt: str):
            prompts.append(prompt)
            if "步骤 1/3" in prompt:
                host.write_artifact("行动项清单.md", "清单")
                return [("done", {"final_text": "第一步完成", "status": "ok"})]
            if "步骤 2/3" in prompt:
                return [("error", {"message": "模型超时"}),
                        ("done", {"final_text": "", "status": "failed"})]
            return [("done", {"final_text": "完成", "status": "ok"})]

        agent.responder = flaky
        host.enqueue(task.id)
        await wait_until(lambda: host.store.get(task.id).status == "waiting_approval")
        host.approve(task.id, "extract_actions", True, "")
        await wait_until(lambda: host.store.get(task.id).status == "failed")
        failed = host.store.get(task.id)
        assert failed.reason_code == "agent_error"
        assert failed.steps[0].status == "completed"
        assert failed.steps[1].status == "failed" and "模型超时" in failed.steps[1].error
        first_count = sum(1 for p in prompts if "步骤 1/3" in p)
        assert first_count == 1

        base_ready = ready_responder(host)

        def tracking_ready(prompt: str):
            prompts.append(prompt)
            return base_ready(prompt)

        agent.responder = tracking_ready
        host.enqueue(task.id, resume=True, trigger="retry")
        await wait_until(lambda: host.store.get(task.id).status == "completed")
        done = host.store.get(task.id)
        assert done.completed_step_count() == 3
        assert sum(1 for p in prompts if "步骤 1/3" in p) == first_count  # 未重跑第一步
        assert sum(1 for p in prompts if "步骤 2/3" in p) >= 2
        assert done.steps[0].attempt == 1 and done.steps[1].attempt == 2
        assert done.run_count == 3  # 初次 + 审批通过续跑 + 重试
        await host.shutdown()
    asyncio.run(run())


def test_cancel_queued_and_delete(tmp_path):
    async def run():
        host, _sessions, _sent, _calls = make_host(tmp_path)
        await host.start()
        t1 = make_meeting_task(host); t1.id = "bt_one"
        t2 = make_meeting_task(host); t2.id = "bt_two"
        host.store.save(t1); host.store.save(t2)
        # 不启动 worker（模拟已排队）：直接验证取消排队与删除规则
        t1.status = "queued"; host.store.save(t1)
        msg = await host.cancel_task(t1.id)
        assert "取消" in msg and host.store.get(t1.id).status == "cancelled"
        await host.handle("business.delete", {"task_id": t2.id})
        assert host.store.get(t2.id) is None
        await host.handle("business.get", {"task_id": "missing"})
        await host.shutdown()
    asyncio.run(run())


def test_handle_crud_and_manual_push(tmp_path):
    async def run():
        host, _sessions, sent, calls = make_host(tmp_path)
        await host.start()
        await host.handle("business.save", {"task": {
            "template_id": "meeting_followup", "title": "周会跟进",
            "inputs": {"transcript": "王五下周一前发报告"},
            "notify_targets": ["feishu"], "notify_on": ["completed"],
        }})
        ack = [m for m in sent if m["type"] == "business.ack" and m["command"] == "business.save"][-1]
        assert ack["ok"] is True
        task_id = ack["task_id"]
        saved = host.store.get(task_id)
        assert saved is not None and saved.title == "周会跟进" and saved.notify_targets == ["feishu"]

        await host.handle("business.save", {"task": {"id": task_id, "title": "周会跟进（改）"}})
        edited = host.store.get(task_id)
        assert edited.title == "周会跟进（改）" and len(edited.steps) == 3

        saved.artifacts = [{"name": "a.md", "path": str(tmp_path / "a.md"), "action": "artifact", "size": 10}]
        host.store.save(saved)
        await host.handle("business.push", {"task_id": task_id})
        assert calls["notify"] and calls["notify"][-1]["targets"] == ["feishu"]
        push_ack = [m for m in sent if m["type"] == "business.ack" and m["command"] == "business.push"][-1]
        assert push_ack["ok"] is True and "1 个目标" in push_ack["message"]

        await host.handle("business.list", {})
        state = [m for m in sent if m["type"] == "business.state"][-1]
        assert state["templates"] and state["tasks"][0]["id"] == task_id
        await host.shutdown()
    asyncio.run(run())


def test_recover_interrupted_task_on_start(tmp_path):
    async def run():
        host, _sessions, _sent, _calls = make_host(tmp_path)
        task = make_meeting_task(host)
        task.status = "running"
        task.steps[0].status = "running"
        host.store.save(task)
        await host.start()
        fixed = host.store.get(task.id)
        assert fixed.status == "failed" and fixed.reason_code == "interrupted"
        assert fixed.steps[0].status == "failed" and fixed.steps[0].reason_code == "interrupted"
        await host.shutdown()
    asyncio.run(run())


def test_business_query_dispatch_readonly(tmp_path):
    from yoai.business.tools import business_tool_functions
    host, _sessions, _sent, _calls = make_host(tmp_path)
    funcs = business_tool_functions(host)
    assert "business_query" in funcs and "business_list" not in funcs
    listed = json.loads(funcs["business_query"](action="list"))
    assert listed["total"] == 0 and listed["tasks"] == []
    temps = json.loads(funcs["business_query"](action="templates"))
    assert isinstance(temps, list) and temps
    assert "找不到业务任务" in funcs["business_query"](action="get", task_id="nope")
    assert "action 只能是" in funcs["business_query"](action="bogus")


def test_business_policy_boundaries():
    from yoai.scheduler.policy import UnattendedGate, allowed_set, is_never_allowed
    allowed = allowed_set()
    assert {"business_query", "business_write_artifact"} <= allowed
    assert is_never_allowed("business_create") and is_never_allowed("business_run") and is_never_allowed("business_approve")
    gate = UnattendedGate(extra=["business_approve", "business_write_artifact"])
    assert gate.decide("business_approve") is False
    assert gate.decide("business_write_artifact") is True
    assert "business_approve" in gate.denied

def test_edit_validation_reset_steps_and_acceptance(tmp_path):
    host, _sessions, _sent, _calls = make_host(tmp_path)
    meeting = make_meeting_task(host)
    host.store.save(meeting)
    try:
        host._task_from_command({"task": {"id": meeting.id, "inputs": {"transcript": ""}}})
    except BusinessError as exc:
        assert "会议纪要" in str(exc)
    else:
        raise AssertionError("编辑会议任务时清空纪要应被拒绝")

    edited = host._task_from_command({"task": {
        "id": meeting.id, "title": "改后的周会",
        "inputs": {"transcript": "赵六负责周三前更新预算表"},
    }})
    assert edited.title == "改后的周会" and edited.inputs["transcript"].startswith("赵六")
    assert len(edited.steps) == 3 and edited.steps[0].status == "pending"

    custom = build_task_from_template("custom", title="客户反馈复盘", inputs={
        "goal": "整理客户反馈", "acceptance": "输出三条优先级建议",
    })
    host.store.save(custom)
    custom_edit = host._task_from_command({"task": {
        "id": custom.id, "inputs": {
            "goal": "整理客户反馈", "acceptance": "必须给出处与优先级",
        },
    }})
    assert custom_edit.acceptance == "必须给出处与优先级"
    prompt = host._build_step_prompt(custom_edit, custom_edit.steps[0], 1, 1)
    assert "## 任务验收标准" in prompt and "必须给出处与优先级" in prompt

    # 草稿重置步骤：真正按模板重建；非草稿状态拒绝
    draft = make_meeting_task(host)
    host.store.save(draft)
    draft.steps[0].output = "旧内容"
    host.store.save(draft)
    rebuilt = host._task_from_command({"task": {"id": draft.id, "reset_steps": True}})
    assert rebuilt.steps[0].output == "" and rebuilt.steps[0].status == "pending"
    failed = host.store.get(draft.id)
    failed.status = "failed"
    host.store.save(failed)
    try:
        host._task_from_command({"task": {"id": draft.id, "reset_steps": True}})
    except BusinessError as exc:
        assert "草稿" in str(exc)
    else:
        raise AssertionError("非草稿任务不应允许重置步骤")


def test_delete_removes_artifacts_and_recovery_updates_run(tmp_path):
    async def run():
        host, _sessions, _sent, _calls = make_host(tmp_path)
        task = make_meeting_task(host)
        task.status = "running"
        task.last_run_id = "br_recover"
        task.run_count = 1
        task.runs = [{"run_id": "br_recover", "trigger": "manual", "started_at": task.created_at,
                      "finished_at": "", "state": "running", "reason_code": "",
                      "steps_done": 0, "steps_total": 3}]
        task.steps[0].status = "running"
        host.store.save(task)
        folder = host.store.artifact_dir(task.id, "br_recover")
        (folder / "note.md").write_text("artifact", encoding="utf-8")
        task.artifacts = [{"name": "note.md", "path": str(folder / "note.md"), "action": "artifact", "size": 8}]
        host.store.save(task)

        await host.start()
        fixed = host.store.get(task.id)
        assert fixed.runs[-1]["state"] == "failed" and fixed.runs[-1]["reason_code"] == "interrupted"
        assert fixed.runs[-1]["finished_at"]

        # 非任务产物 / 目录外路径不能通过打开命令
        await host.handle("business.open_artifact", {"task_id": task.id, "path": str(tmp_path / "outside.md")})
        ack = [m for m in _sent if m["type"] == "business.ack" and m["command"] == "business.open_artifact"][-1]
        assert ack["ok"] is False

        host.store.delete(task.id)
        assert not folder.exists() and not (host.root / "artifacts" / task.id).exists()
        await host.shutdown()
    asyncio.run(run())


def test_runtime_dispatches_business_commands_and_shutdown():
    import asyncio
    from pathlib import Path
    import sys

    runtime_dir = str(Path(__file__).resolve().parents[1] / "apps" / "desktop-tauri" / "runtime")
    if runtime_dir not in sys.path:
        sys.path.insert(0, runtime_dir)
    import yoai_runtime

    rt = yoai_runtime.Runtime.__new__(yoai_runtime.Runtime)
    calls: list[tuple] = []

    class _BusinessStub:
        started = True

        async def handle(self, typ, cmd):
            calls.append(("handle", typ, dict(cmd)))

        async def shutdown(self):
            calls.append(("shutdown",))

        def owns(self, agent):
            return getattr(agent, "_is_business_agent", False)

    rt.business = _BusinessStub()
    rt.agent = None
    rt._ensure_agent = lambda: None
    rt.channel_host = None
    rt.scheduler = None
    rt.mcp_manager = None
    rt.tasks = {}
    rt.pending_approvals = {}
    rt._persist_task_queue = lambda: None

    async def main():
        assert await rt.handle({"type": "business.state"}) is True
        assert calls[0] == ("handle", "business.state", {"type": "business.state"})
        assert await rt.handle({"type": "shutdown"}) is False
        assert calls[-1] == ("shutdown",)

    asyncio.run(main())
    from types import SimpleNamespace
    business_agent = SimpleNamespace(_is_business_agent=True)
    assert rt._sync_permission_for_session(business_agent) == "smart"


# ---------------- 定时 / 事件触发 ----------------

def _custom_task(host, title, trigger=None):
    task = build_task_from_template("custom", title=title, inputs={
        "goal": f"{title}的目标", "acceptance": f"{title}的验收标准",
    })
    if trigger is not None:
        task.trigger = trigger
    task.validate()
    host.store.save(task)
    return task


def test_business_trigger_validation_and_text():
    from yoai.business.triggers import clean_trigger, describe_trigger, event_matches
    from yoai.scheduler.models import SchedulerError

    assert clean_trigger(None) == {"kind": "manual"}
    sched = clean_trigger({
        "kind": "schedule", "enabled": True,
        "schedule": {"kind": "weekly", "weekdays": [4], "time": "09:00"},
    })
    assert sched["kind"] == "schedule" and sched["enabled"] is True
    assert "每周" in sched["schedule_text"] and "09:00" in sched["schedule_text"]
    assert "暂停" not in describe_trigger({**sched, "enabled": True})
    assert "暂停" in describe_trigger({**sched, "enabled": False})

    ev = clean_trigger({"kind": "event", "event": "im_message",
                        "params": {"platform": "telegram", "chat_type": "group",
                                   "contains": "会议纪要"}})
    assert ev["params"]["contains"] == "会议纪要"
    assert "会议纪要" in describe_trigger(ev)
    assert event_matches(ev, {"platform": "telegram", "chat_type": "group",
                              "text": "请整理这份会议纪要"})
    assert not event_matches(ev, {"platform": "telegram", "chat_type": "group", "text": "无关"})
    assert not event_matches(ev, {"platform": "feishu", "chat_type": "group", "text": "会议纪要"})
    assert event_matches({"event": "goal_stale", "params": {"days": 3}},
                         {"goal_id": "g1", "days": 3})

    for raw, needle in [
        ({"kind": "weird"}, "未知触发方式"),
        ({"kind": "schedule", "schedule": {"kind": "event", "event": "app_started"}}, "event"),
        ({"kind": "event", "event": "im_message", "params": {"contains": ""}}, "关键词"),
        ({"kind": "event", "event": "im_message", "params": {"chat_id": "x", "user": "y"}}, "不认识"),
        ({"kind": "event", "event": "goal_stale", "params": {"days": 0}}, "至少"),
    ]:
        try:
            clean_trigger(raw)
        except BusinessError as exc:
            assert needle in str(exc), (raw, str(exc))
        else:
            raise AssertionError(f"应拒绝非法触发配置：{raw}")
    # 兼容调度器错误类型存在
    assert issubclass(BusinessError, Exception) and SchedulerError is not None


def test_schedule_trigger_fires_and_reschedules(tmp_path):
    from datetime import datetime, timedelta, timezone

    async def run():
        now = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)  # 上海 16:00
        host, sessions, sent, _calls = make_host(tmp_path, tick_s=0, clock=lambda: now)
        await host.start()
        task = _custom_task(host, "每周五跟进", {
            "kind": "schedule", "enabled": True, "misfire": "run_once",
            "schedule": {"kind": "daily", "time": "09:00", "tz": "Asia/Shanghai"},
        })
        # 通过保存命令补齐 next_fire_at
        saved = host._task_from_command({"task": {"id": task.id, "title": task.title,
                                                   "trigger": task.trigger, "inputs": task.inputs}})
        host.store.save(saved)
        await host.handle("business.save", {"task": {
            "id": task.id, "title": task.title, "inputs": task.inputs, "trigger": task.trigger,
        }})
        stored = host.store.get(task.id)
        assert stored.trigger["next_fire_at"].startswith("2026-12-21T09:00:00")
        assert (await host.tick_triggers(now=now)) == []

        fire_at = datetime.fromisoformat(stored.trigger["next_fire_at"]) + timedelta(seconds=1)
        launched = await host.tick_triggers(now=fire_at)
        assert launched == [task.id]
        fired = host.store.get(task.id)
        assert fired.trigger["last_result"] == "queued"
        assert fired.trigger["last_source"] == "schedule"
        assert fired.trigger["next_fire_at"].startswith("2026-12-22T09:00:00")
        await wait_until(lambda: host.store.get(task.id).status == "completed")
        done = host.store.get(task.id)
        assert done.run_count == 1 and done.runs[-1]["trigger"] == "schedule"
        # 未到下一次不重复触发
        assert await host.tick_triggers(now=fire_at + timedelta(seconds=10)) == []
        await host.shutdown()

    asyncio.run(run())


def test_schedule_trigger_pause_once_missed_and_busy(tmp_path):
    from datetime import datetime, timedelta, timezone
    from yoai.business.triggers import prepare_schedule_trigger

    async def run():
        now = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)
        host, _sessions, _sent, _calls = make_host(tmp_path, tick_s=0, clock=lambda: now)
        await host.start()
        # 一次性任务暂停 / 启用 / 触发一次
        once = _custom_task(host, "一次任务", {
            "kind": "schedule", "enabled": True,
            "schedule": {"kind": "once", "at": (now + timedelta(minutes=10)).isoformat()},
        })
        await host.handle("business.save", {"task": {
            "id": once.id, "title": once.title, "inputs": once.inputs, "trigger": once.trigger,
        }})
        stored = host.store.get(once.id)
        assert stored.trigger["next_fire_at"]
        await host.handle("business.trigger_toggle", {"task_id": once.id, "enabled": False})
        paused = host.store.get(once.id)
        assert paused.trigger["enabled"] is False and paused.trigger.get("next_fire_at", "") == ""
        fire_at = now + timedelta(minutes=11)
        assert await host.tick_triggers(now=fire_at) == []
        await host.handle("business.trigger_toggle", {"task_id": once.id, "enabled": True})
        resumed = host.store.get(once.id)
        assert resumed.trigger["next_fire_at"]
        assert await host.tick_triggers(now=fire_at) == [once.id]
        await wait_until(lambda: host.store.get(once.id).status == "completed")
        # 新建一个即将到期的一次性任务并触发
        soon = _custom_task(host, "马上执行", {
            "kind": "schedule", "enabled": True,
            "schedule": {"kind": "once", "at": (now + timedelta(seconds=30)).isoformat()},
        })
        host.store.save(host._task_from_command({"task": {
            "id": soon.id, "title": soon.title, "inputs": soon.inputs, "trigger": soon.trigger,
        }}))
        saved_soon = host.store.get(soon.id)
        launched = await host.tick_triggers(now=now + timedelta(seconds=31))
        assert launched == [soon.id]
        after = host.store.get(soon.id)
        assert after.trigger.get("next_fire_at", "") == ""
        await wait_until(lambda: host.store.get(soon.id).status == "completed")
        assert await host.tick_triggers(now=now + timedelta(seconds=60)) == []  # 一次性不再触发

        # 错过窗口 >5 分钟且策略为 skip
        skipped = _custom_task(host, "跳过窗口", {
            "kind": "schedule", "enabled": True, "misfire": "skip",
            "schedule": {"kind": "daily", "time": "09:00", "tz": "Asia/Shanghai"},
        })
        host.store.save(host._task_from_command({"task": {
            "id": skipped.id, "title": skipped.title, "inputs": skipped.inputs, "trigger": skipped.trigger,
        }}))
        s = host.store.get(skipped.id)
        late = datetime.fromisoformat(s.trigger["next_fire_at"]) + timedelta(minutes=10)
        assert await host.tick_triggers(now=late) == []
        sk = host.store.get(skipped.id)
        assert sk.trigger["last_result"] == "skipped" and "错过" in sk.trigger["last_skip_reason"]

        # 上一轮运行中时跳过本次并推进下一次
        busy = _custom_task(host, "运行中跳过", {
            "kind": "schedule", "enabled": True,
            "schedule": {"kind": "interval", "every_s": 600},
        })
        host.store.save(host._task_from_command({"task": {
            "id": busy.id, "title": busy.title, "inputs": busy.inputs, "trigger": busy.trigger,
        }}))
        b = host.store.get(busy.id)
        b.status = "running"
        host.store.save(b)
        due = datetime.fromisoformat(b.trigger["next_fire_at"]) + timedelta(seconds=1)
        assert await host.tick_triggers(now=due) == []
        bb = host.store.get(busy.id)
        assert bb.trigger["last_result"] == "skipped" and "尚未结束" in bb.trigger["last_skip_reason"]

        # 一次性过去时间在保存前拒绝
        try:
            prepare_schedule_trigger({"kind": "schedule", "enabled": True,
                                      "schedule": {"kind": "once", "at": (now - timedelta(minutes=1)).isoformat()}},
                                     now=now)
        except BusinessError as exc:
            assert "晚于" in str(exc)
        else:
            raise AssertionError("一次性过去时间应被拒绝")
        await host.shutdown()

    asyncio.run(run())


def test_event_trigger_chain_self_guard_and_im_filter(tmp_path):
    async def run():
        host, _sessions, _sent, _calls = make_host(tmp_path, tick_s=0)
        await host.start()
        source = _custom_task(host, "源任务")
        follower = _custom_task(host, "下游任务", {
            "kind": "event", "enabled": True, "event": "business_task_completed", "params": {},
        })
        im_task = _custom_task(host, "IM 会议任务", {
            "kind": "event", "enabled": True, "event": "im_message",
            "params": {"platform": "telegram", "chat_type": "group", "contains": "会议纪要"},
        })
        # 自己完成不触发自己
        assert await host.emit_event("business_task_completed", source_task_id=follower.id,
                                     _depth=0) == []
        # IM 事件按平台 / 会话类型 / 关键词过滤
        assert await host.emit_event("im_message", platform="telegram", chat_type="private",
                                     text="会议纪要") == []
        assert await host.emit_event("im_message", platform="telegram", chat_type="group",
                                     text="无关内容") == []
        launched = await host.emit_event("im_message", platform="telegram", chat_type="group",
                                         chat_id="-100", text="请整理会议纪要发我")
        assert launched == [im_task.id]
        await wait_until(lambda: host.store.get(im_task.id).status == "completed")
        assert host.store.get(im_task.id).runs[-1]["trigger"] == "event:im_message"

        # 源任务完成自动触发下游；深度递增
        host.enqueue(source.id, trigger="manual")
        await wait_until(lambda: host.store.get(follower.id).status == "completed")
        done_f = host.store.get(follower.id)
        assert done_f.run_count == 1 and done_f.runs[-1]["trigger"] == "event:business_task_completed"

        # 目标事件通过回调投递
        goal_task = _custom_task(host, "目标变化任务", {
            "kind": "event", "enabled": True, "event": "goal_status_changed", "params": {},
        })
        host._on_goal_event("goal_status_changed",
                            {"id": "g1", "title": "目标一", "status": "active"},
                            object(), old_status="paused")
        await wait_until(lambda: host.store.get(goal_task.id).status in ("queued", "running", "completed"))
        assert host.store.get(goal_task.id).trigger["last_source"] == "event:goal_status_changed"

        # 事件链深度 >= 5 不再继续派发
        deep = _custom_task(host, "深链", {
            "kind": "event", "enabled": True, "event": "business_task_completed", "params": {},
        })
        assert await host.emit_event("business_task_completed", source_task_id="x", _depth=5) == []
        await host.shutdown()

    asyncio.run(run())



# ---------------- v0.2.15: 自定义模板 / 触发预览 / 自动重试 / 队列优先级 ----------------

def _custom_template_payload(name="周报汇总"):
    return {
        "name": name,
        "summary": "收集周报并汇总成周报摘要",
        "description": "把各仓库周报整理成一份可分发摘要",
        "inputs": [
            {"key": "repo", "label": "仓库名称", "type": "text", "required": True},
            {"key": "notes", "label": "补充说明", "type": "textarea", "required": False},
        ],
        "steps": [
            {"id": "collect", "title": "收集周报", "prompt": "收集 {{repo}} 的本周周报",
             "acceptance": "列出全部周报要点", "requires_approval": False},
            {"id": "summary", "title": "汇总摘要", "prompt": "基于上一步汇总周报",
             "depends_on": ["collect"], "acceptance": "摘要可分发", "requires_approval": True},
        ],
    }


def test_custom_template_crud_and_task_creation(tmp_path):
    async def run():
        host, _sessions, sent, _calls = make_host(tmp_path)
        await host.start()
        # 内置模板不能保存覆盖 / 删除
        builtin = _custom_template_payload("照抄内置")
        builtin["id"] = "custom"
        await host.handle("business.template_save", {"template": builtin})
        ack = [m for m in sent if m["type"] == "business.ack" and m["command"] == "business.template_save"][-1]
        assert ack["ok"] is False and "内置模板" in ack["message"]
        await host.handle("business.template_delete", {"template_id": "meeting_followup"})
        ack = [m for m in sent if m["type"] == "business.ack" and m["command"] == "business.template_delete"][-1]
        assert ack["ok"] is False and "内置模板" in ack["message"]

        # 新建自定义模板（未知 id 按新建生成，不覆盖）
        payload = _custom_template_payload()
        payload["id"] = "tpl_not_exists"
        await host.handle("business.template_save", {"template": payload})
        ack = [m for m in sent if m["type"] == "business.ack" and m["command"] == "business.template_save"][-1]
        assert ack["ok"] is True and ack["template_id"].startswith("tpl_")
        tpl_id = ack["template_id"]
        tpl = host.store.get_template(tpl_id)
        assert tpl and tpl["name"] == "周报汇总" and tpl["steps_count"] == 2 and tpl["approval_steps"] == 1
        assert tpl["builtin"] is False

        # 非法模板被拒绝
        bad = _custom_template_payload("坏模板")
        bad["inputs"].append({"key": "repo", "label": "重复键", "type": "text"})
        await host.handle("business.template_save", {"template": bad})
        ack = [m for m in sent if m["type"] == "business.ack" and m["command"] == "business.template_save"][-1]
        assert ack["ok"] is False and "重复" in ack["message"]

        # 模板列表与自定义模板创建任务
        await host.handle("business.templates", {})
        state = [m for m in sent if m["type"] == "business.state"][-1]
        assert any(t["id"] == tpl_id and t["steps"] for t in state["templates"])
        await host.handle("business.save", {"task": {
            "template_id": tpl_id, "title": "第 50 周周报",
            "inputs": {"repo": "YoAi", "notes": "含桌面端"},
            "retry_max": 2, "retry_backoff_s": 30,
        }})
        ack = [m for m in sent if m["type"] == "business.ack" and m["command"] == "business.save"][-1]
        assert ack["ok"] is True and ack["task_id"]
        task_id = ack["task_id"]
        task = host.store.get(task_id)
        assert task.template_name == "周报汇总" and len(task.steps) == 2
        rendered = host._build_step_prompt(task, task.steps[0], 1, 2)
        assert "收集 YoAi 的本周周报" in rendered and "{{repo}}" not in rendered
        assert task.steps[1].requires_approval is True
        assert task.retry_max == 2 and task.retry_backoff_s == 30

        # 被任务引用时不能删除模板
        await host.handle("business.template_delete", {"template_id": tpl_id})
        ack = [m for m in sent if m["type"] == "business.ack" and m["command"] == "business.template_delete"][-1]
        assert ack["ok"] is False and "使用该模板" in ack["message"]
        await host.handle("business.delete", {"task_id": task_id})
        await host.handle("business.template_delete", {"template_id": tpl_id})
        ack = [m for m in sent if m["type"] == "business.ack" and m["command"] == "business.template_delete"][-1]
        assert ack["ok"] is True and host.store.get_template(tpl_id) is None
        await host.shutdown()

    asyncio.run(run())


def test_trigger_preview_and_manual_test_trigger(tmp_path):
    from datetime import datetime, timezone

    async def run():
        now = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)  # 上海 16:00
        host, sessions, sent, _calls = make_host(tmp_path, tick_s=0, clock=lambda: now)
        await host.start()
        # 定时触发预览：返回中文摘要与下次触发时间
        await host.handle("business.trigger_preview", {"trigger": {
            "kind": "schedule", "enabled": True,
            "schedule": {"kind": "daily", "time": "09:00", "tz": "Asia/Shanghai"},
        }})
        ack = [m for m in sent if m["type"] == "business.ack" and m["command"] == "business.trigger_preview"][-1]
        assert ack["ok"] is True and ack["trigger_kind"] == "schedule"
        assert "每天" in ack["trigger_text"] and ack["next_fire_at"].startswith("2026-12-21T09:00:00")
        # 非法配置返回 ok=false 而不是抛异常
        await host.handle("business.trigger_preview", {"trigger": {"kind": "weird"}})
        ack = [m for m in sent if m["type"] == "business.ack" and m["command"] == "business.trigger_preview"][-1]
        assert ack["ok"] is False and "未知触发方式" in ack["message"]
        # 手动任务无下次触发时间
        await host.handle("business.trigger_preview", {"trigger": {"kind": "manual"}})
        ack = [m for m in sent if m["type"] == "business.ack" and m["command"] == "business.trigger_preview"][-1]
        assert ack["ok"] is True and ack["trigger_kind"] == "manual" and ack["next_fire_at"] == ""

        # 测试触发：手动任务拒绝，事件任务入队并以 test 来源记录
        manual = _custom_task(host, "手动任务")
        await host.handle("business.trigger_test", {"task_id": manual.id})
        ack = [m for m in sent if m["type"] == "business.ack" and m["command"] == "business.trigger_test"][-1]
        assert ack["ok"] is False and "手动任务" in ack["message"]
        event_task = _custom_task(host, "事件任务", {
            "kind": "event", "enabled": True, "event": "app_started", "params": {},
        })
        sessions.agent_for(host.session_id).responder = ready_responder(host)
        await host.handle("business.trigger_test", {"task_id": event_task.id})
        ack = [m for m in sent if m["type"] == "business.ack" and m["command"] == "business.trigger_test"][-1]
        assert ack["ok"] is True and "测试触发" in ack["message"]
        await wait_until(lambda: host.store.get(event_task.id).status == "completed")
        done = host.store.get(event_task.id)
        assert done.runs[-1]["trigger"] == "test" and done.runs[-1]["trigger_label"] == "测试触发"
        await host.shutdown()

    asyncio.run(run())


def test_auto_retry_backoff_exhaustion_and_queue_priority(tmp_path):
    from collections import deque
    from datetime import datetime, timedelta, timezone

    async def run():
        now = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)
        host, sessions, _sent, _calls = make_host(tmp_path, tick_s=0, clock=lambda: now)
        await host.start()
        task = _custom_task(host, "会失败的任务")
        task.retry_max = 2
        task.retry_backoff_s = 30
        host.store.save(task)
        agent = sessions.agent_for(host.session_id)
        agent.responder = lambda prompt: [("error", {"message": "模型超时"}),
                                          ("done", {"final_text": "", "status": "failed"})]
        host.enqueue(task.id)
        await wait_until(lambda: host.store.get(task.id).status == "failed"
                         and host.store.get(task.id).retry_state.get("attempt") == 1)
        first = host.store.get(task.id)
        assert first.reason_code == "agent_error"
        assert first.retry_state["attempt"] == 1 and first.retry_state["max"] == 2
        assert first.retry_state["delay_s"] == 30
        due1 = datetime.fromisoformat(first.retry_state["next_retry_at"])
        assert due1 == now + timedelta(seconds=30)

        # 未到时间不重试，到时间后自动入队并从断点继续
        assert await host.tick_retries(now=now + timedelta(seconds=10)) == []
        assert await host.tick_retries(now=due1 + timedelta(seconds=1)) == [task.id]
        await wait_until(lambda: host.store.get(task.id).status == "failed"
                         and host.store.get(task.id).retry_state.get("attempt") == 2)
        second = host.store.get(task.id)
        assert second.retry_state["delay_s"] == 60  # 指数退避：30 * 2
        assert second.runs[-1]["trigger"] == "auto_retry"
        assert second.runs[-1]["trigger_label"] == "自动重试"
        due2 = datetime.fromisoformat(second.retry_state["next_retry_at"])
        assert await host.tick_retries(now=due2 + timedelta(seconds=1)) == [task.id]
        # 第 3 次失败超过上限：清空 retry_state，不再自动重试
        await wait_until(lambda: host.store.get(task.id).status == "failed"
                         and host.store.get(task.id).runs[-1]["trigger"] == "auto_retry"
                         and host.store.get(task.id).retry_state == {})
        exhausted = host.store.get(task.id)
        assert exhausted.reason_code == "agent_error" and len(exhausted.runs) == 3
        assert await host.tick_retries(now=due2 + timedelta(hours=2)) == []

        # 不可自动重试的失败类型不安排重试
        task2 = _custom_task(host, "驳回不重试")
        task2.retry_max = 3
        task2.status = "failed"
        assert host._schedule_auto_retry(task2, "approval_rejected") is False
        assert task2.retry_state == {}
        assert host._schedule_auto_retry(task2, "agent_error") is True
        assert task2.retry_state["attempt"] == 1 and task2.retry_state["delay_s"] == 60

        # 队列优先级：审批 > 手动/测试 > 定时/自动重试 > 事件
        host._queue = deque()
        for trig in ["event:im_message", "schedule", "manual", "test", "auto_retry", "approval"]:
            host._queue_push((trig, False, trig, 0))
        assert [it[2] for it in host._queue] == [
            "approval", "manual", "test", "schedule", "auto_retry", "event:im_message",
        ]
        await host.shutdown()

    asyncio.run(run())