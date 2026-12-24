"""本轮 Token 优化批次测试（2026-12-24）：

1. 只读 shell 自检豁免 + 自检重查规模约束；
2. 历史落库旧知识/看板注入块清洗回归验证（确认既有机制持续有效）；
3. 旧工具结果可回读句柄覆盖与 URL 可读瘦身；
4. 非紧邻只读工具重复结果安全去重。
"""
from __future__ import annotations

import json

import pytest
from yai_core.types import ChatMessage

from yoai.context_governor import ContextGovernor
from yoai.verification.self_check import (
    is_readonly_shell_command,
    self_check_prompt,
    should_self_check,
)


@pytest.mark.parametrize("cmd", [
    "ls -laR blender",
    "ls -la 2>&1 | Select-Object -First 20",
    "Get-ChildItem -Path src -Recurse",
    "dir /s",
    "cat README.md",
    "pwd",
    "git status --short",
    "git diff --stat",
])
def test_readonly_shell_positive(cmd: str) -> None:
    assert is_readonly_shell_command(cmd) is True


@pytest.mark.parametrize("cmd", [
    "ls > out.txt",
    "ls 2>&1 > out.log",
    "rm -rf build",
    "ls; Remove-Item a.txt",
    "ls && del b.txt",
    "python -c 'print(1)'",
    "npm test",
    "curl https://example.com",
    "git checkout main",
    "Get-Content a.txt | Set-Content b.txt",
    "Get-Content a.txt | ForEach-Object { $_ }",
    "ls | Out-File out.txt",
    "[System.IO.File]::WriteAllText('a', 'b')",
    "",
])
def test_readonly_shell_negative(cmd: str) -> None:
    assert is_readonly_shell_command(cmd) is False


def test_self_check_skips_pure_readonly_shell_only() -> None:
    # 旧默认行为（未传命令原文）不放松
    assert should_self_check(["shell_run"], "查完了") is True
    # 纯只读 shell 且次数齐全 → 豁免
    assert should_self_check(
        ["shell_run", "shell_run"], "查完了",
        shell_commands=["ls -la blender", "Get-ChildItem src"],
    ) is False
    # 少记一次命令（防漏记）→ 保守不豁免
    assert should_self_check(
        ["shell_run", "shell_run"], "查完了",
        shell_commands=["ls -la blender"],
    ) is True
    # 夹了一次写命令 → 不豁免
    assert should_self_check(
        ["shell_run", "shell_run"], "查完了",
        shell_commands=["ls -la blender", "echo hi > a.txt"],
    ) is True
    # 还用了其他高风险写工具 → 不豁免
    assert should_self_check(
        ["shell_run", "file_patch"], "改完了",
        shell_commands=["ls"],
    ) is True


def test_self_check_prompt_limits_recheck_scope() -> None:
    p = self_check_prompt(["file_patch", "shell_run"])
    assert "最多只调 1 个只读工具" in p
    assert "不要全量重跑" in p
    assert "退出码" in p and "如实说明未验证" in p and "不要只凭记忆" in p


@pytest.mark.parametrize("cmd", [
    'powershell -NoProfile -NonInteractive -Command "Get-Location; Get-ChildItem -Force | Select-Object Mode,Length,Name | Format-Table -AutoSize"',
    'powershell -NoProfile -Command "Get-ChildItem -Force"',
    'powershell -NoProfile -Command "Get-ChildItem -Force | Select-Object FullName"',
    'cmd /c dir /a',
    'cmd /c "dir /s"',
])
def test_readonly_wrapped_shell_positive(cmd: str) -> None:
    assert is_readonly_shell_command(cmd) is True


@pytest.mark.parametrize("cmd", [
    'cmd /c del a.txt',
    'cmd /c rd /s /q build',
    'powershell -NoProfile -Command "Get-ChildItem; Remove-Item a.txt"',
    'powershell -NoProfile -Command "Get-ChildItem | ForEach-Object { $_ }"',
    'powershell -NoProfile -Command "Get-ChildItem; $x = 1"',
    'powershell -EncodedCommand SQBFAFgA',
])
def test_readonly_wrapped_shell_negative(cmd: str) -> None:
    assert is_readonly_shell_command(cmd) is False


@pytest.mark.asyncio
async def test_history_write_still_strips_injected_prefix(tmp_path) -> None:
    from yai_core.memory import SqliteStore
    from yoai.conversation_actions import ConversationActions, ConversationMemory
    from yoai.history_persistence import (
        HistoryWritePolicy, clean_user_history_text, history_write_scope,
    )

    board_and_kb = "【任务板】待办 3 项\n\n【知识库】品牌规范摘要\n\n【当前请求】\n帮我写周报"
    assert clean_user_history_text(board_and_kb) == "帮我写周报"

    store = SqliteStore(tmp_path / "h.db", scope="s")
    try:
        mem = ConversationMemory(store, ConversationActions(tmp_path), "s")
        # 兜底清洗路径（无 contextvar）
        await mem.append_history(ChatMessage(role="user", content=board_and_kb))
        # policy user_override 路径（runtime 主轮）
        with history_write_scope(HistoryWritePolicy(user_override="干净原文")):
            await mem.append_history(ChatMessage(role="user", content=board_and_kb))
        rows = store.history()
        user_texts = [getattr(m, "content", "") for m in rows if getattr(m, "role", "") == "user"]
        assert user_texts == ["帮我写周报", "干净原文"]
    finally:
        store.close()


