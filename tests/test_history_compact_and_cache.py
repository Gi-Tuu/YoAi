"""历史分级驻留、guard 轮预装收敛与缓存友好工具顺序测试。"""

from __future__ import annotations

from typing import Any

import pytest
from yai_core import ModelResponse

from yoai.agent import YoAiAgent
from yoai.context_governor import (
    _OLD_ERROR_PLACEHOLDER,
    ContextGovernor,
    _summarize_old_assistant,
)
from yoai.models.call_ledger import current_purpose
from yoai.tool_router import route_tool_names


class _NonScriptModel:
    """非 ScriptedModel 精确类型，确保走 v2 工具路由。"""

    yai_multimodal = False

    async def achat(self, messages: list[dict[str, Any]], tools: Any = None, *, tier: str = "standard") -> ModelResponse:
        return ModelResponse(content="ok")


def _long_report(n: int) -> str:
    return (
        f"## 第 {n} 轮专题分析报告\n\n"
        f"结论：第 {n} 项方案的核心预算上限为 37,{n}00 元，重点约束是周六不安排正式会议。\n"
        + ("这是用来填充篇幅的说明性段落，解释背景与细节原因，不包含特殊关键指标。\n" * 24)
        + f"\n建议：后续落地按第 {n} 号清单执行，默认保存路径为 E:\\data\\plan_{n}.md。"
    )


def _multi_turn_messages(rounds: int = 10) -> list[dict[str, Any]]:
    msgs: list[dict[str, Any]] = [{"role": "system", "content": "系统提示"}]
    for i in range(rounds):
        msgs.append({"role": "user", "content": f"第 {i} 轮问题"})
        msgs.append({"role": "assistant", "content": _long_report(i)})
    msgs.append({"role": "user", "content": "当前最新问题"})
    return msgs


def test_old_assistant_summarized_but_recent_rounds_and_short_facts_kept() -> None:
    gov = ContextGovernor(history_assistant_compact=True, history_keep_full_rounds=3, old_assistant_max_chars=160)
    msgs = _multi_turn_messages(rounds=10)
    # 在旧区第 2 轮放一条短事实，在最近区（倒数第 2 轮）放一条长报告与报错
    msgs[4] = {"role": "assistant", "content": "我对花生过敏。"}
    msgs[-4] = {"role": "assistant", "content": _long_report(99)}
    msgs[-6] = {"role": "assistant", "content": "[模型网关错误] 请求过于频繁（429）：Too many requests"}
    msgs.insert(3, {"role": "assistant", "content": "[模型网关错误] 请求过于频繁（429）：Too many requests"})

    orig_snapshot = [dict(m) for m in msgs]
    out, stats = gov.govern(msgs)

    # 原列表未被修改
    assert msgs == orig_snapshot
    assert stats["changed"] is True
    assert stats["old_assistant_summarized"] >= 1
    assert stats["old_error_replies_compact"] == 1

    # 第 2 轮旧短事实原文保留
    assert any(m.get("content") == "我对花生过敏。" for m in out)
    # 最近 3 轮保护区内报错原样保留（防误删“我是说我修好了”的上下文）
    assert out[-6]["content"].startswith("[模型网关错误]")
    # 旧区网关报错收敛为短占位
    old_err = next(m for m in out if m.get("content") == _OLD_ERROR_PLACEHOLDER)
    assert old_err["role"] == "assistant"

    # 受保护的最近 3 轮长报告原文保留（user 消息“第 5 轮问题”之后到末尾的 assistant 长报告不动）
    idx_u5 = next(i for i, m in enumerate(out) if m["content"] == "第 5 轮问题")
    after_u5_long = [m for m in out[idx_u5:] if m.get("role") == "assistant" and "第 99 轮" in m.get("content", "")]
    assert len(after_u5_long) == 1 and len(after_u5_long[0]["content"]) > 350

    # 旧区首篇长报告被压缩，且包含关键预算数字（37,000）与主题词
    first_old_a = next(
        m for i, m in enumerate(out[:idx_u5])
        if m.get("role") == "assistant" and m.get("content") != "我对花生过敏。"
        and m.get("content") != _OLD_ERROR_PLACEHOLDER and m.get("content") != "系统提示"
        and i > 1
    )
    assert len(first_old_a["content"]) < 200
    assert "37," in first_old_a["content"] or "预算" in first_old_a["content"]


def test_history_compact_disabled_or_too_few_turns_is_noop() -> None:
    msgs = _multi_turn_messages(rounds=3)  # 3 个历史轮 + 当前轮，恰好在保护线内
    # 关闭开关：不压缩
    out1, _ = ContextGovernor(history_assistant_compact=False).govern(msgs)
    assert all(a["content"] == b["content"] for a, b in zip(msgs, out1))

    # 轮次不足（<= 保护轮数+当前轮）：不压缩历史报告
    out2, stats2 = ContextGovernor(history_assistant_compact=True, history_keep_full_rounds=3).govern(msgs)
    assert stats2["old_assistant_summarized"] == 0
    assert out2 == msgs or not stats2["changed"]


def test_summarize_old_assistant_preserves_numbers_and_order() -> None:
    text = (
        "本项目月度预算上限为 8800 元，超过必须审批。\n"
        + ("这里是一段较长的背景说明文字用来拉长度。" * 30) + "\n"
        "配置文件位于 config/settings.json，数据库端口是 5432。\n"
        + ("后续补充细节与注意事项的额外描述。" * 20) + "\n"
        "总之，默认使用轻量方案并优先保证数据一致性。"
    )
    s = _summarize_old_assistant(text, max_chars=160)
    assert len(s) <= 165
    assert "8800" in s
    assert s.endswith("…[旧轮要点]")


