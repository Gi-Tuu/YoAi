"""子代理工具（spawn_agent）：隔离执行、深度封顶、权限继承、开关守护。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yai_core import EventType, ModelResponse, ScriptedModel, ToolCallRequest  # noqa: E402
from yai_core import ToolSpec  # noqa: E402

from yoai.agent import YoAiAgent  # noqa: E402
from yoai.subagent import (  # noqa: E402
    SUBAGENT_EXCLUDED_TOOLS, build_spawn_agent_spec, build_spawn_agents_spec,
    filter_subagent_specs, run_subagent_task, subagent_concurrency, subagent_enabled,
)


def _run_agent(agent, task):
    async def main():
        events = []
        async for event in agent.astream(task):
            events.append(event)
        return events
    return asyncio.run(main())


def test_filter_excludes_recursion_memory_writes_and_list_tools():
    specs = [SimpleNamespace(name=n) for n in
             ("spawn_agent", "spawn_agents", "remember_fact", "remember_event", "list_tools",
              "kb_remember", "kb_update", "kb_link", "kb_delete", "kb_search", "find_tools", "load_tools",
              "set_task_plan", "update_task_step", "get_task_plan", "file_read", "web_search")]
    assert [s.name for s in filter_subagent_specs(specs)] == ["kb_search", "file_read", "web_search"]
    assert SUBAGENT_EXCLUDED_TOOLS == {"spawn_agent", "spawn_agents", "remember_fact", "remember_event", "list_tools",
                                       "kb_remember", "kb_update", "kb_link", "kb_delete",
                                       "find_tools", "load_tools",
                                       "set_task_plan", "update_task_step", "get_task_plan",
                                       "mouse_action", "key_action", "window_action", "computer_batch", "computer_task"}


def test_subagent_enabled_env_switch(monkeypatch):
    monkeypatch.delenv("YOAI_SUBAGENT", raising=False)
    assert subagent_enabled() is True
    monkeypatch.setenv("YOAI_SUBAGENT", "0")
    assert subagent_enabled() is False


def test_run_subagent_task_returns_final_without_parent_context():
    async def main():
        return await run_subagent_task(
            ScriptedModel([ModelResponse(content="子任务结果")]), [], "做点事")
    result = asyncio.run(main())
    assert result["status"] == "ok"
    assert result["final_text"] == "子任务结果"
    assert result["tool_calls"] == []


def test_spawn_agent_end_to_end(tmp_path, monkeypatch):
    """主模型派子代理 → 子代理独立完成 → 结果文本回主上下文 → 主模型收尾。"""
    monkeypatch.delenv("YOAI_SUBAGENT", raising=False)
    model = ScriptedModel([
        ModelResponse(content="", tool_calls=[ToolCallRequest(
            id="c1", name="spawn_agent",
            arguments={"task": "数一下工作区有几个文件"})]),
        ModelResponse(content="工作区共有 3 个文件。"),          # 子代理的那次调用
        ModelResponse(content="已完成：工作区共 3 个文件。"),      # 主模型收尾
    ])
    agent = YoAiAgent(model=model, data_dir=tmp_path)
    assert "spawn_agent" in agent.list_tools()
    events = _run_agent(agent, "帮我看看工作区有多少文件")
    done = next(e for e in events if e.type == EventType.DONE)
    assert done.data["final_text"] == "已完成：工作区共 3 个文件。"
    # 子代理完成事件进事件流：前端可见、证据可归属
    sub_events = [e for e in events if getattr(e.type, "value", None) == "subagent_completed"]
    assert len(sub_events) == 1
    assert sub_events[0].data["status"] == "ok"
    assert "数一下工作区" in sub_events[0].data["task"]
    assert "工作区共有 3 个文件" in sub_events[0].data["final_preview"]


def _fake_host(model):
    return SimpleNamespace(model=model, _all_tool_specs=[], _policy=None,
                           _channel=None, _router=None)


def test_spawn_agents_runs_all_and_numbers_results():
    model = ScriptedModel([ModelResponse(content="结果甲"), ModelResponse(content="结果乙")])
    spec = build_spawn_agents_spec(lambda: _fake_host(model))
    out = asyncio.run(spec.handler(tasks=["任务一", {"task": "任务二", "context": "背景"}]))
    assert "[1]" in out and "[2]" in out
    assert "结果甲" in out and "结果乙" in out       # 并发次序不定，但两份都要回来
    assert "未经主流程验收" in out


def test_spawn_agents_validation_and_concurrency_cap(monkeypatch):
    monkeypatch.setenv("YOAI_SUBAGENT_CONCURRENCY", "2")
    assert subagent_concurrency() == 2
    monkeypatch.setenv("YOAI_SUBAGENT_CONCURRENCY", "99")
    assert subagent_concurrency() == 8              # 钳制在条数上限内
    spec = build_spawn_agents_spec(lambda: _fake_host(ScriptedModel([])))
    assert "非空数组" in asyncio.run(spec.handler(tasks=[]))
    assert "最多派 8" in asyncio.run(spec.handler(tasks=["x"] * 9))
    assert "缺少 task" in asyncio.run(spec.handler(tasks=["ok", {"context": "没任务"}]))

    class SlowModel:
        def __init__(self):
            self.current = 0
            self.peak = 0
        async def achat(self, messages, tools=None, *, tier="standard"):
            self.current += 1
            self.peak = max(self.peak, self.current)
            await asyncio.sleep(0.05)
            self.current -= 1
            return ModelResponse(content="ok")

    monkeypatch.setenv("YOAI_SUBAGENT_CONCURRENCY", "2")
    slow = SlowModel()
    spec = build_spawn_agents_spec(lambda: _fake_host(slow))
    out = asyncio.run(spec.handler(tasks=[f"任务{i}" for i in range(5)]))
    assert slow.peak == 2                            # 并发被信号量钉在上限
    assert out.count("✓ 完成") == 5


def test_collector_records_subagent_runs_into_evidence():
    """collector 从 subagent_completed 事件采集运行归属，落进证据 subagent_runs。"""
    from yoai.evidence.collector import ExecutionEvidenceCollector
    from yoai.evidence.models import SAMPLE_EVOLUTION
    c = ExecutionEvidenceCollector()
    c.observe(SimpleNamespace(
        type=SimpleNamespace(value="subagent_completed"),
        data={"task": "数文件", "status": "ok", "tool_calls": ["file_list"],
              "final_preview": "共 3 个", "errors": 0}))
    c.observe(SimpleNamespace(type=EventType.DONE,
                              data={"status": "ok", "final_text": "已完成"}))
    ev = c.finish(session_id="s", task="看看文件", task_fingerprint="k",
                  fingerprint_tags=("files",), sample_class=SAMPLE_EVOLUTION,
                  expert_id=None, parent_id=None)
    assert ev.subagent_runs == ({"task": "数文件", "status": "ok",
                                 "tool_calls": ["file_list"], "final_preview": "共 3 个",
                                 "errors": 0},)
    # 落盘往返不丢（老记录缺该键时为空的兼容也在 create 默认值里）
    from yoai.evidence.models import ExecutionEvidence
    assert ExecutionEvidence.from_dict(ev.to_dict()).subagent_runs == ev.subagent_runs
    assert ExecutionEvidence.from_dict({"id": "old"}).subagent_runs == ()


def test_per_turn_spawn_cap_refuses_beyond_limit(tmp_path, monkeypatch):
    """单轮上限：超限的派发被文本拒绝（不真的跑子代理），计数按轮清零。"""
    monkeypatch.delenv("YOAI_SUBAGENT", raising=False)
    monkeypatch.setenv("YOAI_SUBAGENT_MAX_PER_TURN", "1")
    model = ScriptedModel([
        ModelResponse(content="", tool_calls=[ToolCallRequest(
            id="c1", name="spawn_agent", arguments={"task": "第一个子任务"})]),
        ModelResponse(content="子结果一"),
        ModelResponse(content="", tool_calls=[ToolCallRequest(
            id="c2", name="spawn_agent", arguments={"task": "第二个子任务"})]),
        ModelResponse(content="已收尾。"),
    ])
    agent = YoAiAgent(model=model, data_dir=tmp_path)
    events = _run_agent(agent, "派两个子代理")
    done = next(e for e in events if e.type == EventType.DONE)
    assert done.data["final_text"] == "已收尾。"
    sub_events = [e for e in events if getattr(e.type, "value", None) == "subagent_completed"]
    assert len(sub_events) == 1               # 第二次派发被上限拒绝，没跑子代理
    assert agent._subagent_turn_count == 1


def _init_git_repo(root: Path) -> bool:
    import shutil as _shutil
    import subprocess as _sp
    git = _shutil.which("git")
    if git is None:
        return False
    root.mkdir(parents=True, exist_ok=True)
    (root / "f.txt").write_text("内容A\n", encoding="utf-8")

    def run(*args):
        _sp.run([git, "-C", str(root), *args], check=True,
                capture_output=True, text=True)
    run("init", "-q")
    run("-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    run("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    return True


def test_spawn_agent_isolated_worktree_merges_patch(tmp_path, monkeypatch):
    """isolated=true：子代理在临时 worktree 里改文件，完成后补丁应用回主仓库，
    事件留痕 isolated/merged_files，临时副本清理。"""
    monkeypatch.delenv("YOAI_SUBAGENT", raising=False)
    monkeypatch.delenv("YOAI_SUBAGENT_WORKTREE", raising=False)
    repo = tmp_path / "repo"
    if not _init_git_repo(repo):
        return
    model = ScriptedModel([
        ModelResponse(content="", tool_calls=[ToolCallRequest(
            id="c1", name="spawn_agent",
            arguments={"task": "把 f.txt 的内容A改成内容B", "isolated": True})]),
        ModelResponse(content="", tool_calls=[ToolCallRequest(
            id="i1", name="patch_text",
            arguments={"path": "f.txt", "old_text": "内容A", "new_text": "内容B"})]),
        ModelResponse(content="已把 f.txt 改为内容B。"),       # 子代理终稿
        ModelResponse(content="已处理完。"),                    # 主模型收尾
    ])
    agent = YoAiAgent(model=model, data_dir=tmp_path / "data",
                      builtin_tools=True, workspace_root=tmp_path / "ws",
                      project_root=repo)
    events = _run_agent(agent, "派个隔离子代理改文件")
    assert "内容B" in (repo / "f.txt").read_text(encoding="utf-8")
    sub_events = [e for e in events if getattr(e.type, "value", None) == "subagent_completed"]
    assert len(sub_events) == 1
    assert sub_events[0].data["isolated"] is True
    assert sub_events[0].data["merged_files"] == ["f.txt"]
    assert "worktree" not in sub_events[0].data      # 成功合并后副本已清理
    import subprocess as _sp
    listing = _sp.run(["git", "-C", str(repo), "worktree", "list", "--porcelain"],
                      capture_output=True, text=True).stdout
    assert listing.count("worktree ") == 1           # 只剩主工作区


def test_spawn_agent_isolated_fallback_when_not_git(tmp_path, monkeypatch):
    """非 git 根：隔离不可用时回退主工作区直跑，事件如实标注 isolated=false。"""
    monkeypatch.delenv("YOAI_SUBAGENT", raising=False)
    model = ScriptedModel([
        ModelResponse(content="", tool_calls=[ToolCallRequest(
            id="c1", name="spawn_agent",
            arguments={"task": "随便看看", "isolated": True})]),
        ModelResponse(content="看完了。"),
        ModelResponse(content="收尾。"),
    ])
    agent = YoAiAgent(model=model, data_dir=tmp_path / "data2",
                      builtin_tools=True, workspace_root=tmp_path / "ws2",
                      project_root=tmp_path / "plain")
    events = _run_agent(agent, "派个子代理")
    sub_events = [e for e in events if getattr(e.type, "value", None) == "subagent_completed"]
    assert len(sub_events) == 1
    assert sub_events[0].data["isolated"] is False
    assert "git" in sub_events[0].data["isolation_note"]


def test_spawn_agent_returns_failure_text_not_exception(tmp_path, monkeypatch):
    """空 task：以结果文本说明，不炸执行器（收据不判失败）。"""
    monkeypatch.delenv("YOAI_SUBAGENT", raising=False)
    agent = YoAiAgent(model=ScriptedModel([ModelResponse(content="ok")]), data_dir=tmp_path)
    spec = build_spawn_agent_spec(lambda: agent)
    out = asyncio.run(spec.handler(task=""))
    assert "缺少 task" in out


def test_subagent_disabled_by_env(tmp_path, monkeypatch):
    monkeypatch.setenv("YOAI_SUBAGENT", "0")
    agent = YoAiAgent(model=ScriptedModel([ModelResponse(content="ok")]), data_dir=tmp_path)
    assert "spawn_agent" not in agent.list_tools()
    assert "spawn_agents" not in agent.list_tools()


def test_subagent_inherits_parent_permission_policy(tmp_path, monkeypatch):
    """只读档（deny_all 空白名单）下，子代理的写工具同样被拒——无权提权。"""
    monkeypatch.delenv("YOAI_SUBAGENT", raising=False)
    from yai_core.policy import AllowlistPolicy
    called = []

    def fake_write(path="x"):
        called.append(path)
        return "written"

    write_spec = ToolSpec(
        name="fake_write", description="fake write",
        input_schema={"type": "object", "properties": {"path": {"type": "string"}}},
        handler=fake_write)
    model = ScriptedModel([
        ModelResponse(content="", tool_calls=[ToolCallRequest(
            id="c1", name="spawn_agent", arguments={"task": "写个文件"})]),
        ModelResponse(content="", tool_calls=[ToolCallRequest(
            id="c2", name="fake_write", arguments={"path": "a.txt"})]),   # 子代理的调用
        ModelResponse(content="写不了。"),
        ModelResponse(content="已确认无法写入。"),
    ])
    # 白名单只放行 spawn_agent 本身：外层能派发，内层 fake_write 必须被同一策略拒
    agent = YoAiAgent(
        model=model, data_dir=tmp_path,
        policy=AllowlistPolicy(mode="deny_all", allowed={"spawn_agent"}),
        extra_tool_specs=[write_spec])
    events = _run_agent(agent, "派子代理去写个文件")
    assert called == []          # 子代理的写工具被同一策略拒绝，没执行
    done = next(e for e in events if e.type == EventType.DONE)
    assert done.data["final_text"] == "已确认无法写入。"
