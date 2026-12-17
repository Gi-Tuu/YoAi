"""守护 runtime 副本一致性：避免改了源码却跑到旧脚本。

只检查存在的副本（target/dist 在干净仓库可能不存在）。
"""

from __future__ import annotations

import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "apps" / "desktop-tauri" / "runtime"
TARGETS = (
    ROOT / "apps" / "desktop-tauri" / "src-tauri" / "resources" / "runtime",
    ROOT / "apps" / "desktop-tauri" / "src-tauri" / "target" / "release" / "resources" / "runtime",
    ROOT / "apps" / "desktop-tauri" / "src-tauri" / "target" / "release" / "runtime",
    ROOT / "dist" / "runtime",
)
FILES = ("protocol.py", "yoai_runtime.py", "yai_core_sidecar_channel.py", "workbench_bridge.py")


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


BUNDLE_DIR = "workbench_bundle"
BUNDLE_FILES = (
    "app.py",
    "ui/index.html",
    "tools/traffic-monitor/traffic_monitor.py",
    "tools/wb-quota/dist/cli/WbQuota.Cli.dll",
    "tools/wb-quota/dist/cli/WbQuota.dll",
)


def test_runtime_copies_match_source():
    for name in FILES:
        expected = _digest(SOURCE / name)
        for target in TARGETS:
            if not target.is_dir():
                continue
            candidate = target / name
            assert candidate.exists(), f"runtime 副本缺失：{candidate}"
            assert _digest(candidate) == expected, (
                f"runtime 副本漂移：{candidate} != {SOURCE / name}")


def test_workbench_bundle_copies_match_source():
    for rel in BUNDLE_FILES:
        expected = _digest(SOURCE / BUNDLE_DIR / rel)
        for target in TARGETS:
            if not target.is_dir():
                continue
            candidate = target / BUNDLE_DIR / rel
            assert candidate.exists(), f"工作台内置包副本缺失：{candidate}"
            assert _digest(candidate) == expected, (
                f"工作台内置包副本漂移：{candidate} != {SOURCE / BUNDLE_DIR / rel}")
