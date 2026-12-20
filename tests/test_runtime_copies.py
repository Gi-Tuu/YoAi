"""守护 runtime 构建副本：源码只有 apps/desktop-tauri/runtime 一份。

规则：
1. 生成目录（src-tauri/resources/runtime）不得被 git 跟踪，必须由构建脚本生成；
2. 如果本地已有任何生成副本（resources / target / dist），内容必须与源码一致。
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "apps" / "desktop-tauri" / "runtime"
RESOURCE_RUNTIME = ROOT / "apps" / "desktop-tauri" / "src-tauri" / "resources" / "runtime"
TARGETS = (
    RESOURCE_RUNTIME,
    ROOT / "apps" / "desktop-tauri" / "src-tauri" / "target" / "release" / "resources" / "runtime",
    ROOT / "apps" / "desktop-tauri" / "src-tauri" / "target" / "release" / "runtime",
    ROOT / "dist" / "runtime",
)
sys.path.insert(0, str(ROOT / "tools"))
import sync_runtime_copies as sync  # noqa: E402


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_generated_runtime_copies_are_not_tracked():
    git = subprocess.run(
        ["git", "ls-files", "--", "apps/desktop-tauri/src-tauri/resources/runtime"],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
    )
    if git.returncode == 0:
        assert git.stdout.strip() == "", (
            "resources/runtime 应由构建时生成，不应提交到 git：\n" + git.stdout)


def test_generated_runtime_dir_is_gitignored():
    assert (SOURCE / "yoai_runtime.py").is_file()
    git = subprocess.run(
        ["git", "check-ignore", "-q",
         "apps/desktop-tauri/src-tauri/resources/runtime/yoai_runtime.py"],
        cwd=str(ROOT),
    )
    if git.returncode in (0, 1):
        assert git.returncode == 0, "src-tauri/resources/runtime 必须被 .gitignore 忽略"


def test_runtime_copies_match_source_when_present():
    for target in TARGETS:
        if not target.is_dir():
            continue
        for rel in sync._iter_source_files():
            candidate = target / rel
            assert candidate.exists(), f"runtime 副本缺失：{candidate}"
            assert _digest(candidate) == _digest(SOURCE / rel), (
                f"runtime 副本漂移：{candidate} != {SOURCE / rel}")


def test_sync_runtime_mirrors_source_cleanly(tmp_path):
    target = tmp_path / "runtime"
    target.mkdir()
    (target / "stale.py").write_text("old", encoding="utf-8")
    (target / "__pycache__").mkdir()
    (target / "__pycache__" / "x.pyc").write_bytes(b"x")
    assert sync.sync_to(target) == 1
    assert not (target / "stale.py").exists()
    assert not (target / "__pycache__").exists()
    for rel in sync._iter_source_files():
        assert (target / rel).is_file()
        assert _digest(target / rel) == _digest(SOURCE / rel)
    assert sync.sync_to(target, check_only=True) == 0
    (target / "extra.txt").write_text("x", encoding="utf-8")
    assert sync.sync_to(target, check_only=True) > 0