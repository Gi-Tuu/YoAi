"""当前代码版本：写进每条执行证据，事后能知道"这条样本是哪版代码跑出来的"。

做法参照 Sentry 的 release：每个事件都带上产生它的代码版本，之后才能按版本区分
"修复前 / 修复后"（https://docs.sentry.io/platforms/python/guides/falcon/configuration/releases/）。

记录三样（任何一样拿不到就留空，绝不让证据落盘失败）：
- ``commit``：直接读 ``.git``（HEAD → 分支 ref / packed-refs / 分离头），**不起子进程**；
- ``src``：``src/yoai`` 下所有 .py 内容的 sha256 前 12 位——提交前的本地改动也能区分开
  （只看 commit 的话，改了没提交的代码和旧代码会记成同一个版本）；
- ``core``：YAI Agent Core 的版本号（能读到就记）。

每个进程只算一次（缓存）；打包后没有 .git 时 commit 为空，src 仍然有效。
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

_PKG_DIR = Path(__file__).resolve().parent          # src/yoai
_REPO_ROOT = _PKG_DIR.parents[1]                     # YoAi 根


def _git_dir(root: Path) -> Path | None:
    dot_git = root / ".git"
    if dot_git.is_dir():
        return dot_git
    if dot_git.is_file():                            # worktree / submodule："gitdir: <path>"
        text = dot_git.read_text(encoding="utf-8", errors="replace").strip()
        if text.startswith("gitdir:"):
            target = Path(text.split(":", 1)[1].strip())
            return target if target.is_absolute() else (root / target).resolve()
    return None


def read_commit(root: str | Path = _REPO_ROOT) -> str:
    """当前 HEAD 的完整 sha；读不到返回空字符串。"""
    try:
        git = _git_dir(Path(root))
        if git is None:
            return ""
        head = (git / "HEAD").read_text(encoding="utf-8", errors="replace").strip()
        if not head.startswith("ref:"):
            return head if len(head) >= 7 else ""     # 分离头
        ref = head.split(":", 1)[1].strip()
        ref_file = git / ref
        if ref_file.is_file():
            return ref_file.read_text(encoding="utf-8", errors="replace").strip()
        packed = git / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8", errors="replace").splitlines():
                parts = line.strip().split(" ")
                if len(parts) == 2 and parts[1] == ref:
                    return parts[0]
    except OSError:
        pass
    return ""


def source_digest(pkg_dir: str | Path = _PKG_DIR) -> str:
    """包内所有 .py 的内容摘要（按相对路径排序，跨机器稳定；忽略 __pycache__）。"""
    try:
        base = Path(pkg_dir)
        h = hashlib.sha256()
        for path in sorted(p for p in base.rglob("*.py") if "__pycache__" not in p.parts):
            h.update(path.relative_to(base).as_posix().encode("utf-8"))
            h.update(b"\0")
            h.update(path.read_bytes().replace(b"\r\n", b"\n"))   # 换行风格不同不算改动
            h.update(b"\0")
        return h.hexdigest()[:12]
    except OSError:
        return ""


def _core_version() -> str:
    try:
        import yai_core  # noqa: PLC0415

        version = getattr(yai_core, "__version__", "")
        if version:
            return str(version)
    except Exception:  # noqa: BLE001
        pass
    try:
        from importlib.metadata import version as dist_version  # noqa: PLC0415

        for name in ("yai-agent-core", "yai-core", "yai_core"):
            try:
                return dist_version(name)
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        pass
    return ""


@lru_cache(maxsize=1)
def current_code_version() -> dict[str, str]:
    """{"commit": 短 sha, "src": 源码摘要, "core": Core 版本}；进程内缓存。"""
    commit = read_commit()
    return {"commit": commit[:12], "src": source_digest(), "core": _core_version()}
