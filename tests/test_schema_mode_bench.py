"""首轮 schema 收敛门禁（离线，固化进全量回归）。

通过 tools/schema_mode_bench.py 在真实 Core 循环（agent.astream）上对比 full / compact：
- compact 首轮工具 schema 字符数必须显著小于 full（比例 < 0.35）；
- compact 任务准确率不得低于 full，平均模型轮数不得增加。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import schema_mode_bench as smb  # noqa: E402


def test_compact_first_schema_shrinks_without_round_or_accuracy_loss():
    tasks = list(smb.TASKS)
    full = asyncio.run(smb.run_suite("full", None, tasks, concurrency=1))
    compact = asyncio.run(smb.run_suite("compact", None, tasks, concurrency=1))

    f, c = full["summary"], compact["summary"]
    assert f["accuracy"] == 1.0
    assert c["accuracy"] >= f["accuracy"]
    assert c["avg_rounds"] <= f["avg_rounds"]
    ratio = c["avg_first_schema_chars"] / f["avg_first_schema_chars"]
    assert ratio < 0.35, f"首轮 schema 缩减不足: ratio={ratio:.3f}"


def test_param_signature_hint_attached_on_argument_error(tmp_path, monkeypatch):
    from yai_core import ScriptedModel
    from yai_core.types import ModelResponse, ToolSpec
    from yoai.agent import YoAiAgent

    class _SubModel(ScriptedModel):
        pass

    agent = YoAiAgent(_SubModel([ModelResponse(content="ok")]), data_dir=tmp_path, builtin_tools=True)

    def demo_tool(q: str, size: int = 5) -> str:
        return f"q={q}"

    spec = ToolSpec(
        name="demo_param_tool", description="测试参数提示",
        input_schema={"type": "object", "properties": {"q": {"type": "string"}, "size": {"type": "integer"}}, "required": ["q"]},
        handler=demo_tool,
    )
    agent._all_tool_specs.append(spec)
    agent._apply_tool_filter("hi")

    # 故意传错参数名（query 而不是 q）触发 Core 参数校验失败
    _ev, ok, text = asyncio.run(agent.core.executor.execute("demo_param_tool", {"query": "hello"}))
    assert not ok
    assert "参数签名" in text and "q(必填)" in text
