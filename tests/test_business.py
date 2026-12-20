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
        assert agent.core.policy.allowed >= {"business_write_artifact", "business_list"}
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


def test_business_policy_boundaries():
    from yoai.scheduler.policy import UnattendedGate, allowed_set, is_never_allowed
    allowed = allowed_set()
    assert {"business_list", "business_get", "business_templates", "business_write_artifact"} <= allowed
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
