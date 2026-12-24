"""B1 离线回放基座（2026-12-24，阶段 0）：零 API 测量上下文与工具 schema 开销。

用途：
- 用脚本化模型（ScriptedModel）回放典型场景，记录每次发给模型的真实 messages / tools；
- 量化工具 schema 总 token、系统提示 token、历史与工具结果 token 随轮次的膨胀曲线；
- 作为后续阶段（工具路由、工具结果存根、历史分级）前后对比的基线。

运行：
    python tools/context_replay_bench.py
    python tools/context_replay_bench.py --json output/context_replay_baseline.json
    python tools/context_replay_bench.py --compare output/context_replay_baseline.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(_ROOT / "src"), str(_ROOT / "apps" / "desktop-tauri" / "runtime")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# 禁止真实后台模型调用：回放全程只走脚本模型
os.environ.setdefault("YOAI_SUBAGENT", "0")

from yai_core.llm import ScriptedModel  # noqa: E402
from yai_core.types import ModelResponse, ToolCallRequest  # noqa: E402

_ENC = None
_TIKTOKEN_TRIED = False


def count_tokens(text: str) -> int:
    """优先用 tiktoken o200k_base（精确且跨语言稳定），缺失时回退字符启发式。"""
    global _ENC, _TIKTOKEN_TRIED
    if not text:
        return 0
    if not _TIKTOKEN_TRIED:
        _TIKTOKEN_TRIED = True
        try:
            import tiktoken
            _ENC = tiktoken.get_encoding("o200k_base")
        except Exception:  # noqa: BLE001
            _ENC = None
    if _ENC is not None:
        return len(_ENC.encode(text, disallowed_special=()))
    return max(1, int(len(text) * 0.55))


def messages_token_breakdown(messages: list[dict[str, Any]]) -> dict[str, int]:
    by_role: dict[str, int] = {}
    for m in messages or []:
        role = str(m.get("role") or "other")
        parts = []
        c = m.get("content")
        if isinstance(c, str):
            parts.append(c)
        elif isinstance(c, list):
            parts.append(json.dumps(c, ensure_ascii=False))
        for tc in (m.get("tool_calls") or []):
            parts.append(json.dumps(tc, ensure_ascii=False))
        tok = count_tokens("\n".join(parts))
        by_role[role] = by_role.get(role, 0) + tok
    return by_role


class RecordingScriptedModel(ScriptedModel):
    """脚本化模型 + 每次入参快照。"""

    def __init__(self, responses: list[ModelResponse], *, use_governor: bool | None = None) -> None:
        super().__init__(responses)
        self._script = list(responses)
        self.snapshots: list[dict[str, Any]] = []
        self._governor = None
        self._use_governor = (
            os.environ.get("YOAI_REPLAY_GOVERN", "1").strip().lower() not in ("0", "off", "false", "no")
            if use_governor is None else bool(use_governor)
        )
        if self._use_governor:
            from yoai.context_governor import ContextGovernor
            self._governor = ContextGovernor(model_name="deepseek")

    async def achat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
                    *, tier: str = "standard") -> ModelResponse:
        if self._governor is not None:
            messages, _gstats = self._governor.govern(messages, tools=tools)
        breakdown = messages_token_breakdown(messages)
        tools_chars = len(json.dumps(tools or [], ensure_ascii=False))
        tools_tokens = count_tokens(json.dumps(tools or [], ensure_ascii=False))
        total_prompt = sum(breakdown.values()) + tools_tokens
        self.snapshots.append({
            "tier": tier,
            "messages_count": len(messages or []),
            "tools_count": len(tools or []),
            "prompt_tokens": total_prompt,
            "tools_tokens": tools_tokens,
            "message_tokens_excl_tools": sum(breakdown.values()),
            "by_role": breakdown,
            "tools_chars": tools_chars,
        })
        if self._script:
            return self._script.pop(0)
        return ModelResponse(content="回放结束：完成。", tool_calls=None)


def _tool_resp(call_id: str, name: str, args: dict[str, Any]) -> ModelResponse:
    return ModelResponse(
        content="",
        tool_calls=[ToolCallRequest(id=call_id, name=name, arguments=args)],
    )


def _search_payload(round_idx: int) -> str:
    items = [
        {
            "title": f"第{round_idx}轮检索结果标题 {i}：相关条目与背景说明文字填充",
            "url": f"https://example.com/r{round_idx}/item{i}",
            "snippet": ("这是一段用于模拟真实搜索结果的摘要文本，包含若干中文描述、关键事实、"
                        "时间信息与来源说明，长度接近线上真实搜索结果摘要的两三百字量级。") * 4,
        }
        for i in range(8)
    ]
    return json.dumps({"query": f"测试主题 {round_idx}", "results": items}, ensure_ascii=False)


def _build_stub_specs(search_payload_fn) -> list[Any]:
    from yai_core import build_spec

    def web_search(query: str, count: int = 8) -> str:
        """联网搜索关键词，返回多源结果列表与摘要。count 为期望条数。"""
        return search_payload_fn(query)

    def file_read(path: str) -> str:
        """读取指定相对路径文件的文本内容。"""
        return ("def sample_function(x):\n    # 示例代码内容填充行\n    return x * 2\n" * 80)

    def file_patch(path: str, content: str) -> str:
        """把指定内容写入文件并返回修改状态。"""
        return json.dumps({"ok": True, "path": path, "bytes": len(content)})

    def shell_run(command: str) -> str:
        """在工作区执行命令并返回标准输出。"""
        return "pytest -q: 104 passed\n" + ("....................................\n" * 40)

    return [
        build_spec(web_search, name="web_search"),
        build_spec(file_read, name="file_read"),
        build_spec(file_patch, name="file_patch"),
        build_spec(shell_run, name="shell_run"),
    ]


class _NullKnowledge:
    def tool_specs(self, *args, **kwargs):
        return []

    def context_block(self, *args, **kwargs):
        return ""

    def list_entries(self, *args, **kwargs):
        return []


async def _run_agent_case(
    label: str,
    user_input: str,
    script: list[ModelResponse],
    *,
    history_turns: int = 0,
    stub_specs: list[Any] | None = None,
    prefill_seed: bool = False,
) -> dict[str, Any]:
    from yoai.agent import YoAiAgent
    from yai_core.policy.allowlist import AllowlistPolicy
    from yai_core.types import ChatMessage

    from yoai.conversation_actions import ConversationActions, ConversationMemory
    from yai_core.memory import SqliteStore

    with tempfile.TemporaryDirectory(prefix="yoai_replay_") as tmp:
        store = SqliteStore(Path(tmp) / "replay_hist.db", scope="replay")
        try:
            memory = ConversationMemory(store, ConversationActions(Path(tmp)), "replay")
            model = RecordingScriptedModel(script)
            agent = YoAiAgent(
                model=model,
                data_dir=Path(tmp),
                memory=memory,
                change_context={"session_id": "replay"},
                temporal_memory=False,
                builtin_tools=False,
                policy=AllowlistPolicy(allowed=[], mode="allow_all"),
                extra_tool_specs=stub_specs or [],
                knowledge=_NullKnowledge(),
            )
            # 测量该 agent 构建出来后在「无披露裁剪」与「有披露裁剪」下的真实可见 schema 规模
            agent._apply_tool_filter(label if prefill_seed else user_input)
            visible_tools_count = len(agent.core.registry.all())

            if history_turns > 0:
                for i in range(history_turns):
                    long_text = (
                        f"第{i+1}轮报告：当前模块已经完成初步检查，测试结果通过，"
                        "涉及文件改动包括配置更新、接口参数对齐、异常分支补充与日志字段补充。"
                        "下一步建议继续核对边界条件并补充回归用例，确保发布后行为稳定。"
                    ) * 3
                    await memory.append_history(ChatMessage(role="user", content=f"第{i+1}轮用户要求：检查模块 {i}"))
                    await memory.append_history(ChatMessage(role="assistant", content=long_text))

            async for _ in agent.astream(user_input):
                pass
        finally:
            store.close()

    per_call_prompt = [s["prompt_tokens"] for s in model.snapshots]
    final_snap = model.snapshots[-1] if model.snapshots else {}
    return {
        "label": label,
        "user_chars": len(user_input),
        "model_calls": len(model.snapshots),
        "per_call_prompt_tokens": per_call_prompt,
        "per_call_tools_counts": [s["tools_count"] for s in model.snapshots],
        "per_call_tools_tokens": [s["tools_tokens"] for s in model.snapshots],
        "cumulative_prompt_tokens": sum(per_call_prompt),
        "first_call_prompt_tokens": per_call_prompt[0] if per_call_prompt else 0,
        "final_call_prompt_tokens": per_call_prompt[-1] if per_call_prompt else 0,
        "final_call_tools_count": final_snap.get("tools_count", 0),
        "final_call_tools_tokens": final_snap.get("tools_tokens", 0),
        "visible_tools_at_init": visible_tools_count,
        "final_call_by_role": final_snap.get("by_role", {}),
        "first_call_by_role": model.snapshots[0]["by_role"] if model.snapshots else {},
    }


def measure_real_catalog_tokens() -> dict[str, Any]:
    """单独实例化全量内建工具目录（不运行、不联网），量出真实 schema 体积。"""
    from yoai.agent import YoAiAgent
    from yai_core.policy.allowlist import AllowlistPolicy
    from yoai.tool_resilience import tool_disclosure_enabled

    with tempfile.TemporaryDirectory(prefix="yoai_catalog_") as tmp:
        model = RecordingScriptedModel([ModelResponse(content="ok")])
        agent = YoAiAgent(
            model=model, data_dir=Path(tmp), temporal_memory=False,
            builtin_tools=True, policy=AllowlistPolicy(allowed=[], mode="allow_all"),
            knowledge=_NullKnowledge(),
        )
        all_specs = agent._all_tool_specs
        schemas = [
            {"type": "function", "function": {
                "name": s.name,
                "description": getattr(s, "description", "") or "",
                "parameters": getattr(s, "input_schema", None) or {
                    "type": "object", "properties": {}
                },
            }} for s in all_specs
        ]
        full_tokens = count_tokens(json.dumps(schemas, ensure_ascii=False))
        meta_names = {s.name for s in all_specs if s.name in ("list_tools", "load_tools", "find_tools")}
        core_names = {s.name for s in all_specs if s.name in (
            "kb_query", "kb_write", "remember_fact", "file_read", "file_list", "web_search",
            "shell_run", "run_python", "list_tools", "load_tools", "find_tools", "now",
        )}
        slim_names = meta_names | core_names
        slim_tokens = count_tokens(json.dumps(
            [s for s in schemas if s["function"]["name"] in slim_names],
            ensure_ascii=False,
        ))
        return {
            "disclosure_default_on": bool(tool_disclosure_enabled()),
            "full_tool_count": len(all_specs),
            "full_schema_tokens": full_tokens,
            "avg_schema_tokens_per_tool": round(full_tokens / max(1, len(all_specs))),
            "approx_slim_count": len(slim_names),
            "approx_slim_schema_tokens": slim_tokens,
        }


async def run_all() -> dict[str, Any]:
    catalog = measure_real_catalog_tokens()
    # 通过自定义 handler 让 web_search 每轮返回 8 条大 JSON
    from yai_core import build_spec
    counter = {"i": 0}

    def big_web_search(query: str, count: int = 8) -> str:
        counter["i"] += 1
        return _search_payload(counter["i"])

    def big_file_read(path: str) -> str:
        return json.dumps({"path": path, "content": ("x = 1  # 代码行示例\n" * 600)}, ensure_ascii=False)

    def big_shell_run(command: str) -> str:
        return ("line: test output detail 0123456789\n" * 120)

    def big_file_patch(path: str, content: str) -> str:
        return json.dumps({"ok": True, "path": path, "bytes": len(content)})

    s2_specs = [
        build_spec(big_web_search, name="web_search"),
        build_spec(big_file_read, name="file_read"),
        build_spec(big_shell_run, name="shell_run"),
        build_spec(big_file_patch, name="file_patch"),
    ]

    s3_script = []
    for i in range(5):
        s3_script.append(_tool_resp(f"r{i}a", "file_read", {"path": f"src/mod_{i}.py"}))
        s3_script.append(_tool_resp(f"r{i}b", "shell_run", {"command": "pytest -q"}))
        s3_script.append(_tool_resp(f"r{i}c", "file_patch", {"path": f"src/mod_{i}.py", "content": "print('ok')\n"}))
    s3_script.append(ModelResponse(content="修改并验证完成。"))

    search_seq = [
        _tool_resp(f"call_s{i}", "web_search", {"query": "蜜雪冰城 主题曲"})
        for i in range(6)
    ]
    search_seq.append(ModelResponse(content="搜索完成，蜜雪冰城主题曲是《甜蜜蜜》改编宣传曲。"))

    cases = [
        await _run_agent_case("s1_smalltalk_short", "😭", [ModelResponse(content="抱抱，怎么啦？")]),
        await _run_agent_case("s1_smalltalk_long_hist", "😭", [ModelResponse(content="抱抱，怎么啦？")], history_turns=20),
        await _run_agent_case("s2_search_6_rounds", "蜜雪冰城主题曲叫什么", search_seq, stub_specs=s2_specs),
        await _run_agent_case("s3_code_loop_15_calls", "检查并修复模块直到测试通过", s3_script, stub_specs=s2_specs),
    ]
    return {"catalog": catalog, "cases": cases}


def main() -> int:
    parser = argparse.ArgumentParser(description="B1 离线上下文与工具 schema 回放基座（零 API）")
    parser.add_argument("--json", help="把基线 JSON 写到指定路径")
    parser.add_argument("--compare", help="与指定基线 JSON 对比累计/末轮 prompt tokens")
    args = parser.parse_args()

    report = asyncio.run(run_all())
    print("=" * 72)
    print("真实工具目录体积：")
    c = report["catalog"]
    print(f"  默认渐进披露开启: {c['disclosure_default_on']} | 工具总数: {c['full_tool_count']}")
    print(f"  全量 schema 估算 tokens: {c['full_schema_tokens']:,}（均 {c['avg_schema_tokens_per_tool']} tok/工具）")
    print(f"  精简核心约 {c['approx_slim_count']} 个工具 tokens: {c['approx_slim_schema_tokens']:,}")
    print("-" * 72)
    for case in report["cases"]:
        print(f"[{case['label']}]")
        print(f"  模型调用 {case['model_calls']} 次 | 初始可见工具 {case['visible_tools_at_init']} 个")
        print(f"  末轮 tools schema tokens: {case['final_call_tools_tokens']:,} | 角色分布: {case['final_call_by_role']}")
        print(f"  首轮 prompt: {case['first_call_prompt_tokens']:,} → 末轮 prompt: {case['final_call_prompt_tokens']:,} tok")
        print(f"  累计 prompt（跨全部调用）: {case['cumulative_prompt_tokens']:,} tok")
        print(f"  各轮 prompt: {case['per_call_prompt_tokens']}")
        print(f"  各轮 tools 数: {case['per_call_tools_counts']} | tools tokens: {case['per_call_tools_tokens']}")

    if args.compare:
        old = json.loads(Path(args.compare).read_text(encoding="utf-8"))
        old_map = {x["label"]: x for x in old.get("cases", [])}
        print("-" * 72)
        print("与基线对比（累计 prompt tokens 变化率）：")
        for case in report["cases"]:
            prev = old_map.get(case["label"])
            if prev and prev["cumulative_prompt_tokens"]:
                delta = case["cumulative_prompt_tokens"] - prev["cumulative_prompt_tokens"]
                pct = delta * 100.0 / prev["cumulative_prompt_tokens"]
                print(f"  {case['label']}: {prev['cumulative_prompt_tokens']:,} → {case['cumulative_prompt_tokens']:,} ({pct:+.1f}%)")

    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写入基线文件: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
