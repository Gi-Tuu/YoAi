"""失败/超时断点：保存、提示构造、清理与持久化。"""
from __future__ import annotations

from yoai.run_checkpoints import RunCheckpoints, build_resume_input


def test_checkpoint_roundtrip_and_resume_prompt(tmp_path):
    store = RunCheckpoints(tmp_path / "data")
    rec = store.save(
        run_id="r1", task_id="t1", session_id="s1", session_name="项目会话",
        input="修好测试并提交", reason="timeout", error="超过 10 秒",
        tools=["grep_search", "file_patch", "shell_run"], partial_text="已修到一半，测试仍失败",
    )
    assert rec["run_id"] == "r1" and rec["reason"] == "timeout"
    assert store.get("r1")["tools"] == ["grep_search", "file_patch", "shell_run"]

    prompt = build_resume_input(store.get("r1"))
    assert "继续上次中断的任务" in prompt
    assert "修好测试并提交" in prompt
    assert "grep_search" in prompt and "file_patch" in prompt
    assert "已修到一半" in prompt
    assert "不要重复执行" in prompt

    # 重新打开（进程重启）仍能读到
    reopened = RunCheckpoints(tmp_path / "data")
    assert reopened.get("r1") is not None
    assert reopened.remove("r1") is True
    assert reopened.get("r1") is None


def test_checkpoint_keeps_only_latest_eight(tmp_path):
    store = RunCheckpoints(tmp_path / "data")
    for i in range(10):
        store.save(run_id=f"r{i}", task_id="t", session_id="s", session_name="",
                   input=f"任务 {i}", reason="failed")
    items = store.list()
    assert len(items) == 8
    assert all("run_id" in x for x in items)