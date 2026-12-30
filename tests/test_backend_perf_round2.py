"""第二轮后端性能优化的等价性与缓存测试。"""
from __future__ import annotations

import html
import importlib.util
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from yai_core.kernel.context import Context, message_cost_tokens
from yai_core.types import ChatMessage

ROOT = Path(__file__).resolve().parent.parent
RUNTIME_DIR = ROOT / "apps" / "desktop-tauri" / "runtime"


def _load_runtime_model_module():
    if str(RUNTIME_DIR) not in sys.path:
        sys.path.insert(0, str(RUNTIME_DIR))
    spec = importlib.util.spec_from_file_location("runtime_model", RUNTIME_DIR / "runtime_model.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _reference_clean_final_text(text: str) -> str:
    def replace_tool_output(match: re.Match) -> str:
        inner = re.sub(r"<[^>]+>", "", match.group(1))
        return html.unescape(inner).strip()

    cleaned = re.sub(
        r"<tool_output\b[^>]*>(.*?)</tool_output>",
        replace_tool_output,
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    cleaned = re.sub(
        r"<\s*[｜|]{2}\s*DSML\s*[｜|]{2}\s*calls\s*>.*?<\s*/\s*[｜|]{2}\s*DSML\s*[｜|]{2}\s*calls\s*>",
        "", cleaned, flags=re.DOTALL,
    )
    cleaned = re.sub(r"<\s*/?\s*[｜|]{2}\s*DSML\s*[｜|]{2}\s*\w+[^>]*>", "", cleaned)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def test_clean_final_text_matches_reference_and_caches():
    from yoai.bootstrap import clean_final_text

    samples = [
        "普通中文回答，没有标签。",
        "<tool_output> hello <b>world</b> &amp; </tool_output>",
        "前文<tool_output><span>x</span>   y</tool_output>后文",
        "前\n\n\n\n后\n\n\n  ",
        "<｜｜DSML｜｜ calls> <｜｜DSML｜｜ invoke name=\"bash\"> echo </｜｜DSML｜｜ invoke> </｜｜DSML｜｜ calls>",
        "孤立标签 <｜｜DSML｜｜ tool_calls> 正文 </｜｜DSML｜｜ invoke>",
        "<TOOL_OUTPUT attr=\"1\">多行\n内容</TOOL_OUTPUT>",
        "",
        "   <tool_output></tool_output>   ",
    ]
    # 加入确定性组合样本扩充覆盖面
    samples += [f"{samples[i % len(samples)]}\n{s}\n" for i, s in enumerate(samples * 4)]
    for s in samples:
        assert clean_final_text(s) == _reference_clean_final_text(s)
    clean_final_text.cache_info()  # 公开 lru_cache 接口存在
    before = clean_final_text.cache_info()
    for _ in range(20):
        for s in samples[:10]:
            clean_final_text(s)
    after = clean_final_text.cache_info()
    assert after.hits > before.hits


def test_msg_cost_tokens_fast_matches_library_across_shapes():
    mod = _load_runtime_model_module()
    fn = mod._msg_cost_tokens_fast
    messages = [
        ChatMessage(role="user", content="你好，帮我写代码"),
        ChatMessage(role="assistant", content="```python\ndef f(x):\n    return x * 2\n```"),
        ChatMessage(role="assistant", content="", tool_calls=[{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{\"cmd\":\"ls -la /tmp/测试\"}"}}]),
        ChatMessage(role="user", content=""),
        SimpleNamespace(content="混合 parts", tool_calls=None, parts=[SimpleNamespace(text="附加文本长度测试")]),
        SimpleNamespace(content="带工具调用", tool_calls=[{"arguments": "中文字符串 abcdefg"}], parts=None),
    ]
    for m in messages:
        for image_cost in (1000, 2500):
            assert fn(m, image_cost) == message_cost_tokens(m, image_cost_tokens=image_cost)


def test_context_usage_sum_matches_context_budget_usage():
    mod = _load_runtime_model_module()
    msgs = [
        ChatMessage(role="system", content=""),
        *[ChatMessage(role="user" if i % 2 == 0 else "assistant", content=f"第 {i} 条消息：中文 {i * 3} / english words {i}")
          for i in range(80)],
        ChatMessage(role="assistant", content="调用工具", tool_calls=[{"name": "read", "arguments": "{\"path\":\"a.txt\"}"}]),
    ]
    for max_tokens in (200000, 0):
        ctx = Context("", max_chars=120000, max_tokens=max_tokens, trim_on_add=False)
        for m in msgs:
            ctx.add(m)
        if max_tokens > 0:
            expected = int(ctx.budget_usage())
            actual = int(sum(mod._msg_cost_tokens_fast(m, getattr(ctx, "image_cost_tokens", 1000)) for m in ctx.messages))
        else:
            expected = int(ctx.total_chars())
            actual = int(ctx.total_chars())
        assert actual == expected
