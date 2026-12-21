#!/usr/bin/env python3
"""YAI Agent Core 版本锁：记录并校验 YoAi 依赖的内核版本。

用法：
  python tools/core_lock.py --check                  # 校验当前 Core 源码与 core.lock.json
  python tools/core_lock.py --update                 # 有意升级 Core 后更新锁文件
  python tools/core_lock.py --installed <yai_core>   # 校验已安装/打包的 Core 副本
  python tools/core_lock.py --print                  # 打印锁文件内容

锁文件记录 version / commit / tree_sha256 三项：版本号给人看，commit 对应上游
稳定标签（如 v0.62.7），tree_sha256 是 src/yai_core/**/*.py 的内容指纹，即使
没有 .git 或本地源码被改过也能发现偏差。Windows 打包脚本 prepare-python.ps1
会先跑 --check，不一致直接拒绝构建。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOCK = ROOT / "core.lock.json"
_VERSION_RE = re.compile(r'^__version__\s*=\s*["\']([^"\']+)["\']', re.MULTILINE)


def load_lock(path: str | Path = DEFAULT_LOCK) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("core.lock.json 必须是 JSON 对象")
    return data


def _normalize_core_root(path: str | Path) -> Path:
    p = Path(path).expanduser()
    if (p / "src" / "yai_core").is_dir():
        return p.resolve()
    if p.name == "src" and (p / "yai_core").is_dir():
        return p.parent.resolve()
    if (p / "yai_core").is_dir():
        return p.parent.resolve() if p.name != "yai_core" else p.resolve()
    return p.resolve()


def _package_dir(path: str | Path) -> Path | None:
    """从 Core 根、src 目录或已安装 site-packages 定位 yai_core 包目录。"""
    p = Path(path).expanduser()
    candidates = [
        p / "src" / "yai_core",
        p / "yai_core",
        p,
    ]
    if p.name == "src":
        candidates.insert(0, p / "yai_core")
    for cand in candidates:
        if cand.is_dir() and (cand / "__init__.py").is_file():
            return cand.resolve()
    return None


def discover_core_root() -> Path | None:
    env = os.environ.get("YAI_CORE_SRC", "").strip()
    if env:
        root = _normalize_core_root(env)
        if (root / "src" / "yai_core").is_dir():
            return root
    candidates: list[Path] = []
    for base in (ROOT.parent, ROOT.parent.parent):
        for name in ("YAI Agent Core", "yai-agent-core", "yai_agent_core"):
            candidates.append(base / name)
        try:
            for child in base.iterdir():
                if child.is_dir() and "yai" in child.name.lower() and "core" in child.name.lower():
                    candidates.append(child)
        except OSError:
            continue
    seen: set[Path] = set()
    for cand in candidates:
        try:
            key = cand.resolve()
        except OSError:
            continue
        if key in seen:
            continue
        seen.add(key)
        root = _normalize_core_root(cand)
        if (root / "src" / "yai_core").is_dir():
            return root
    return None


def read_version(core_root: str | Path) -> str:
    pkg = _package_dir(core_root)
    if pkg is None:
        return ""
    text = (pkg / "__init__.py").read_text(encoding="utf-8", errors="replace")
    m = _VERSION_RE.search(text)
    if m:
        return m.group(1).strip()
    pyproject = _normalize_core_root(core_root) / "pyproject.toml"
    if pyproject.is_file():
        m2 = re.search(r'^version\s*=\s*["\']([^"\']+)["\']', pyproject.read_text(
            encoding="utf-8", errors="replace"), re.MULTILINE)
        if m2:
            return m2.group(1).strip()
    return ""


def tree_sha256(path: str | Path) -> str:
    """对 yai_core/**/*.py 计算稳定内容指纹（相对路径 + 内容，按路径排序）。"""
    pkg = _package_dir(path)
    if pkg is None:
        return ""
    h = hashlib.sha256()
    files = sorted(
        (f for f in pkg.rglob("*.py") if "__pycache__" not in f.parts),
        key=lambda f: f.relative_to(pkg).as_posix(),
    )
    for f in files:
        rel = f.relative_to(pkg).as_posix()
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(f.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def git_head(core_root: str | Path) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(_normalize_core_root(core_root)), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10,
        )
    except Exception:  # noqa: BLE001
        return ""
    return (proc.stdout or "").strip() if proc.returncode == 0 else ""


def git_dirty_tracked(core_root: str | Path) -> list[str]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(_normalize_core_root(core_root)), "status",
             "--porcelain", "--untracked-files=no"],
            capture_output=True, text=True, timeout=10,
        )
    except Exception:  # noqa: BLE001
        return []
    if proc.returncode != 0:
        return []
    return [line for line in (proc.stdout or "").splitlines() if line.strip()]


def check_source(core_root: str | Path, lock: dict[str, Any]) -> list[str]:
    root = _normalize_core_root(core_root)
    errors: list[str] = []
    pkg = _package_dir(root)
    if pkg is None:
        return [f"找不到 Core 包目录：{root}（应包含 src/yai_core/__init__.py）"]
    version = read_version(root)
    want_version = str(lock.get("version") or "")
    if want_version and version != want_version:
        errors.append(f"Core 版本不一致：锁文件={want_version}，当前={version or '未知'}")
    want_commit = str(lock.get("commit") or "")
    head = git_head(root)
    if want_commit:
        if not head:
            errors.append("无法读取 Core 的 git commit（core.lock.json 锁了 commit，请使用带 .git 的 Core 源码）")
        elif head != want_commit:
            errors.append(
                f"Core commit 不一致：锁文件={want_commit[:12]}，当前={head[:12]}"
                f"（请切到锁定提交，或测试确认后运行 --update 更新锁文件）"
            )
    dirty = git_dirty_tracked(root)
    if dirty:
        shown = "；".join(dirty[:5])
        errors.append(f"Core 工作区有未提交改动（{len(dirty)} 项）：{shown}")
    want_tree = str(lock.get("tree_sha256") or "")
    actual_tree = tree_sha256(root)
    if want_tree and actual_tree != want_tree:
        errors.append(
            f"Core 文件指纹不一致：锁文件={want_tree[:12]}，当前={actual_tree[:12]}"
            "（源码内容与锁定版本不同）"
        )
    return errors


def check_installed(installed_path: str | Path, lock: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    pkg = _package_dir(installed_path)
    if pkg is None:
        return [f"找不到已安装的 yai_core：{installed_path}"]
    version = read_version(pkg)
    want_version = str(lock.get("version") or "")
    if want_version and version != want_version:
        errors.append(f"已安装 Core 版本不一致：锁文件={want_version}，实际={version or '未知'}")
    want_tree = str(lock.get("tree_sha256") or "")
    actual_tree = tree_sha256(pkg)
    if want_tree and actual_tree != want_tree:
        errors.append(
            f"已安装 Core 文件指纹不一致：锁文件={want_tree[:12]}，实际={actual_tree[:12]}"
        )
    return errors


def build_lock(core_root: str | Path, *, source: str = "") -> dict[str, Any]:
    root = _normalize_core_root(core_root)
    dirty = git_dirty_tracked(root)
    if dirty:
        raise RuntimeError("Core 工作区有未提交改动，拒绝写入锁文件：" + "；".join(dirty[:5]))
    version = read_version(root)
    commit = git_head(root)
    if not version or not commit:
        raise RuntimeError("无法读取 Core 版本或 git commit")
    return {
        "schema": 1,
        "name": "yai-agent-core",
        "version": version,
        "commit": commit,
        "tree_sha256": tree_sha256(root),
        "source": source or "https://github.com/Gi-Tuu/yai-agent-core",
        "locked_at": time.strftime("%Y-%m-%d"),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="YAI Agent Core 版本锁校验")
    ap.add_argument("--core-root", default="", help="Core 根目录；缺省自动发现")
    ap.add_argument("--lock", default=str(DEFAULT_LOCK), help="锁文件路径")
    ap.add_argument("--installed", default="", help="校验已安装/打包的 yai_core 副本")
    ap.add_argument("--check", action="store_true", help="校验 Core 源码与锁文件一致")
    ap.add_argument("--update", action="store_true", help="按当前 Core 重写锁文件（有意升级时用）")
    ap.add_argument("--print", dest="show", action="store_true", help="打印锁文件")
    args = ap.parse_args()

    lock_path = Path(args.lock)
    if args.update:
        root = Path(args.core_root).expanduser() if args.core_root else discover_core_root()
        if root is None:
            print("[core-lock] 找不到 Core 根目录（可用 --core-root 或 YAI_CORE_SRC 指定）", file=sys.stderr)
            return 2
        try:
            source = ""
            if lock_path.is_file():
                source = str(load_lock(lock_path).get("source") or "")
            lock = build_lock(root, source=source)
        except Exception as exc:  # noqa: BLE001
            print(f"[core-lock] 更新锁文件失败：{exc}", file=sys.stderr)
            return 1
        lock_path.write_text(json.dumps(lock, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"[core-lock] 已写入 {lock_path}: {lock['version']} @ {lock['commit'][:12]}")
        return 0

    if not lock_path.is_file():
        print(f"[core-lock] 找不到锁文件：{lock_path}", file=sys.stderr)
        return 2
    lock = load_lock(lock_path)
    if args.show or (not args.check and not args.installed):
        print(json.dumps(lock, ensure_ascii=False, indent=2))
        if not args.check and not args.installed:
            return 0

    errors: list[str] = []
    checked = False
    if args.check:
        root = Path(args.core_root).expanduser() if args.core_root else discover_core_root()
        if root is None:
            print("[core-lock] 找不到 Core 根目录（可用 --core-root 或 YAI_CORE_SRC 指定）", file=sys.stderr)
            return 2
        checked = True
        errors.extend(check_source(root, lock))
    if args.installed:
        checked = True
        errors.extend(check_installed(args.installed, lock))

    if errors:
        for err in errors:
            print(f"[core-lock] FAIL: {err}", file=sys.stderr)
        return 1
    if checked:
        print(f"[core-lock] OK: yai-agent-core {lock.get('version')} @ {str(lock.get('commit'))[:12]}"
              f" tree={str(lock.get('tree_sha256'))[:12]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())