"""工具调用韧性测试（2026-12-21）：失败恢复提示 + 渐进披露。"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest


import pytest as _pytest_for_v2_fixture


@_pytest_for_v2_fixture.fixture(autouse=True)
def _pin_legacy_disclosure_layer(monkeypatch):
    """本文件专测 tool_resilience 渐进披露层；路由 V2 由 test_stage2_context_optimizations.py 覆盖。"""
    monkeypatch.setenv("YOAI_TOOL_ROUTE_V2", "0")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yai_core import ToolSpec  # noqa: E402

from yoai.agent import YoAiAgent  # noqa: E402
from yoai.demo_model import DemoModel  # noqa: E402
from yoai.tool_resilience import (  # noqa: E402
    failure_guidance, install_focus_guard, is_transient_error, search_tool_specs, wrap_tool_spec,
)


def _spec(name: str, handler) -> ToolSpec:
    return ToolSpec(
        name=name,
        description=f"test {name}",
        input_schema={"type": "object", "properties": {}},
        handler=handler,
    )


def test_transient_retry_on_readonly_tool_succeeds(monkeypatch):
    monkeypatch.setenv("YOAI_TOOL_RESILIENCE", "1")
    monkeypatch.setenv("YOAI_TOOL_RETRY_ATTEMPTS", "2")
    monkeypatch.setenv("YOAI_TOOL_RETRY_DELAY", "0")
    calls = {"n": 0}

    def file_read():
        calls["n"] += 1
        if calls["n"] < 3:
            raise ConnectionError("temporary timeout")
        return "ok"

    wrapped = wrap_tool_spec(_spec("file_read", file_read))
    assert wrapped.handler() == "ok"
    assert calls["n"] == 3


def test_write_tool_never_retried_and_gets_guidance(monkeypatch):
    monkeypatch.setenv("YOAI_TOOL_RESILIENCE", "1")
    monkeypatch.setenv("YOAI_TOOL_RETRY_ATTEMPTS", "3")
    monkeypatch.setenv("YOAI_TOOL_RETRY_DELAY", "0")
    calls = {"n": 0}

    def file_create():
        calls["n"] += 1
        raise ConnectionError("connection reset")

    wrapped = wrap_tool_spec(_spec("file_create", file_create))
    with pytest.raises(RuntimeError) as exc_info:
        wrapped.handler()
    message = str(exc_info.value)
    assert calls["n"] == 1
    assert "已自动重试" not in message
    assert "不要重复调用" in message
    assert "临时性错误" in message


def test_non_transient_readonly_error_not_retried(monkeypatch):
    monkeypatch.setenv("YOAI_TOOL_RESILIENCE", "1")
    monkeypatch.setenv("YOAI_TOOL_RETRY_ATTEMPTS", "2")
    monkeypatch.setenv("YOAI_TOOL_RETRY_DELAY", "0")
    calls = {"n": 0}

    def file_read():
        calls["n"] += 1
        raise PermissionError("Permission denied")

    wrapped = wrap_tool_spec(_spec("file_read", file_read))
    with pytest.raises(RuntimeError) as exc_info:
        wrapped.handler()
    assert calls["n"] == 1
    assert "权限被拒绝" in str(exc_info.value)


def test_validation_error_guidance_mentions_schema():
    exc = ValueError("missing required field: path")
    guidance = failure_guidance("web_fetch", exc)
    assert "schema" in guidance
    assert "必填" in guidance
    assert is_transient_error(TimeoutError("timed out")) is True
    assert is_transient_error(ValueError("bad input")) is False


def test_async_tool_retry(monkeypatch):
    monkeypatch.setenv("YOAI_TOOL_RESILIENCE", "1")
    monkeypatch.setenv("YOAI_TOOL_RETRY_ATTEMPTS", "1")
    monkeypatch.setenv("YOAI_TOOL_RETRY_DELAY", "0")
    calls = {"n": 0}

    async def web_fetch():
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("timed out")
        return {"ok": True}

    wrapped = wrap_tool_spec(_spec("web_fetch", web_fetch))
    assert asyncio.run(wrapped.handler()) == {"ok": True}
    assert calls["n"] == 2


def test_resilience_can_be_disabled(monkeypatch):
    monkeypatch.setenv("YOAI_TOOL_RESILIENCE", "0")
    calls = {"n": 0}

    def web_search():
        calls["n"] += 1
        raise ConnectionError("connection reset")

    wrapped = wrap_tool_spec(_spec("web_search", web_search))
    with pytest.raises(ConnectionError):
        wrapped.handler()
    assert calls["n"] == 1


def test_disclosure_off_keeps_all_tools_and_find_tools_searches(tmp_path, monkeypatch):
    monkeypatch.setenv("YOAI_TOOL_DISCLOSURE", "0")
    agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "d",
                      temporal_memory=False, builtin_tools=True)
    agent._apply_tool_filter("")
    assert len(agent.list_tools()) > 25
    matches = search_tool_specs(agent, "读文件", limit=8)
    assert any(m["name"] in ("file_read", "file_list", "file_ro_inspect") for m in matches)
    out = json.loads(agent.core.registry.get("find_tools").handler("file_read", 5))
    assert any(m["name"] == "file_read" for m in out["matches"])


def test_disclosure_default_off_when_env_unset(tmp_path, monkeypatch):
    monkeypatch.delenv("YOAI_TOOL_DISCLOSURE", raising=False)
    agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "d0",
                      temporal_memory=False, builtin_tools=True)
    agent._apply_tool_filter("")
    visible = set(agent.list_tools())
    assert {"find_tools", "load_tools", "web_search", "file_read"} <= visible
    assert "blender_run" in visible


def test_disclosure_on_starts_small_and_load_tools_expands(tmp_path, monkeypatch):
    monkeypatch.setenv("YOAI_TOOL_DISCLOSURE", "1")
    agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "e",
                      temporal_memory=False, builtin_tools=True)
    agent._apply_tool_filter("")
    visible = set(agent.list_tools())
    assert {"find_tools", "load_tools", "web_search", "file_read", "request_capability"} <= visible
    assert "blender_run" not in visible
    listed = {x["name"]: x for x in json.loads(agent.core.registry.get("list_tools").handler())}
    assert listed["blender_run"]["requires_load"] is True
    assert listed["file_read"]["loaded"] is True
    out = json.loads(agent.core.registry.get("load_tools").handler("blender_run"))
    assert out["loaded"] == ["blender_run"]
    assert "blender_run" in set(agent.list_tools())
    assert agent.core.registry.has("blender_run")


def test_disclosure_unknown_load_reports_error(tmp_path, monkeypatch):
    monkeypatch.setenv("YOAI_TOOL_DISCLOSURE", "1")
    agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "f",
                      temporal_memory=False, builtin_tools=False)
    agent._apply_tool_filter("")
    out = json.loads(agent.core.registry.get("load_tools").handler("not_a_real_tool"))
    assert out["loaded"] == []
    assert out["unknown"] == ["not_a_real_tool"]
    assert "find_tools" in out["hint"]


def test_disclosure_preloads_hidden_tool_by_task_keywords(tmp_path, monkeypatch):
    monkeypatch.setenv("YOAI_TOOL_DISCLOSURE", "1")
    agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "p",
                      temporal_memory=False, builtin_tools=True)
    agent._apply_tool_filter("运行仓库测试，看看有没有失败的用例")
    assert "run_tests" in set(agent.list_tools())
    assert "blender_run" not in set(agent.list_tools())
    # 下一轮换成无关任务：预装载不应永久残留。
    agent._apply_tool_filter("帮我写一句简短的问候语")
    assert "run_tests" not in set(agent.list_tools())


def test_find_tools_auto_loads_hidden_matches(tmp_path, monkeypatch):
    monkeypatch.setenv("YOAI_TOOL_DISCLOSURE", "1")
    agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "a",
                      temporal_memory=False, builtin_tools=True)
    agent._apply_tool_filter("")
    assert "blender_run" not in set(agent.list_tools())
    out = json.loads(agent.core.registry.get("find_tools").handler("blender_run", 5))
    assert "blender_run" in out["auto_loaded"]
    assert any(m["name"] == "blender_run" and m["loaded"] for m in out["matches"])
    assert "blender_run" in set(agent.list_tools())


def test_disambiguation_hints_applied_to_confusable_tools(tmp_path, monkeypatch):
    monkeypatch.delenv("YOAI_TOOL_DISCLOSURE", raising=False)
    agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "h",
                      temporal_memory=False, builtin_tools=True)
    descs = {s.name: s.description for s in agent._all_tool_specs}
    assert "file_read" in descs["file_list"]
    assert "task_plan_update" in descs["get_task_plan"]
    assert "kb_query" in descs["memory_query"]
    assert descs["file_list"].count("file_read") >= 1


def test_focus_guard_pins_web_search_when_schema_focus_drops_it():
    """聚焦只选了别的工具时，护栏必须把 web_search 等基础工具补回来。"""
    specs = [_spec("web_search", lambda: "ok"), _spec("web_fetch", lambda: "ok"),
             _spec("file_read", lambda: "ok"), _spec("mcp_demo", lambda: "ok")]

    class _Registry:
        def has(self, name):
            return any(s.name == name for s in specs)

        def all(self):
            return specs

        def schemas_for(self, names):
            return [s.llm_schema() for s in specs if s.name in names]

    class _Loop:
        registry = _Registry()

        async def _focus_tool_schemas(self, task, tier_counts=None):
            return self.registry.schemas_for(["mcp_demo"]), ["mcp_demo"], {
                "mode": "focused", "reason": "selected", "selected": ["mcp_demo"],
            }

        def _with_meta_schemas(self, schemas):
            return schemas

    class _Core:
        def __init__(self):
            self._loop = _Loop()

    core = _Core()
    assert install_focus_guard(core) is True
    assert install_focus_guard(core) is False  # 幂等
    loop = core._loop
    schemas, names, decision = asyncio.run(loop._focus_tool_schemas("查资料", None))
    assert "mcp_demo" in names and "web_search" in names and "web_fetch" in names
    assert "file_read" in names
    selected = {s["function"]["name"] for s in schemas}
    assert {"web_search", "web_fetch", "file_read", "mcp_demo"} <= selected
    assert set(decision["yoai_pinned"]) == {"web_search", "web_fetch", "file_read"}
    assert "web_search" in decision["selected"]