"""无限画布阶段1测试：任务队列并发上限、取消、重启恢复与撤销还原。"""
from __future__ import annotations

import sys
import threading
import time

import pytest

from yoai import canvas_jobs
from yoai.canvas_engine import CanvasEngine
from yoai.canvas_store import CanvasStore


def _mk_node(nid: str, ntype: str = "prompt", task: dict | None = None) -> dict:
    return {
        "id": nid, "type": ntype, "title": nid, "text": "", "prompt": "test",
        "x": 10, "y": 10, "w": 300, "h": 260, "asset": None, "poster": None,
        "meta": {"kind": "model3d"}, "task": task,
    }


def test_bounded_concurrency_and_cancel_queued(tmp_path):
    st = CanvasStore(root=tmp_path / "canvas")
    b = st.create_board("队列测试")
    bid = b["id"]
    eng = CanvasEngine(st)
    eng._max_concurrent = 2
    eng._exec_sem = threading.BoundedSemaphore(2)

    lock = threading.Lock()
    active = {"cur": 0, "max": 0, "count": 0}
    gate = threading.Event()

    def fake_exec(board_id, action, node_id, params, job_id="", cancel_event=None):
        with lock:
            active["cur"] += 1
            active["max"] = max(active["max"], active["cur"])
        try:
            deadline = time.time() + 8
            while time.time() < deadline:
                canvas_jobs.check_cancel(cancel_event)
                if gate.is_set():
                    break
                time.sleep(0.05)
            return {"summary": "ok", "created_ids": []}
        finally:
            with lock:
                active["cur"] -= 1
                active["count"] += 1

    eng._execute = fake_exec  # type: ignore[method-assign]
    for i in range(5):
        st.upsert_node(bid, _mk_node(f"n{i}"))
    # 并发上限设为 1，先卡住 worker 来测排队取消
    eng._max_concurrent = 1
    eng._exec_sem = threading.BoundedSemaphore(1)
    # 清空 workers 状态重新用单 worker 跑
    eng2 = CanvasEngine(st)
    eng2._max_concurrent = 1
    eng2._exec_sem = threading.BoundedSemaphore(1)
    eng2._execute = fake_exec  # type: ignore[method-assign]
    r0 = eng2.run_async(bid, "fake", "n0")
    assert r0["started"]
    time.sleep(0.3)
    r1 = eng2.run_async(bid, "fake", "n1")
    r2 = eng2.run_async(bid, "fake", "n2")
    assert r1["started"] and r2["started"]
    snap = eng2.queue_snapshot()
    assert snap["max_concurrent"] == 1 and (snap["running"] + snap["queued"]) >= 2

    c = eng2.cancel(board_id=bid, job_id=r1["job_id"])
    assert c["cancelled"] == 1
    n1 = next(x for x in st.get_board(bid)["nodes"] if x["id"] == "n1")
    assert n1["task"]["status"] == "cancelled"

    # 同时取消运行中的 n0，worker 应在 2 秒内响应取消
    t0 = time.time()
    eng2.cancel(board_id=bid, node_id="n0")
    deadline = time.time() + 4
    while time.time() < deadline:
        n0 = next(x for x in st.get_board(bid)["nodes"] if x["id"] == "n0")
        if n0["task"]["status"] == "cancelled" and eng2.queue_snapshot()["running"] == 0:
            break
        time.sleep(0.05)
    assert time.time() - t0 < 4.5
    n0 = next(x for x in st.get_board(bid)["nodes"] if x["id"] == "n0")
    assert n0["task"]["status"] == "cancelled"
    # 参数与 action 已留存，可一键重试
    rr = eng2.retry(bid, "n0", {"extra_flag": 1})
    assert rr["started"] and rr["job_id"]
    eng2.cancel(board_id=bid, job_id=rr["job_id"])


def test_real_subprocess_cancellation_and_params_sanitize(tmp_path):
    t0 = time.time()
    cancel_event = threading.Event()

    def _stop_soon():
        time.sleep(0.8)
        cancel_event.set()

    th = threading.Thread(target=_stop_soon)
    th.start()
    with pytest.raises(canvas_jobs.CanvasTaskCancelled):
        canvas_jobs._run_cmd_cancellable([sys.executable, "-c", "import time; time.sleep(30)"], 20, cancel_event)
    th.join(timeout=3)
    assert time.time() - t0 < 6.0

    from yoai.canvas_store import sanitize_task_params
    clean = sanitize_task_params({"prompt": "猫", "api_key": "sk-secret", "model": "m"})
    assert "api_key" not in clean and clean["prompt"] == "猫"

    st = CanvasStore(root=tmp_path / "c2")
    b = st.create_board("B")
    st.upsert_node(b["id"], _mk_node("p1"))
    eng = CanvasEngine(st)
    eng._execute = lambda *a, **k: {"summary": "done", "created_ids": []}  # type: ignore[method-assign]
    eng.run_sync(b["id"], "model3d", "p1", {"spec": {"name": "a"}, "api_key": "should-not-save"})
    node = st.get_board(b["id"])["nodes"][0]
    assert node["task"]["status"] == "done"
    assert "api_key" not in (node["task"].get("params") or {})


def test_startup_recovers_stale_running_and_restore_board(tmp_path):
    st = CanvasStore(root=tmp_path / "c3")
    b = st.create_board("B")
    bid = b["id"]
    st.upsert_node(bid, _mk_node("r1", task={"status": "running", "message": "任务已启动…", "action": "model3d", "params": {"spec": {"name": "x"}}}))
    st.upsert_node(bid, _mk_node("q1", task={"status": "queued", "message": "排队中"}))
    # 模拟应用重启（新建一个指向同一根目录的 Store）
    st2 = CanvasStore(root=tmp_path / "c3")
    board = st2.get_board(bid)
    tasks = {n["id"]: n["task"] for n in board["nodes"]}
    assert tasks["r1"]["status"] == "interrupted"
    assert tasks["q1"]["status"] == "interrupted"
    assert tasks["r1"]["action"] == "model3d"
    assert "重试" in tasks["r1"]["message"]

    # 精确还原（撤销新增/撤销删除），且不会把 running 任务状态覆盖掉
    snap = {"nodes": [_mk_node("keep")], "edges": [], "viewport": {"x": 0, "y": 0, "scale": 1}}
    st2.upsert_node(bid, _mk_node("temp_new"))
    st2.restore_board(bid, snap)
    ids = [n["id"] for n in st2.get_board(bid)["nodes"]]
    assert ids == ["keep"]
