"""YoAi 内置实操工具测试：文件读写白名单 + 联网。"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yai_core.tools.registry import ToolRegistry

from yoai.agent import YoAiAgent
from yoai.demo_model import DemoModel
from yoai.tools_builtin import builtin_tool_specs


def _executor(tmp_path: Path):
    agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "data",
                      temporal_memory=False, builtin_tools=True)
    return agent, agent.core.executor


def test_tool_registration(tmp_path):
    off = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "off", temporal_memory=False)
    on = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "on",
                   temporal_memory=False, builtin_tools=True)
    added = set(on.list_tools()) - set(off.list_tools())
    assert {"file_list", "file_read", "file_create", "file_patch",
            "web_search", "web_fetch"}.issubset(added)
    # off = 12 原有能力 + 4 新增（now/forget_fact/recent_events/forget_event，
    # 2026-11-24）+ 2 常驻 meta（list_tools/request_capability）
    # + 4 Skill 元工具（skill_list/load/run/resource_read，2026-11-26）
    # + 2 目标更新工具（set_goal_status/update_goal_steps，2026-12-09）
    # + 2 子代理（spawn_agent/spawn_agents，2026-12-12）
    # + 6 知识库工具（原 kb_search/kb_get/...，2026-12-19）→ 知识只读合并为 kb_query 后 5 个
    # 工具合并（2026-12-21）：记忆只读 7→1（memory_query）、Skill 读取 3→1（skill）→ 37-6-2=29
    # 第二批安全合并：kb_search/kb_get→kb_query → 28
    # 第三批安全合并：kb写3→1（-2）、file_ro 2→1（-1）、task_plan写2→1（-1）→ 24
    # 阶段 2C 新增只读句柄回读工具 read_tool_output → 25
    assert len(off.list_tools()) == 25
    assert {"skill", "skill_run"}.issubset(set(off.list_tools()))


def test_file_write_read_and_gate(tmp_path):
    # 用独立 root，避免测试污染真实 workspace（Core 电池是成功即写盘）
    agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "data2",
                      temporal_memory=False, builtin_tools=False)
    from yoai.tools_builtin import builtin_tool_specs as _specs
    agent.core.register_tools(_specs(tmp_path / "ws"))
    ex = agent.core.executor

    async def run():
        _, ok, out = await ex.execute("file_create", {
            "path": "notes/hello.txt", "content": "你好 YoAi"})
        assert ok, out
        _, ok, out = await ex.execute("file_read", {"path": "notes/hello.txt"})
        assert ok and "你好 YoAi" in out, out
        # 根目录文件与新建子目录现在都可写（不再卡死旧的已存在子目录白名单）
        _, ok, out = await ex.execute("file_create", {
            "path": "root_draw.svg", "content": "<svg/>"})
        assert ok, out
        _, ok, out = await ex.execute("file_create", {
            "path": "output/sub/report.json", "content": "{}"})
        assert ok, out
        # 工作区内绝对路径自动转相对路径（含盘符冒号也能写）
        abs_in = (tmp_path / "ws" / "output" / "abs_ok.txt").resolve()
        _, ok, out = await ex.execute("file_create", {
            "path": str(abs_in), "content": "abs ok"})
        assert ok and abs_in.read_text(encoding="utf-8") == "abs ok", out
        _, ok, out = await ex.execute("file_read", {"path": str(abs_in)})
        assert ok and "abs ok" in out, out
        # 越界写（.. 逃逸、工作区外绝对路径）必须被严格拒绝
        _, ok, out = await ex.execute("file_create", {
            "path": "../escape.txt", "content": "不该成功"})
        assert not ok, out
        abs_out = (tmp_path / "outside_abs.txt").resolve()
        _, ok, out = await ex.execute("file_create", {
            "path": str(abs_out), "content": "不该成功"})
        assert not ok and not abs_out.exists(), out
    asyncio.run(run())
    agent.core.shutdown() if hasattr(agent.core, "shutdown") else None


def test_specs_have_gate_for_writes():
    specs = {s.name: s for s in builtin_tool_specs()}
    assert specs["file_create"].governance.gate is not None
    assert specs["file_patch"].governance.gate is not None
    # 读工具不额外挂 gate（root + 符号链接防护由 filesystem 电池自身保证）
    assert specs["file_read"].governance.gate is None


def test_web_tools_real(tmp_path):
    """真实联网测试：两个工具都返回内容。"""
    agent, ex = _executor(tmp_path)

    async def run():
        _, ok, out = await ex.execute("web_search", {"q": "Python", "size": 2})
        assert ok and "results" in out, out[:200]
        _, ok, out = await ex.execute("web_fetch", {"url": "https://example.com"})
        assert ok and "Example Domain" in out, out[:200]
    asyncio.run(run())
