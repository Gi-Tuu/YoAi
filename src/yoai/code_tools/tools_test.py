"""仓库测试运行工具。"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .common import _err


class TestRunner:
    def __init__(self, base: Path) -> None:
        self.base = base

    def run_tests(self, target: str = "") -> str:
        """运行仓库测试并回退出码与尾部输出（pytest/npm/go/cargo 按文件识别）。

        target 可选：仅 pytest 支持，填测试路径或 nodeid（如 "tests/test_x.py::test_y"）。
        这会执行仓库代码，走审批确认；失败时先看这里的输出定位，不要盲目重跑。
        """
        base = self.base
        target = str(target or "").strip()
        cmd: list[str] | None = None
        kind = ""
        if ((base / "pyproject.toml").exists() or (base / "pytest.ini").exists()
                or (base / "setup.cfg").exists() or (base / "tests").is_dir()):
            if target and not re.fullmatch(
                    r"[A-Za-z0-9_./-]+(?:::[A-Za-z0-9_.\[\]/-]+)?", target):
                return _err(f"target 形态不合法（只接受路径/nodeid）：{target[:80]}")
            if ".." in Path(target.split("::")[0]).parts:
                return _err("target 不能包含 ..")
            cmd = [sys.executable, "-m", "pytest", "-q"] + ([target] if target else [])
            kind = "pytest"
        elif (base / "package.json").exists():
            npm = shutil.which("npm") or shutil.which("npm.cmd")
            if npm is None:
                return _err("package.json 存在但找不到 npm，无法跑 npm test。")
            cmd = [npm, "test"]
            kind = "npm test"
        elif (base / "go.mod").exists():
            go = shutil.which("go")
            if go is None:
                return _err("go.mod 存在但找不到 go，无法跑 go test。")
            cmd = [go, "test", "./..."]
            kind = "go test"
        elif (base / "Cargo.toml").exists():
            cargo = shutil.which("cargo")
            if cargo is None:
                return _err("Cargo.toml 存在但找不到 cargo，无法跑 cargo test。")
            cmd = [cargo, "test"]
            kind = "cargo test"
        if not cmd:
            return _err("未识别测试入口（无 pytest 配置/tests 目录、package.json、"
                        "go.mod、Cargo.toml）。")
        try:
            timeout = float(os.environ.get("YOAI_TEST_TIMEOUT", "300").strip())
            timeout = max(5.0, min(timeout, 1800.0))
        except ValueError:
            timeout = 300.0
        started = time.monotonic()
        try:
            proc = subprocess.run(
                cmd, cwd=str(base), capture_output=True, text=True,
                timeout=timeout, encoding="utf-8", errors="replace",
            )
            out = (proc.stdout or "") + (proc.stderr or "")
            code: int | None = proc.returncode
        except subprocess.TimeoutExpired as exc:
            out = ((exc.stdout or b"").decode("utf-8", "replace") if isinstance(
                exc.stdout, bytes) else (exc.stdout or ""))
            code = None
            out += f"\n[run_tests 超时（{timeout:g}s），已终止]"
        except FileNotFoundError as exc:
            return _err(f"测试命令启动失败：{exc}")
        tail = out[-12000:]
        return json.dumps({
            "kind": kind, "command": " ".join(cmd),
            "exit_code": code, "seconds": round(time.monotonic() - started, 1),
            "output_tail": tail, "ok": code == 0,
        }, ensure_ascii=False)