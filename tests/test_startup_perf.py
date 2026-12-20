"""启动与运行时性能优化回归：延迟导入 / 延迟加载 / 历史读缓存 / 无谓落盘。"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def _run_py(code: str) -> str:
    env = os.environ.copy()
    # 子进程不会继承 conftest 注入的 sys.path，显式把 Core/src 传下去
    spec = importlib.util.find_spec("yai_core")
    if spec is not None and spec.origin:
        core_src = str(Path(spec.origin).resolve().parent.parent)
        env["PYTHONPATH"] = os.pathsep.join(
            part for part in (core_src, env.get("PYTHONPATH", "")) if part)
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
        timeout=60, env=env,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def test_package_lazy_exports_do_not_eagerly_load_heavy_modules():
    code = (
        "import sys; sys.path.insert(0, 'src');"
        "import yoai, yoai.models, yoai.mcp, yoai.adapters;"
        "assert 'yoai.agent' not in sys.modules, 'import yoai 触发了 agent 导入';"
        "assert 'yoai.models.openai_compat_adapter' not in sys.modules;"
        "assert 'yoai.models.responses_adapter' not in sys.modules;"
        "assert 'yoai.mcp.http_client' not in sys.modules;"
        "assert 'yoai.adapters.registry' not in sys.modules;"
        "from yoai import YoAiAgent;"
        "assert YoAiAgent.__name__ == 'YoAiAgent';"
        "assert 'yoai.agent' in sys.modules;"
        "from yoai.models import OpenAICompatAdapter;"
        "assert OpenAICompatAdapter.__name__ == 'OpenAICompatAdapter';"
        "from yoai.mcp import McpManager;"
        "assert McpManager.__name__ == 'McpManager';"
        "from yoai.adapters import ExternalAgentHub;"
        "assert ExternalAgentHub.__name__ == 'ExternalAgentHub';"
        "from yoai.channels import ChannelHost;"
        "from yoai.mcp import McpManager;"
        "from yoai.skills import SkillMarket, SkillStore;"
        "assert 'yoai.channels.transport' not in sys.modules;"
        "assert 'yoai.skills.ct' not in sys.modules;"
        "assert 'yoai.mcp.http_client' not in sys.modules;"
        "assert McpManager.__name__ == 'McpManager';"
        "print('ok')"
    )
    assert _run_py(code) == "ok"


def test_evolution_package_keeps_fingerprint_function_unshadowed():
    code = (
        "import sys; sys.path.insert(0, 'src');"
        "from yoai.evolution.fingerprint import fingerprint as sub_fn;"
        "from yoai.evolution import fingerprint, TaskFingerprint, EvolutionArchive;"
        "assert callable(fingerprint) and fingerprint is sub_fn;"
        "assert TaskFingerprint.__name__ == 'TaskFingerprint';"
        "print('ok')"
    )
    assert _run_py(code) == "ok"


def test_evidence_store_loads_lazily_and_keeps_existing_records(tmp_path):
    from yoai.evidence import EvidenceStore, ExecutionEvidence

    path = tmp_path / "evidence" / "evidence.json"
    first = EvidenceStore(path)
    assert first._loaded is False
    first.add(ExecutionEvidence.create(id="e1", task="任务一", sample_class="evolution"))
    assert path.exists()

    second = EvidenceStore(path)
    assert second._loaded is False          # 构造不解析 JSON
    assert second.count() == 1              # 首次访问才加载
    assert second._loaded is True
    second.add(ExecutionEvidence.create(id="e2", task="任务二", sample_class="evolution"))
    assert {e.id for e in EvidenceStore(path).query()} == {"e1", "e2"}


def test_evidence_store_corrupt_file_isolated_on_first_access(tmp_path):
    from yoai.evidence import EvidenceStore

    path = tmp_path / "evidence" / "evidence.json"
    path.parent.mkdir(parents=True)
    path.write_text("{坏的", encoding="utf-8")
    store = EvidenceStore(path)
    assert path.exists()                    # 构造不触碰文件
    assert store.count() == 0
    assert path.with_suffix(".json.corrupt").exists()


def test_feedback_store_loads_lazily(tmp_path):
    from yoai.evidence import FeedbackSignal, FeedbackStore

    first = FeedbackStore(tmp_path)
    assert first._loaded is False
    first.add(FeedbackSignal(id="f1", evidence_id="e1", run_id="r1", session_id="s1",
                             kind="helpful", polarity=1))
    second = FeedbackStore(tmp_path)
    assert second._loaded is False
    assert second.count() == 1
    second.add(FeedbackSignal(id="f2", evidence_id="e2", run_id="r2", session_id="s1",
                              kind="helpful", polarity=1))
    assert {s.id for s in FeedbackStore(tmp_path).list()} == {"f1", "f2"}


def test_inflight_clean_restart_does_not_rewrite_file(tmp_path):
    from yoai.inflight import InflightTurns

    t = InflightTurns(tmp_path)
    path = tmp_path / "runs" / "inflight.json"
    assert not path.exists()                # 空启动不创建/不 fsync
    t.start("r1", task_id="t1", session_id="s1", session_name="新会话", user_input="你好")
    t.finish("r1")
    before = path.stat().st_mtime_ns
    time.sleep(0.02)
    InflightTurns(tmp_path)                 # 干净重启：无 running、无裁剪变化
    assert path.stat().st_mtime_ns == before


def test_conversation_memory_caches_raw_history_and_invalidates(tmp_path):
    from yai_core.memory.inmemory import InMemoryStore
    from yai_core.types import ChatMessage
    from yoai.conversation_actions import ConversationActions, ConversationMemory

    class CountingStore(InMemoryStore):
        def __init__(self):
            super().__init__()
            self.history_reads = 0

        def history(self):
            self.history_reads += 1
            return super().history()

    actions = ConversationActions(tmp_path)
    store = CountingStore()

    async def scenario():
        await store.append_history(ChatMessage(role="user", content="hi"))
        memory = ConversationMemory(store, actions, "s1")
        reads_after_seed = store.history_reads

        first = memory.history_full()
        second = memory.history_full()
        assert len(first) == 1 and len(second) == 1
        assert store.history_reads == reads_after_seed + 1   # 两次读取命中缓存
        first.clear()
        assert len(memory.history_full()) == 1               # 外部改副本不污染缓存

        await memory.append_history(ChatMessage(role="assistant", content="yo"))
        assert len(memory.history()) == 2                    # 写入后缓存失效
        assert store.history_reads == reads_after_seed + 2

        await memory.clear()
        assert memory.history_full() == []
        assert store.history_reads == reads_after_seed + 3

    asyncio.run(scenario())