"""Plan / Goal 模式测试：模式提示、会话持久化、策略与迭代上限、斜杠指令。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "apps" / "desktop-tauri" / "runtime"))

from yai_core import ModelResponse, ScriptedModel  # noqa: E402
from yoai.agent_modes import build_mode_input, mode_catalog, normalize_mode  # noqa: E402
from yoai.session import Session, SessionManager  # noqa: E402


def test_mode_catalog_and_prompts():
    assert normalize_mode("PLAN") == "plan"
    assert normalize_mode("weird") == "normal"
    assert [m["id"] for m in mode_catalog()] == ["normal", "plan", "goal"]
    assert build_mode_input("修个 bug", "normal") == "修个 bug"
    plan = build_mode_input("修个 bug", "plan")
    assert "Plan 模式" in plan and "只读" in plan and "修个 bug" in plan
    goal = build_mode_input("修个 bug", "goal", active_goals=[
        {"title": "发布 v1", "status": "active", "steps": [{"text": "写测试", "done": True}, {"text": "打包", "done": False}]},
    ])
    assert "Goal 模式" in goal and "发布 v1" in goal and "写测试" in goal and "[ ] 打包" in goal


def test_session_agent_mode_persists(tmp_path):
    sm = SessionManager(tmp_path, model_factory=lambda: ScriptedModel([ModelResponse(content="ok")]))
    s = sm.create("t")
    assert s.agent_mode == "normal"
    assert sm.set_agent_mode(s.id, "plan") is True
    assert Session.from_dict(s.to_dict()).agent_mode == "plan"
    assert sm.set_agent_mode(s.id, "bad") is False
    # 重新加载索引仍保留
    sm2 = SessionManager(tmp_path, model_factory=lambda: ScriptedModel([ModelResponse(content="ok")]))
    assert sm2.get(s.id).agent_mode == "plan"


def _make_runtime(tmp_path, monkeypatch):
    import yoai_runtime as rt
    from yoai.user_config import UserConfig

    sm = SessionManager(
        tmp_path / "sessions",
        model_factory=lambda: ScriptedModel([ModelResponse(content="ok")]),
    )
    session = sm.create("t")
    UserConfig(tmp_path).set_permission(session.id, "full")
    r = rt.Runtime.__new__(rt.Runtime)
    r.sessions = sm
    r.scheduler = None
    r.seq = rt.Seq()
    r.tasks = {}
    r.model_options = {"m1": "模型一"}
    r.model_id = "m1"
    r.actions = None
    r.agent = sm.current_agent()
    r._sync_permission_for_session(r.agent)
    sent: list[dict] = []

    async def fake_send(msg):
        sent.append(msg)

    monkeypatch.setattr(rt, "_data_dir", lambda: tmp_path)
    monkeypatch.setattr(r, "send", fake_send)
    monkeypatch.setattr(r, "_push_snapshot", lambda: asyncio.sleep(0))
    monkeypatch.setattr(r, "_push_permission_state", lambda: asyncio.sleep(0))
    return rt, r, sent, session.id


def test_runtime_plan_goal_policy_and_iterations(tmp_path, monkeypatch):
    _rt, r, _sent, sid = _make_runtime(tmp_path, monkeypatch)
    loop = r.agent.core._loop
    original_iters = int(getattr(loop, "max_iters", 0) or 0)

    assert r._set_agent_mode("plan") is True
    assert r.agent.core.policy.mode == "deny_all"
    assert r.agent.core.executor.policy is r.agent.core.policy
    assert "write_file" not in r.agent.core.policy.allowed

    assert r._set_agent_mode("goal") is True
    # 离开 Plan 恢复会话保存的 full 档位，同时 Goal 抬高迭代上限
    assert r.agent.core.policy.mode == "allow_all"
    assert r.agent.core._loop.max_iters >= 24

    assert r._set_agent_mode("normal") is True
    assert r.agent.core._loop.max_iters == original_iters
    assert r.agent.core.policy.mode == "allow_all"


def test_runtime_mode_prompt_input_and_slash_commands(tmp_path, monkeypatch):
    _rt, r, sent, _sid = _make_runtime(tmp_path, monkeypatch)
    from yoai.commands import parse_command

    assert r._mode_prompt_input(r.agent, "hello") == "hello"
    r._set_agent_mode("plan")
    wrapped = r._mode_prompt_input(r.agent, "看一下仓库")
    assert "Plan 模式" in wrapped and "看一下仓库" in wrapped

    async def run(text):
        sent.clear()
        await r._run_slash_command("t1", "r1", parse_command(text), text)
        return {m["type"]: m for m in sent if m["type"] in ("final", "status")}

    out = asyncio.run(run("/goal"))
    assert r._current_agent_mode() == "goal"
    assert "Goal" in out["final"]["text"] and out["status"]["state"] == "done"
    out = asyncio.run(run("/status"))
    assert "工作模式：goal" in out["final"]["text"] and "窗口" in out["final"]["text"]
    out = asyncio.run(run("/mode plan"))
    assert r._current_agent_mode() == "plan" and "Plan" in out["final"]["text"]
    out = asyncio.run(run("/plan off"))
    assert r._current_agent_mode() == "normal" and "普通" in out["final"]["text"]
    out = asyncio.run(run("/mode nope"))
    assert "未知模式" in out["final"]["text"]
    out = asyncio.run(run("/mode"))
    assert "当前工作模式：normal" in out["final"]["text"]