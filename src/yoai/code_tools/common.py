"""代码工具共用基础：根边界、忽略规则、文本读取、符号提取与 git 调用。"""
from __future__ import annotations

import ast
import fnmatch
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Callable

#: 遍历时跳过的目录（与主流工具体验一致；显式传 path 命中这些目录内文件时，
#: grep/glob 仍跳过——需要时用户可把目录改名或用只读挂载）。
IGNORED_DIRS = frozenset({
    ".git", ".hg", ".svn", "__pycache__", ".venv", "venv", "node_modules",
    "dist", "build", "target", ".tox", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".idea",
})

_MAX_FILE_BYTES = 1_000_000     # grep 跳过超大文件（生成物/数据文件）
_MAX_PATCH_FILE_BYTES = 2_000_000
_MAX_RESULTS_HARD = 200
_MAX_GLOB_HARD = 500
_MAX_LINE_CHARS = 300
_OUTPUT_CAP = 16_000

OnChange = Callable[[str, str, str, str], None]


def _err(message: str) -> str:
    return json.dumps({"error": message}, ensure_ascii=False)


def _within(root: Path, target: Path) -> bool:
    try:
        target.resolve().relative_to(root.resolve())
        return True
    except (ValueError, RuntimeError):
        return False


def _resolve_in_root(root: Path, path: str = "") -> Path | None:
    """把相对路径解析进根内；越界/绝对盘符路径返回 None。"""
    p = Path(str(path or ""))
    candidate = (root / p) if not p.is_absolute() else p
    if not _within(root, candidate):
        return None
    return candidate.resolve()


def _gitignore_patterns(root: Path) -> list[str]:
    patterns: list[str] = []
    gi = root / ".gitignore"
    try:
        lines = gi.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return patterns
    for line in lines:
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("!"):
            continue
        patterns.append(s)
    return patterns


def _ignored(rel_posix: str, is_dir: bool, patterns: list[str]) -> bool:
    parts = rel_posix.split("/")
    if any(part in IGNORED_DIRS for part in parts):
        return True
    for pat in patterns:
        p = pat.rstrip("/")
        if not p:
            continue
        anchored = p.startswith("/")
        p = p.lstrip("/")
        if "/" not in p:
            # 无斜杠模式匹配任意一层名称（含目录）
            if any(fnmatch.fnmatchcase(part, p) for part in parts):
                return True
        else:
            if fnmatch.fnmatchcase(rel_posix, p) or fnmatch.fnmatchcase(
                    rel_posix, p + "/*"):
                return True
            if anchored and fnmatch.fnmatchcase(rel_posix, p):
                return True
    return False


def _make_ignorer(patterns: list[str]):
    """把一次搜索的 .gitignore 规则预编译成正则闭包（与 _ignored 布尔语义逐分支等价），
    避免每条路径的每个 segment 反复走 fnmatchcase 解释器调用。"""
    rules: list[tuple[int, re.Pattern, object]] = []
    for pat in patterns:
        p = pat.rstrip("/")
        if not p:
            continue
        p = p.lstrip("/")
        if "/" not in p:
            rules.append((0, re.compile(fnmatch.translate(p)), None))
        else:
            rules.append((1, re.compile(fnmatch.translate(p)),
                          re.compile(fnmatch.translate(p + "/*"))))
    ignored_dirs = IGNORED_DIRS

    def ignorer(rel_posix: str) -> bool:
        parts = rel_posix.split("/")
        if not ignored_dirs.isdisjoint(parts):
            return True
        for kind, rx, rx_sub in rules:
            if kind == 0:
                for part in parts:
                    if rx.match(part) is not None:
                        return True
            elif rx.match(rel_posix) is not None or rx_sub.match(rel_posix) is not None:
                return True
        return False

    return ignorer


def _walk_files(root: Path, start: Path, patterns: list[str]):
    """产出 (绝对路径, 相对根 posix) —— start 须在根内_sorted 确定性顺序。"""
    # root.resolve() 在 Windows 会走 _getfinalpathname 开句柄解析路径，必须只算一次；
    # 原先在循环里每文件调一次 root.resolve()，单次搜索产生上万次系统调用，是最大瓶颈。
    root_resolved = root.resolve()
    ignorer = _make_ignorer(patterns)
    if start.is_file():
        rel = start.relative_to(root_resolved).as_posix()
        if not ignorer(rel):
            yield start, rel
        return
    for dirpath, dirnames, filenames in os.walk(start):
        dirnames.sort()
        filenames.sort()
        kept = []
        for d in dirnames:
            full = Path(dirpath) / d
            rel = full.relative_to(root_resolved).as_posix()
            if not ignorer(rel):
                kept.append(d)
        dirnames[:] = kept
        for name in filenames:
            full = Path(dirpath) / name
            rel = full.relative_to(root_resolved).as_posix()
            if ignorer(rel):
                continue
            yield full, rel


