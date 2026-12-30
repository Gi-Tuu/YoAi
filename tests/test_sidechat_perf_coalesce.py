"""临时对话流式性能回归：delta 40ms 合并保证顺序与全文不丢；关闭等待流式任务退出后再关内存库。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "src"))
sys.path.insert(0, str(_ROOT / "apps" / "desktop-tauri" / "runtime"))

import yoai_runtime  # noqa: E402


def _make_rt(monkeypatch, stream_factory):
    rt = yoai_runtime.Runtime()
    main_msgs = []
    main_mem = SimpleNamespace(history=lambda: list(main_msgs))
    rt.agent = SimpleNamespace(core=SimpleNamespace(memory=main_mem), _data_dir=None, model=None)
    rt.sessions = SimpleNamespace(
        current=SimpleNamespace(id="s1", name="主会话", project_id=""),
        _agent_kwargs={},
    )
    stores = []

    def fake_create(self, store, policy, channel, *, session_tag):
        stores.append(store)

        async def _gen():
            async for item in stream_factory():
                yield item

        agent = SimpleNamespace(
            core=SimpleNamespace(policy=policy, executor=SimpleNamespace(policy=policy)),
            astream=lambda _text: _gen(),
        )
        return agent

    monkeypatch.setattr(yoai_runtime.Runtime, "_create_sidechat_agent", fake_create)
    out: list[dict] = []

    async def fake_send(msg):
        out.append(msg)

    rt.send = fake_send  # type: ignore[method-assign]
    return rt, out, stores


def test_sidechat_deltas_coalesced_and_order_preserved(monkeypatch):
    pieces = [f"第{i}段文字。" for i in range(80)]
    full = "".join(pieces)

    def stream_factory():
        async def _events():
            for p in pieces:
                yield SimpleNamespace(type="delta", data={"text": p})
            yield SimpleNamespace(type="done", data={"final_text": full})
        return _events()

    rt, out, _stores = _make_rt(monkeypatch, stream_factory)

    async def scenario():
        await rt.handle({"type": "sidechat.open"})
        await rt.handle({"type": "sidechat.send", "input": "测试合并"})
        for _ in range(100):
            if not rt._sc_busy:
                break
            await asyncio.sleep(0.02)
        await rt.handle({"type": "sidechat.close"})

    asyncio.run(scenario())

    deltas = [(i, m) for i, m in enumerate(out) if m.get("type") == "sidechat.delta"]
    joined = "".join(d["text"] for _, d in deltas)
    assert joined == full
    assert len(deltas) < len(pieces), f"80 个片段应被合并，实际发出 {len(deltas)} 条 delta"
    # 最后一条 delta 必须早于最终携带完整 turns 的 sidechat.state（不能迟到后二次拼接）
    done_states = [i for i, m in enumerate(out)
                   if m.get("type") == "sidechat.state" and m.get("turns") and m["turns"][0].get("a") == full]
    assert done_states and deltas[-1][0] < done_states[-1]


def test_sidechat_close_awaits_task_exit_before_store_close(monkeypatch):
    order: list[str] = []

    def stream_factory():
        async def _events():
            try:
                yield SimpleNamespace(type="delta", data={"text": "开头"})
                while True:
                    await asyncio.sleep(0.2)
            except asyncio.CancelledError:
                raise
            finally:
                order.append("task_exited")
        return _events()

    rt, out, stores = _make_rt(monkeypatch, stream_factory)

    async def scenario():
        await rt.handle({"type": "sidechat.open"})
        store = stores[0]
        orig_close = store.close

        def wrapped_close():
            order.append("store_closed")
            orig_close()

        store.close = wrapped_close  # type: ignore[method-assign]
        await rt.handle({"type": "sidechat.send", "input": "长任务"})
        await asyncio.sleep(0.05)
        assert rt._sc_busy is True
        task = rt._sc_task
        assert task is not None and not task.done()
        await rt.handle({"type": "sidechat.close"})
        assert task.done()
        assert order == ["task_exited", "store_closed"]
        st = next(m for m in reversed(out) if m.get("type") == "sidechat.state")
        assert st["open"] is False and st["turns"] == []

    asyncio.run(scenario())
