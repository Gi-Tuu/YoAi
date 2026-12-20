"""把桌面 runtime 源码镜像到构建目录（构建时自动执行，仓库只保留唯一源码）。

现状：
- 唯一源码：``apps/desktop-tauri/runtime/``
- 构建产物：``apps/desktop-tauri/src-tauri/resources/runtime/``（被 .gitignore 忽略），
  由 ``npm run sync-runtime`` / ``tauri build`` 的 beforeBuildCommand 自动生成；
  其余 target / dist 下的副本如果存在也一并刷新。

做三件事：
1. 先对 Python 源码做编译检查，语法错误直接中止，不把坏文件复制出去；
2. ``yoai_runtime.py`` 的行尾统一成 CRLF（仓库原有约定）；
3. 镜像复制（先清空目标再复制，排除 ``__pycache__`` / ``*.pyc``，避免残留旧文件）。

用法（在 YoAi 根目录）：
    python tools/sync_runtime_copies.py           # 生成 / 刷新所有构建副本
    python tools/sync_runtime_copies.py --check   # 只检查已存在的副本是否一致
"""

from __future__ import annotations

import hashlib
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "apps" / "desktop-tauri" / "runtime"
APP_ROOT = ROOT / "apps" / "desktop-tauri"
#: 构建时必定生成的资源目录（Tauri bundle.resources 读这里）
RESOURCE_RUNTIME = APP_ROOT / "src-tauri" / "resources" / "runtime"
#: 若存在的旧构建 / 便携产物副本，也顺带刷新，避免残留旧 runtime
OPTIONAL_TARGETS = (
    ROOT / "apps" / "desktop-tauri" / "src-tauri" / "target" / "release" / "resources" / "runtime",
    ROOT / "apps" / "desktop-tauri" / "src-tauri" / "target" / "release" / "runtime",
    ROOT / "dist" / "runtime",
)
CRLF_FILES = ("yoai_runtime.py",)
IGNORE_NAMES = {"__pycache__"}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def _iter_source_files(source: Path = SOURCE) -> list[Path]:
    out: list[Path] = []
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(source)
        if any(part in IGNORE_NAMES for part in rel.parts):
            continue
        if path.suffix in (".pyc", ".pyo"):
            continue
        out.append(rel)
    return out


def _target_files(target: Path) -> list[Path]:
    if not target.is_dir():
        return []
    out: list[Path] = []
    for path in sorted(target.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(target)
        if any(part in IGNORE_NAMES for part in rel.parts):
            continue
        out.append(rel)
    return out


def prepare_source(check_only: bool = False) -> int:
    """语法检查 + CRLF 规范；返回进程退出码（0 正常，2 语法错误）。"""
    for rel in _iter_source_files():
        if rel.suffix != ".py":
            continue
        src = SOURCE / rel
        data = src.read_bytes()
        try:
            compile(data.decode("utf-8"), str(src), "exec")
        except (SyntaxError, UnicodeDecodeError) as exc:
            print(f"✗ {rel} 语法/编码错误，已中止：{exc}")
            return 2
        if rel.as_posix() in CRLF_FILES and b"\n" in data.replace(b"\r\n", b""):
            data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            if not check_only:
                src.write_bytes(data)
                print(f"· {rel} 行尾已统一为 CRLF")
    return 0


def _live_targets() -> list[Path]:
    targets = [RESOURCE_RUNTIME]
    targets.extend(t for t in OPTIONAL_TARGETS if t.is_dir() and t != RESOURCE_RUNTIME)
    return targets


def _label(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def sync_to(target: Path, check_only: bool = False) -> int:
    """把 SOURCE 镜像到单个 target；返回 drift 数（检查模式不一致的文件/目录数）。"""
    source_files = _iter_source_files()
    if check_only:
        if not target.is_dir():
            print(f"  · {_label(target)}（尚未生成，干净检出正常）")
            return 0
        target_files = _target_files(target)
        extra = sorted(set(target_files) - set(source_files))
        drift = len(extra)
        for rel in extra:
            print(f"  ✗ {_label(target / rel)}（多余文件）")
        for rel in source_files:
            dst = target / rel
            if not dst.exists() or digest(dst.read_bytes()) != digest((SOURCE / rel).read_bytes()):
                drift += 1
                print(f"  ✗ {_label(target / rel)}（与源码不一致）")
        if not drift:
            print(f"  ✓ {_label(target)}")
        return drift
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        SOURCE, target,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )
    print(f"  → 已生成 {_label(target)}（{len(source_files)} 个文件）")
    return 1


def main(argv: list[str]) -> int:
    check_only = "--check" in argv
    code = prepare_source(check_only=check_only)
    if code:
        return code
    print(f"runtime 源码：{_label(SOURCE)}（{len(_iter_source_files())} 个文件）")
    drift = 0
    for target in _live_targets():
        drift += sync_to(target, check_only=check_only)
    if check_only and drift:
        print(f"\n有 {drift} 处副本与源码不一致，运行不带 --check 的命令重新生成。")
        return 1
    print("\n完成。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))