def _read_text_file(p: Path, max_bytes: int) -> str | None:
    # 单次 open + 限长读取，省掉独立的 stat 系统调用；大小、NUL 二进制与 UTF-8 判定口径不变。
    try:
        with open(p, "rb") as f:
            raw = f.read(max_bytes + 1)
    except OSError:
        return None
    if len(raw) > max_bytes or b"\x00" in raw[:4096]:
        return None                      # 超限或二进制
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


#: 符号索引覆盖的源码扩展名（大纲/符号搜索/引用查找共用）。
_SYMBOL_EXTS = frozenset({
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".go", ".rs", ".java", ".c", ".h", ".cpp", ".cc", ".hpp", ".cs",
    ".rb", ".php", ".swift", ".kt", ".kts", ".scala", ".lua", ".sh",
})
_MAX_INDEX_FILE_BYTES = 512_000
_MAX_INDEX_FILES = 5000

#: 行级符号正则（非 Python 或 ast 无结果时的回退）：JS/TS 函数与类、Rust fn、
#: Go func、裸 def/class 与类型声明。
_SYMBOL_REGEXES = [
    (r"^\s*(?:export\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)", "function"),
    (r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\(", "function"),
    (r"^\s*(?:export\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)", "class"),
    (r"^\s*(?:export\s+)?(?:interface|type|enum)\s+([A-Za-z_$][\w$]*)", "type"),
    (r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+([A-Za-z_][\w]*)", "function"),
    (r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_][\w]*)", "function"),
    (r"^\s*(?:def|class)\s+([A-Za-z_][\w]*)", "function"),
    (r"^\s*(?:pub\s+)?(?:struct|enum|trait|type)\s+([A-Za-z_][\w]*)", "type"),
    (r"^\s*(?:public|private|protected|static|\s)+[\w<>\[\]]+\s+([A-Za-z_][\w]*)\s*\(", "function"),
]
_COMPILED_SYMBOL_REGEXES = [(re.compile(p), kind) for p, kind in _SYMBOL_REGEXES]


def _extract_symbols(suffix: str, text: str) -> list[dict[str, Any]]:
    """从一段源文本提取符号（name/kind/line/signature）。

    Python 走 ast（函数含签名参数名、类）；ast 解析失败或无符号时回退行级正则，
    其余语言直接行级正则。file_outline 与仓库符号索引共用这一份提取逻辑。
    """
    symbols: list[dict[str, Any]] = []
    if suffix == ".py":
        try:
            tree = ast.parse(text)
        except SyntaxError:
            tree = None
        if tree is not None:
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    args = [a.arg for a in (getattr(node.args, "posonlyargs", []) + node.args.args)]
                    symbols.append({"name": node.name, "kind": "function",
                                    "line": node.lineno,
                                    "signature": f"{node.name}({', '.join(args)})"[:160]})
                elif isinstance(node, ast.ClassDef):
                    symbols.append({"name": node.name, "kind": "class",
                                    "line": node.lineno, "signature": f"class {node.name}"})
            symbols.sort(key=lambda s: s["line"])
    if not symbols:
        for i, line in enumerate(text.splitlines(), start=1):
            for rx, kind in _COMPILED_SYMBOL_REGEXES:
                m = rx.match(line)
                if m:
                    symbols.append({"name": m.group(1), "kind": kind, "line": i,
                                    "signature": line.strip()[:160]})
                    break
    return symbols


def _cap_text(text: str, cap: int = _OUTPUT_CAP) -> tuple[str, bool]:
    if len(text) <= cap:
        return text, False
    return text[:cap], True


def _kill_process_tree(proc: subprocess.Popen) -> None:
    """整棵进程树强杀，防止孙进程继续持有 stdout/stderr 管道导致 communicate 死等。"""
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
        except Exception:
            pass
    else:
        import signal
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            pass
    try:
        if proc.poll() is None:
            proc.kill()
    except Exception:
        pass


def _run_git(root: Path, args: list[str], timeout: float = 20.0):
    env = dict(os.environ)
    # 禁止 git 弹凭证/交互输入或分页器挂起，避免非交互环境下无限等待。
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_PAGER"] = "cat"
    env["GCM_INTERACTIVE"] = "never"
    popen_kwargs: dict[str, Any] = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(
            ["git", "-C", str(root), "--no-pager", *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
            env=env, **popen_kwargs,
        )
    except FileNotFoundError:
        return None, "", "git 未安装或不在 PATH"
    try:
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out or "", err or ""
    except subprocess.TimeoutExpired:
        # subprocess.run(timeout=...) 在 Windows 只杀主进程后无超时等管道 EOF，
        # 一旦孙进程继承管道未退出就会卡死数十分钟；这里必须整棵树强杀再限时回收。
        _kill_process_tree(proc)
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        return None, "", f"git 超时（{timeout:g}s）"