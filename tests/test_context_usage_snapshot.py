"""回归：左下角 context_usage 必须按真实 loop 预算与压缩阈值计量，
不能再用临时 Context("") 默认 24000 字符 + trim_on_add=True 造成假 99% 满提示。
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

_TAURI = Path(__file__).resolve().parents[1] / "apps" / "desktop-tauri" / "runtime"
if str(_TAURI) not in sys.path:
    sys.path.insert(0, str(_TAURI))


def _build_snapshot_rt(tmp_path: Path, messages, *, max_tokens: int, max_chars: int, policy):
    import yoai_runtime
    from yai_core.types import ChatMessage  # noqa: F401

    mem = SimpleNamespace(
        history=lambda: list(messages),
        history_with_indices=lambda: list(enumerate(messages)),
        ui_history_with_indices=lambda: list(enumerate(messages)),
        history_full=lambda: list(messages),
    )
    loop = SimpleNamespace(
        context_max_tokens=max_tokens,
        context_max_chars=max_chars,
        compaction_policy=policy,
    )
    agent = SimpleNamespace(
        core=SimpleNamespace(memory=mem, _loop=loop, policy=None),
        context=SimpleNamespace(list_all=lambda: {}),
        goals=SimpleNamespace(list_goals=lambda journey=True: []),
        last_write_stats=lambda: {},
        list_tools=lambda: [],
        _context_max_tokens=max_tokens,
        _context_max_chars=max_chars,
        _compaction_policy=policy,
        _context_model_name="dots3-note-prev",
        _context_window_tokens=524288,
        _context_budget_source="model_window",
    )
    rt = yoai_runtime.Runtime.__new__(yoai_runtime.Runtime)
    rt.agent = agent
    rt.sessions = SimpleNamespace(list_sessions=lambda: [], current=None)
    rt.registry = {}
    rt.evidence_store = None
    rt.file_changes = None
    rt.thinking_store = None
    rt.checkpoints = None
    rt.model_id = "dots"
    rt.model_options = {}
    rt.projects = None
    rt.inflight = None
    rt.run_trace_store = None
    return rt


def test_token_usage_uses_real_trigger_threshold_not_24000(tmp_path):
    from yai_core.types import ChatMessage
    from yai_core.kernel.compaction import CompactionPolicy

    policy = CompactionPolicy.from_context_window(120000, keep_recent_rounds=3, hard_ratio=0.85, target_ratio=0.5)
    from dataclasses import replace
    policy = replace(policy, max_tokens=356515)
    # 历史总字符 ~60,000（远超旧默认 24,000）
    msgs = [ChatMessage(role="user", content="x" * 30000), ChatMessage(role="assistant", content="y" * 30000)]
    rt = _build_snapshot_rt(tmp_path, msgs, max_tokens=419430, max_chars=120000, policy=policy)
    snap = rt._snapshot()
    cu = snap["context_usage"]
    assert cu["unit"] == "tokens"
    assert cu["limit"] == 356515
    assert 0 < cu["used"] < 60000
    assert snap["context_budget"]["window_tokens"] == 524288


def test_char_usage_not_clipped_by_24000_and_uses_policy_hard_max(tmp_path):
    from yai_core.types import ChatMessage
    from yai_core.kernel.compaction import CompactionPolicy

    policy = CompactionPolicy.from_context_window(120000, keep_recent_rounds=3, hard_ratio=0.85, target_ratio=0.5)
    assert policy.hard_max_chars == 102000
    # 4 轮共 50,000 字符
    msgs = [
        ChatMessage(role="user", content="a" * 12500),
        ChatMessage(role="assistant", content="b" * 12500),
        ChatMessage(role="user", content="c" * 12500),
        ChatMessage(role="assistant", content="d" * 12500),
    ]
    rt = _build_snapshot_rt(tmp_path, msgs, max_tokens=0, max_chars=120000, policy=policy)
    cu = rt._snapshot()["context_usage"]
    assert cu["unit"] == "chars"
    assert cu["limit"] == 102000
    assert cu["used"] >= 50000  # 旧实现会被 min(total_chars, 24000) 截成 24000


def test_token_usage_fallback_when_policy_has_no_max_tokens(tmp_path):
    from yai_core.types import ChatMessage

    msgs = [ChatMessage(role="user", content="你好世界")]
    rt = _build_snapshot_rt(tmp_path, msgs, max_tokens=100000, max_chars=120000, policy=None)
    cu = rt._snapshot()["context_usage"]
    assert cu["unit"] == "tokens"
    assert cu["limit"] == 85000  # 100000 * 0.85
