"""git 子进程超时强杀回归测试：孙进程继承管道句柄时不允许卡死数十分钟。"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai.code_tools import common  # noqa: E402


def test_run_git_timeout_kills_process_tree_holding_pipes(tmp_path, monkeypatch):
    # 模拟 git 派生孙进程：孙进程继承 stdout/stderr 管道写端并睡眠 30 秒。
    # 旧 subprocess.run(timeout=...) 只杀主进程后无超时等 EOF，会阻塞至 ~30s。
    child_code = (
        "import subprocess, sys, time; "
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        "time.sleep(30)"
    )
    real_popen = subprocess.Popen

    def fake_popen(args, *a, **kw):
        if isinstance(args, (list, tuple)) and args and args[0] == "git":
            args = [sys.executable, "-c", child_code]
        return real_popen(args, *a, **kw)

    monkeypatch.setattr(common.subprocess, "Popen", fake_popen)

    started = time.monotonic()
    code, out, err = common._run_git(tmp_path, ["status"], timeout=0.8)
    elapsed = time.monotonic() - started

    assert code is None
    assert "git 超时" in err
    # 整棵进程树被强杀后管道立即 EOF，总耗时应远小于孙进程 30s 寿命
    assert elapsed < 10, f"git 超时回收耗时异常（疑似仍在等孙进程管道 EOF）: {elapsed:.1f}s"


def test_run_git_normal_repo_still_works(tmp_path):
    subprocess.run(["git", "init"], cwd=str(tmp_path), check=True, capture_output=True)
    code, out, err = common._run_git(tmp_path, ["status", "--porcelain=v1"])
    assert code == 0
    assert err == ""
