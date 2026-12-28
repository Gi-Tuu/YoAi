"""runtime_workbench.py IPC 分发、请求-响应与变更广播测试（隔离临时目录，不碰真实数据）。"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "apps" / "desktop-tauri" / "runtime"))

from runtime_workbench import RuntimeWorkbenchMixin  # noqa: E402
from yoai.workbench_store import WorkbenchStore  # noqa: E402


class FakeHost(RuntimeWorkbenchMixin):
    def __init__(self, store: WorkbenchStore):
        self._store_obj = store
        self.sent: list[dict] = []
        self.rebuilt = 0

    def _wb_store(self):
        return self._store_obj

    async def send(self, msg):
        self.sent.append(msg)

    async def _rebuild_main_model(self):
        self.rebuilt += 1
        return True


async def _pump(cond, timeout: float = 5.0):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if cond():
            return True
        await asyncio.sleep(0.05)
    return bool(cond())


@pytest.mark.skipif(__import__("os").name != "nt", reason="DPAPI 需要 Windows")
def test_ipc_request_reply_and_broadcast(tmp_path: Path) -> None:
    st = WorkbenchStore(
        data_dir=tmp_path / "wb-data",
        app_data_dir=tmp_path / "app-data",
        notes_flag=tmp_path / "notes.enabled",
        notes_dir=tmp_path / "no-notes",
        traffic_config_path=tmp_path / "traffic-cfg.json",
        traffic_snapshot_path=tmp_path / "traffic-snap.json",
    )
    st.traffic.refresh_async = lambda notify=True: False  # type: ignore[method-assign]
    host = FakeHost(st)

    from runtime_handle import RuntimeHandleMixin
    handle = RuntimeHandleMixin.handle

    async def _scenario():
        # 非本域命令返回 None
        assert await RuntimeWorkbenchMixin._handle_workbench_commands(
            host, {"type": "hello"}, "hello", "", "") is None

        # 1. 查询备忘（初始为空），验证 handle 分发能找到 workbench.request
        ok = await handle(host, {
            "type": "workbench.request", "ticket": "t1", "op": "memos.list", "args": {},
        })
        assert ok is True
        assert await _pump(lambda: any(m.get("type") == "workbench.reply" and m.get("ticket") == "t1" for m in host.sent))
        r1 = next(m for m in host.sent if m.get("ticket") == "t1")
        assert r1["ok"] is True and r1["data"]["items"] == []

        # 2. 写一条备忘 → 回 reply + 广播 workbench.changed（scope=memos）
        host.sent.clear()
        await handle(host, {
            "type": "workbench.request", "ticket": "t2", "op": "memos.save",
            "args": {"title": "IPC测试备忘", "body": "你好工作台"},
        })
        assert await _pump(lambda: any(m.get("type") == "workbench.reply" and m.get("ticket") == "t2" for m in host.sent))
        assert await _pump(lambda: any(m.get("type") == "workbench.changed" and m.get("scope") == "memos" for m in host.sent))

        # 3. 智能体工具走同一 store 修改时同样触发广播
        host.sent.clear()
        from yoai.tools_workbench import set_workbench_store_provider, workbench_action
        set_workbench_store_provider(lambda: st)
        try:
            workbench_action(action="memo_save", name="智能体写入备忘", content="来自工具")
        finally:
            set_workbench_store_provider(None)
        assert await _pump(lambda: any(m.get("type") == "workbench.changed" and m.get("scope") == "memos" for m in host.sent))

        # 4. 便利贴未开启时 board 返回 enabled=False 而不报错
        await handle(host, {
            "type": "workbench.request", "ticket": "t3", "op": "notes.board", "args": {},
        })
        assert await _pump(lambda: any(m.get("ticket") == "t3" for m in host.sent))
        r3 = next(m for m in host.sent if m.get("ticket") == "t3")
        assert r3["ok"] is True and r3["data"]["enabled"] is False

        # 5. 未知 op 返回 ok=False 的中文错误
        await handle(host, {
            "type": "workbench.request", "ticket": "t4", "op": "not.exist", "args": {},
        })
        assert await _pump(lambda: any(m.get("ticket") == "t4" for m in host.sent))
        r4 = next(m for m in host.sent if m.get("ticket") == "t4")
        assert r4["ok"] is False and "未知" in r4["error"]

        # 等所有后台 task 收尾，避免 unclosed task 告警
        tasks = list(getattr(host, "_wb_tasks", ()))
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(_scenario())