def test_guard_turn_does_not_expand_preloads_beyond_session_and_readonly(tmp_path) -> None:
    agent = YoAiAgent(_NonScriptModel(), data_dir=tmp_path, builtin_tools=True)
    main_names = route_tool_names(agent, "帮我搜一下蜜雪冰城主题曲叫什么")
    assert "web_search" in main_names

    tok = current_purpose.set("guard_self_check")
    try:
        guard_text = (
            "收尾自检：本轮执行了高风险操作。请用 shell 执行命令修改文件、git push 并创建文件，"
            "运行测试、修改数据库和代码以核对结果（字数拉长：执行命令/修改文件/创建目标/定时提醒）。"
        )
        guard_names = route_tool_names(agent, guard_text)
    finally:
        current_purpose.reset(tok)

    assert "file_read" in guard_names and "file_list" in guard_names
    # 主任务未预装的 shell_run / file_write 不应被自检提示词额外拉进来
    if "shell_run" not in main_names:
        assert "shell_run" not in guard_names
    if "file_write" not in main_names:
        assert "file_write" not in guard_names
    # guard 轮集合 <= 主任务集合 ∪ 只读核对核心工具
    assert guard_names <= (main_names | {"file_read", "file_list", "git_inspect"})


@pytest.mark.asyncio
async def test_fixed_catalog_and_append_only_registry_order(tmp_path) -> None:
    agent = YoAiAgent(_NonScriptModel(), data_dir=tmp_path, builtin_tools=True)
    reg = agent.core.registry
    cat = reg.catalog_text()
    assert "find_tools" in cat and "tools" in cat
    assert len(cat) < 300  # 固定短指引（含防幻觉铁律，约 254 字），不含全部工具逐条列表

    # 第 1 轮搜索 → 预装 web_search
    _ = [e async for e in agent.astream("帮我搜一下蜜雪冰城主题曲")]
    order1 = list(reg._tools.keys())
    assert "web_search" in order1
    cat1 = reg.catalog_text()

    # 第 2 轮换话题 → 预装 shell_run 等新工具
    _ = [e async for e in agent.astream("帮我执行命令看看系统版本")]
    order2 = list(reg._tools.keys())
    assert reg.catalog_text() == cat1 == cat

    # 第 1 轮已有工具的相对顺序完全不变，新工具只追加在末尾
    assert [n for n in order2 if n in set(order1)] == order1
    if "shell_run" in order2 and "shell_run" not in order1:
        new_pos = order2.index("shell_run")
        kept_positions = [order2.index(n) for n in order1]
        assert all(pos < new_pos for pos in kept_positions)


def test_old_summary_keeps_facts_over_boilerplate() -> None:
    """回归：长报告压缩不得让末句套话挤掉版本号/约束/预算等硬事实。"""
    text = (
        "# 周末团建与研发排期方案\n\n"
        "预算总上限定为 7,650 元，超出部分不予报销。\n"
        "第三条硬性约束：周日下午 3 点之后全员必须下线休息，严禁安排任何会议。\n"
        "数据与项目库固定使用 PostgreSQL 16.4 作为统一版本，测试与线上保持一致。\n\n"
        + ("关于「排期」的详细展开说明：在实际使用中需要结合场景理解边界，避免忽略前提条件。\n" * 10)
        + "注意边界条件与异常回退路径，保留可复核的证据记录。"
    )
    s = _summarize_old_assistant(text, 240)
    assert "7,650" in s
    assert "周日下午 3 点" in s
    assert "PostgreSQL 16.4" in s
    assert len(s) <= 240


def test_clean_outbound_tools_strips_empty_defaults_only() -> None:
    """出站 tools 只去非必填的空 default，保留数值默认值且不修改原 schema。"""
    from copy import deepcopy

    from yoai.models.gateway_provider import clean_outbound_tools

    tools = [{
        "type": "function",
        "function": {
            "name": "demo",
            "description": "demo",
            "parameters": {
                "type": "object",
                "properties": {
                    "q": {"type": "string"},
                    "tag": {"type": "string", "default": ""},
                    "topics": {"type": ["array", "null"], "default": None},
                    "limit": {"type": "integer", "default": 10},
                    "mode": {"type": "string", "default": "facts"},
                },
                "required": ["q"],
            },
        },
    }]
    orig = deepcopy(tools)
    cleaned = clean_outbound_tools(tools)
    props = cleaned[0]["function"]["parameters"]["properties"]
    assert "default" not in props["tag"]
    assert "default" not in props["topics"]
    assert props["limit"]["default"] == 10
    assert props["mode"]["default"] == "facts"
    assert tools == orig  # 原对象未被修改


def test_summary_number_fallback_preserves_unpicked_numbers() -> None:
    """摘要超出单句预算时，遗漏的端口号/版本号等数值仍兜底保留且总长度受控。"""
    text = (
        "方案总体结论：采用分阶段灰度发布，先内部验证再全量放开，整体推进保持稳健节奏。\n"
        "第一条说明：各小组按既定时间表完成联调，遇到问题先在群里同步沟通，不要阻塞他人进度。\n"
        "第二条说明：文档统一归档到共享目录并指定负责人跟进，每周五同步一次进度与风险清单。\n"
        "服务监听端口定为 54321，接口版本锁定 v2.7.3，单实例内存上限 8192MB。"
    )
    s = _summarize_old_assistant(text, 120)
    assert len(s) <= 120
    assert "54321" in s and "2.7.3" in s