def test_governor_old_tool_stub_has_readable_handle_and_decoded_url(tmp_path) -> None:
    from yoai.models.call_ledger import current_session_id
    from yoai.tool_output_store import read_tool_output_slice

    long_url = "https://baike.baidu.com/item/%E8%9C%9C%E9%9B%AA%E5%86%B0%E5%9F%8E%E4%B8%BB%E9%A2%98%E6%9B%B2/123456"
    payload = {
        "query": "蜜雪冰城 主题曲",
        "succeeded": ["querit", "tavily"],
        "results": [
            {"title": f"蜜雪冰城主题曲_百度百科{i}", "url": long_url,
             "snippet": "你爱我我爱你蜜雪冰城甜蜜蜜 " * 12, "relevance": 1.0}
            for i in range(5)
        ],
    }
    raw_text = json.dumps(payload, ensure_ascii=False)
    assert 900 < len(raw_text) < 4000

    msgs = [{"role": "user", "content": "查主题曲"}]
    # 5 次不同查询工具，使第 1 条落在 keep_recent_tools=2 之外
    for i in range(5):
        tid = f"t{i}"
        name = "web_search" if i == 0 else "file_list"
        content = raw_text if i == 0 else (f"目录 {i} 文件列表\n" * 60)
        args = json.dumps({"q": f"查询{i}" if i == 0 else "x", "q_unused": i}, ensure_ascii=False)
        msgs.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": tid, "type": "function", "function": {"name": name, "arguments": args}}
        ]})
        msgs.append({"role": "tool", "tool_call_id": tid, "name": name, "content": content})

    gov = ContextGovernor(model_name="deepseek", slim_v2=True, keep_recent_tools=2, artifact_dir=tmp_path)
    tok = current_session_id.set("sess-gov-test")
    try:
        out, stats = gov.govern(msgs)
    finally:
        current_session_id.reset(tok)

    first_tool = out[2]["content"]
    assert "完整结果句柄:" in first_tool
    assert "%E8%9C%9C" not in first_tool
    assert "蜜雪冰城" in first_tool

    import re
    handle = re.search(r"完整结果句柄:([0-9a-f]{8}_[0-9a-f]{12})", first_tool).group(1)
    back = read_tool_output_slice(handle, "sess-gov-test", data_dir=tmp_path)
    assert back["ok"] is True
    assert back["content"] == raw_text
    assert stats["tool_results_folded"] >= 1


def test_governor_nonadjacent_readonly_dedup_and_write_invalidation() -> None:
    def build_msgs(middle_tool: str, third_override: str | None = None):
        raw_a = "<tool_output>\n" + ("alpha 文件列表内容\n" * 30) + "</tool_output>"
        raw_b = "<tool_output>\n" + ("beta 文件列表内容\n" * 30) + "</tool_output>"
        third_text = raw_a if third_override is None else third_override
        msgs = [{"role": "user", "content": "看目录"}]
        calls = [
            ("t1", "file_list", '{"path":"a"}', raw_a),
            ("t2", middle_tool, '{"path":"b"}', raw_b),
            ("t3", "file_list", '{"path":"a"}', third_text),
        ]
        for tid, name, args, content in calls:
            msgs.append({"role": "assistant", "content": "", "tool_calls": [
                {"id": tid, "type": "function", "function": {"name": name, "arguments": args}}
            ]})
            msgs.append({"role": "tool", "tool_call_id": tid, "name": name, "content": content})
        return msgs, raw_a

    # 非紧邻、同参数同结果、中间只有只读 file_list → 第 3 条折叠为复用提示并保留包装
    msgs, raw_a = build_msgs("file_list")
    gov = ContextGovernor(model_name="deepseek", max_tokens=200000, slim_v2=True, keep_recent_tools=1)
    out, st = gov.govern(msgs)
    assert "只读结果复用" in out[6]["content"]
    assert out[6]["content"].startswith("<tool_output>")
    assert st.get("duplicate_tool_calls_folded", 0) >= 1

    # 中间夹了 shell_run（非只读白名单）→ 不去重
    msgs2, _ = build_msgs("shell_run", raw_a)
    out2, _ = gov.govern(msgs2)
    assert "只读结果复用" not in out2[6]["content"]

    # 返回内容变了 → 不去重
    msgs3, _ = build_msgs("file_list", "<tool_output>\n完全不同的目录结果\n</tool_output>" * 10)
    out3, _ = gov.govern(msgs3)
    assert "只读结果复用" not in out3[6]["content"]


def test_run_fetch_normalizes_non_ascii_url(monkeypatch) -> None:
    import yoai.web_search as ws

    seen: dict[str, str] = {}

    def fake_local(url: str, timeout: float):
        seen["url"] = url
        return {"final_url": url, "title": "ok", "content": "正文内容", "extractor": "local"}

    monkeypatch.setattr(ws, "_fetch_local", fake_local)
    res = ws.run_fetch("https://example.com/wiki/蜜雪冰城", config={"jina_mode": "off"})
    assert res["ok"] is True
    assert seen["url"].isascii()
    assert "%E8%9C%9C%E9%9B%AA%E5%86%B0%E5%9F%8E" in seen["url"]
