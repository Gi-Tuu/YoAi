"""只读 git 状态与差异工具。"""
from __future__ import annotations

import json
from pathlib import Path

from .common import _cap_text, _err, _resolve_in_root, _run_git


class GitTools:
    def __init__(self, base: Path) -> None:
        self.base = base

    def git_inspect(self, action: str = "status", path: str = "", staged: bool = False) -> str:
        """查看 git 状态或改动（只读）。action=status 看已改/未跟踪文件；
        action=diff 看相对 HEAD 的 diff（staged=true 只看已暂存部分）。
        path 可限定文件/子目录；不是 git 仓库时如实说明。"""
        act = str(action or "status").strip().lower()
        if act == "status":
            return self.git_status(path)
        if act == "diff":
            return self.git_diff(path, staged)
        return _err("action 只能是 status 或 diff")

    def git_status(self, path: str = "") -> str:
        """查看 git 工作区状态（已改/未跟踪文件列表）。只读。

        path 可填子目录限定范围。不是 git 仓库时如实说明。
        """
        args = ["status", "--porcelain=v1", "-uall"]
        if str(path or "").strip():
            if _resolve_in_root(self.base, str(path)) is None:
                return _err(f"path 不在生效根内：{path}")
            args += ["--", str(path)]
        code, out, err = _run_git(self.base, args)
        if code is None:
            return _err(err or "git 不可用")
        if code != 0:
            return _err(f"不是 git 仓库或状态读取失败：{err.strip()[:300]}")
        capped, truncated = _cap_text(out, 8000)
        return json.dumps({"changed": capped.splitlines(),
                           "truncated": truncated,
                           "count": len(out.splitlines()) if out else 0},
                          ensure_ascii=False)

    def git_diff(self, path: str = "", staged: bool = False) -> str:
        """查看 git 改动内容（相对 HEAD 的 diff；staged=true 只看已暂存部分）。

        输出截断到 16000 字符（截断时 truncated 为真）；path 可限定文件/目录。
        """
        if str(path or "").strip() and _resolve_in_root(self.base, str(path)) is None:
            return _err(f"path 不在生效根内：{path}")
        base_args = ["diff", "--cached"] if staged else ["diff", "HEAD"]
        code_s, stat, err_s = _run_git(self.base, [*base_args, "--stat"] +
                                       (["--", str(path)] if str(path or "").strip() else []))
        if code_s is None:
            return _err(err_s or "git 不可用")
        if code_s != 0:
            return _err(f"不是 git 仓库或 diff 读取失败：{err_s.strip()[:300]}")
        _code, body, _err2 = _run_git(
            self.base, [*base_args] + (["--", str(path)] if str(path or "").strip() else []))
        combined = (stat or "") + body
        capped, truncated = _cap_text(combined)
        return json.dumps({"diff": capped, "truncated": truncated},
                          ensure_ascii=False)