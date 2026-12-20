"""代码工具：搜索 / 补丁 / git / 测试回路（2026-12-13，对齐第一梯队编码体验）。

此前 YoAi 只有整文件读写（file_*/proj_*）+ 受限 shell：大仓库里找代码要逐个
文件读，改代码只能整文件重写（大文件既费上下文又易错），看改动要靠 shell
手拼 git 命令。本模块补第一梯队编程 agent 的标配四件套，全部限定在生效根
（项目根或工作区根）内，内核零改动、走 Core 权限审批通道：

- ``grep_search``：按正则在根内文本文件里搜行（跳过忽略目录/.gitignore 雏形/
  二进制/超大文件，结果截断），返回 path:line:文本；
- ``glob_files``：按 glob 模式列文件（同上忽略规则）；
- ``patch_text``：精确文本替换——old_text 必须在文件中恰好出现一次（可选
  expected_sha256 乐观并发校验），返回统一 diff 预览；不是整文件改写；
- ``git_status`` / ``git_diff``：固定子命令只读 git（无用户可控参数注入面），
  输出截断；非 git 仓库如实说明；
- ``run_tests``：按仓库类型识别跑测试（pytest / npm test / go test / cargo
  test），只回尾部输出与退出码；它执行仓库代码，**不在只读白名单**，与
  shell_run 同级走审批。target 只接受路径/nodeid 形态，禁 shell 拼接。

读写边界与既有文件工具一致：一切路径必须落在根内（符号链接解析后校验）。
"""
from __future__ import annotations

import atexit
import difflib
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from yai_core import build_spec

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


def _walk_files(root: Path, start: Path, patterns: list[str]):
    """产出 (绝对路径, 相对根 posix) —— start 须在根内_sorted 确定性顺序。"""
    if start.is_file():
        rel = start.relative_to(root.resolve()).as_posix()
        if not _ignored(rel, False, patterns):
            yield start, rel
        return
    for dirpath, dirnames, filenames in os.walk(start):
        dirnames.sort()
        filenames.sort()
        kept = []
        for d in dirnames:
            full = Path(dirpath) / d
            rel = full.relative_to(root.resolve()).as_posix()
            if not _ignored(rel, True, patterns):
                kept.append(d)
        dirnames[:] = kept
        for name in filenames:
            full = Path(dirpath) / name
            rel = full.relative_to(root.resolve()).as_posix()
            if _ignored(rel, False, patterns):
                continue
            yield full, rel


def _read_text_file(p: Path, max_bytes: int) -> str | None:
    try:
        if p.stat().st_size > max_bytes:
            return None
        raw = p.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:4096]:
        return None                      # 二进制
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
        import ast as _ast
        try:
            tree = _ast.parse(text)
        except SyntaxError:
            tree = None
        if tree is not None:
            for node in _ast.walk(tree):
                if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
                    args = [a.arg for a in (getattr(node.args, "posonlyargs", []) + node.args.args)]
                    symbols.append({"name": node.name, "kind": "function",
                                    "line": node.lineno,
                                    "signature": f"{node.name}({', '.join(args)})"[:160]})
                elif isinstance(node, _ast.ClassDef):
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


def _run_git(root: Path, args: list[str], timeout: float = 20.0):
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True, text=True, timeout=timeout,
            encoding="utf-8", errors="replace",
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except FileNotFoundError:
        return None, "", "git 未安装或不在 PATH"
    except subprocess.TimeoutExpired:
        return None, "", f"git 超时（{timeout:g}s）"


OnChange = Callable[[str, str, str, str], None]


def _lsp_argv(kind: str, root: Path) -> list[str] | None:
    """定位语言服务器可执行 argv（固定二进制、无 shell）。

    优先环境覆盖 YOAI_PYRIGHT_BIN / YOAI_TSC_BIN（设了只用它，.py 结尾按
    sys.executable 解释，便于测试替身）；未设时 PATH 找 pyright、项目本地
    node_modules/.bin/tsc 或 PATH 的 tsc。找不到返回 None。"""
    env_bin = os.environ.get(f"YOAI_{kind.upper()}_BIN", "").strip()
    candidates: list[str] = []
    if env_bin:
        candidates = [env_bin]
    elif kind == "pyright":
        candidates = [shutil.which("pyright") or "", shutil.which("basedpyright") or ""]
    elif kind == "tsc":
        local = root / "node_modules" / ".bin"
        candidates = [str(local / "tsc.cmd"), str(local / "tsc"), shutil.which("tsc") or ""]
    for cand in candidates:
        if not cand:
            continue
        if cand.endswith(".py"):
            if Path(cand).is_file():
                return [sys.executable, cand]
            continue
        if Path(cand).is_file() or shutil.which(cand):
            return [cand]
    return None


_TSC_LINE_RE = re.compile(r"^(.+?)\((\d+),(\d+)\): (error|warning) TS(\d+): (.*)$")


def _parse_pyright_output(stdout: str, root: Path) -> list[dict[str, Any]]:
    start = stdout.find("{")
    if start < 0:
        return []
    try:
        data = json.loads(stdout[start:])
    except ValueError:
        return []
    out: list[dict[str, Any]] = []
    for g in data.get("generalDiagnostics") or []:
        f = str(g.get("file", ""))
        try:
            rel = Path(f).resolve().relative_to(root.resolve()).as_posix() if f else f
        except ValueError:
            rel = Path(f).name
        rng = (g.get("range") or {}).get("start") or {}
        out.append({
            "path": rel,
            "line": int(rng.get("line", 0)) + 1,
            "column": int(rng.get("character", 0)) + 1,
            "severity": str(g.get("severity", "error")),
            "message": str(g.get("message", ""))[:300],
            "rule": str(g.get("rule", "")),
            "source": "pyright",
        })
    return out


def _parse_tsc_output(stdout: str, root: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for line in stdout.splitlines():
        m = _TSC_LINE_RE.match(line.strip())
        if not m:
            continue
        f, ln, col, sev, code, msg = m.groups()
        try:
            rel = Path(f).resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            rel = Path(f).name
        out.append({
            "path": rel, "line": int(ln), "column": int(col),
            "severity": sev, "message": msg[:300],
            "rule": f"TS{code}", "source": "tsc",
        })
    return out


def _pyright_ls_argv() -> list[str] | None:
    """定位 pyright 语言服务器（stdio）argv：环境覆盖 YOAI_PYRIGHT_LS_BIN 优先
    （.py 替身按 sys.executable 解释），否则 PATH 的 pyright-langserver
    （basedpyright-langserver 兜底）；Windows .cmd shim 经 COMSPEC 启动。"""
    env_bin = os.environ.get("YOAI_PYRIGHT_LS_BIN", "").strip()
    candidates = [env_bin] if env_bin else [
        shutil.which("pyright-langserver") or "",
        shutil.which("basedpyright-langserver") or "",
    ]
    for cand in candidates:
        if not cand:
            continue
        if cand.endswith(".py"):
            if Path(cand).is_file():
                return [sys.executable, cand]
            continue
        resolved = cand if Path(cand).is_file() else shutil.which(cand)
        if not resolved:
            continue
        if resolved.lower().endswith((".cmd", ".bat")):
            return [os.environ.get("COMSPEC", "cmd.exe"), "/c", resolved, "--stdio"]
        return [resolved, "--stdio"]
    return None


def _ts_ls_argv() -> list[str] | None:
    """定位 typescript-language-server（stdio）argv：环境覆盖 YOAI_TSLS_BIN 优先
    （.py 替身按 sys.executable 解释），否则 PATH 的 typescript-language-server；
    Windows .cmd shim 经 COMSPEC 启动，参数同 pyright 需 --stdio。"""
    env_bin = os.environ.get("YOAI_TSLS_BIN", "").strip()
    cand = env_bin or shutil.which("typescript-language-server") or ""
    if not cand:
        return None
    if cand.endswith(".py"):
        return [sys.executable, cand] if Path(cand).is_file() else None
    resolved = cand if Path(cand).is_file() else shutil.which(cand)
    if not resolved:
        return None
    if resolved.lower().endswith((".cmd", ".bat")):
        return [os.environ.get("COMSPEC", "cmd.exe"), "/c", resolved, "--stdio"]
    return [resolved, "--stdio"]


#: LSP 查询支持的 TS/JS 后缀与对应 languageId（.py 走 pyright、其余走 typescript-language-server）。
_LSP_TS_SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs"}
_LSP_LANGUAGE_IDS = {".py": "python", ".ts": "typescript", ".tsx": "typescriptreact",
                     ".js": "javascript", ".jsx": "javascriptreact", ".mts": "typescript",
                     ".cts": "typescript", ".mjs": "javascript", ".cjs": "javascript"}


def _lsp_server_label(suffix: str) -> str:
    """按后缀给服务器名（回执 servers_checked 用）。"""
    return "pyright-langserver" if suffix.lower() == ".py" else "typescript-language-server"


def _lsp_server_for(target: Path) -> list[str] | None:
    """按文件后缀选语言服务器 argv（Python→pyright，TS/JS→typescript-language-server）。"""
    suffix = target.suffix.lower()
    if suffix == ".py":
        return _pyright_ls_argv()
    if suffix in _LSP_TS_SUFFIXES:
        return _ts_ls_argv()
    return None


class _LspClient:
    """stdio LSP 连接（Content-Length 帧）：initialize→didOpen→请求→shutdown。

    服务器反向请求一律回 result=null（不给工作区编辑/注册能力）；进程退出时
    读线程 EOF 立即唤醒所有待响请求并以异常失败（池化下触发换会话重试，
    避免干等满超时）。stderr 丢弃防管道阻塞。会话生命周期由 _LspSession 池管理。"""

    def __init__(self, argv: list[str], root: Path) -> None:
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, cwd=str(root))
        self._next_id = 0
        self._results: dict[int, dict[str, Any]] = {}
        self._events: dict[int, threading.Event] = {}
        self._lock = threading.Lock()
        self._dead = False
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _fail_pending(self) -> None:
        with self._lock:
            self._dead = True
            events = list(self._events.values())
        for ev in events:
            ev.set()

    def _send(self, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if self.proc.stdin is None:
            raise RuntimeError("LSP 进程 stdin 不可用")
        self.proc.stdin.write(f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
        self.proc.stdin.flush()

    def _read_loop(self) -> None:
        try:
            self._read_loop_inner()
        finally:
            self._fail_pending()

    def _read_loop_inner(self) -> None:
        stream = self.proc.stdout
        if stream is None:
            return
        while True:
            length = 0
            line = stream.readline()
            if not line:
                return
            while line not in (b"\r\n", b"\n", b""):
                if line.lower().startswith(b"content-length:"):
                    try:
                        length = int(line.split(b":", 1)[1].strip())
                    except ValueError:
                        length = 0
                line = stream.readline()
                if not line:
                    return
            if length <= 0:
                continue
            body = stream.read(length)
            try:
                msg = json.loads(body.decode("utf-8", "replace"))
            except ValueError:
                continue
            mid = msg.get("id")
            if "method" in msg:      # 服务器→客户端请求：回 null 后继续
                if mid is not None:
                    try:
                        self._send({"jsonrpc": "2.0", "id": mid, "result": None})
                    except Exception:  # noqa: BLE001 - 进程退出时发送失败可忽略
                        return
                continue
            if mid is not None:
                with self._lock:
                    self._results[int(mid)] = msg
                    ev = self._events.get(int(mid))
                if ev is not None:
                    ev.set()

    def request(self, method: str, params: Any, timeout: float = 25.0) -> Any:
        with self._lock:
            self._next_id += 1
            rid = self._next_id
            ev = threading.Event()
            self._events[rid] = ev
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        if not ev.wait(timeout):
            raise TimeoutError(f"LSP 请求超时：{method}")
        msg = self._results.get(rid)
        if msg is None:      # 被 EOF 唤醒但无响应：进程已退出
            raise RuntimeError(f"LSP 连接断开（进程退出）：{method}")
        if "error" in msg:
            raise RuntimeError(str(msg["error"])[:300])
        return msg.get("result")

    def notify(self, method: str, params: Any) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def close(self) -> None:
        try:
            self.request("shutdown", None, timeout=5.0)
        except Exception:  # noqa: BLE001 - 关闭尽力而为
            pass
        try:
            self.notify("exit", None)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.proc.wait(timeout=3)
        except Exception:  # noqa: BLE001
            try:
                self.proc.kill()
            except Exception:  # noqa: BLE001
                pass
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass


def _uri_to_path(uri: str) -> str:
    """file:// URI → 本地路径字符串（Windows 去多余前导斜杠）。"""
    from urllib.parse import unquote, urlparse
    fpath = unquote(urlparse(uri).path) if uri else ""
    if len(fpath) >= 3 and fpath[0] == "/" and fpath[2] == ":":
        fpath = fpath[1:]
    return fpath


def _rel_or_abs(path_str: str, base: Path) -> tuple[str, bool]:
    """根内返回相对路径与 True；根外返回原路径与 False。"""
    try:
        return Path(path_str).resolve().relative_to(base.resolve()).as_posix(), True
    except (ValueError, OSError):
        return path_str, False


class _LspSession:
    """长驻 LSP 会话：已初始化的 _LspClient + 打开文件版本表 + 串行锁。

    文件复用时以 didChange 全文同步刷新（服务器增量同步亦接受无 range 的全文变更），
    保证磁盘新内容总比缓存新。池化关闭见 _lsp_with_session。"""

    def __init__(self, argv: list[str], root: Path) -> None:
        self.client = _LspClient(argv, root)
        self.root = root
        self.opened: dict[str, int] = {}
        self.lock = threading.Lock()
        self.initialized = False
        self.last_used = time.monotonic()

    def alive(self) -> bool:
        return self.client.proc.poll() is None

    def ensure_initialized(self) -> None:
        if self.initialized:
            return
        root_uri = self.root.resolve().as_uri()
        self.client.request("initialize", {
            "processId": None, "rootUri": root_uri, "capabilities": {},
            "workspaceFolders": [{"uri": root_uri, "name": self.root.name}],
        }, timeout=25.0)
        self.client.notify("initialized", {})
        self.initialized = True

    def ensure_open(self, target: Path) -> str:
        uri = target.resolve().as_uri()
        text = target.read_text(encoding="utf-8")
        if uri in self.opened:
            self.opened[uri] += 1
            self.client.notify("textDocument/didChange", {
                "textDocument": {"uri": uri, "version": self.opened[uri]},
                "contentChanges": [{"text": text}],
            })
        else:
            self.opened[uri] = 1
            self.client.notify("textDocument/didOpen", {"textDocument": {
                "uri": uri,
                "languageId": _LSP_LANGUAGE_IDS.get(target.suffix.lower(), "python"),
                "version": 1, "text": text,
            }})
        return uri

    def close_quiet(self) -> None:
        try:
            self.client.close()
        except Exception:  # noqa: BLE001 - 关闭尽力而为
            pass


#: 会话池：键 (argv 元组, root) → 会话；上限与空闲回收防长驻泄漏。
_LSP_POOL: dict[tuple[tuple[str, ...], str], _LspSession] = {}
_LSP_POOL_LOCK = threading.Lock()
_LSP_POOL_MAX = 4
_LSP_IDLE_CLOSE_S = 120.0


def _lsp_pool_close_all() -> None:
    with _LSP_POOL_LOCK:
        sessions = list(_LSP_POOL.values())
        _LSP_POOL.clear()
    for sess in sessions:
        sess.close_quiet()


atexit.register(_lsp_pool_close_all)


def _lsp_acquire(argv: list[str], root: Path) -> _LspSession:
    key = (tuple(argv), str(root.resolve()))
    now = time.monotonic()
    with _LSP_POOL_LOCK:
        for k, sess in list(_LSP_POOL.items()):
            if not sess.alive() or now - sess.last_used > _LSP_IDLE_CLOSE_S:
                _LSP_POOL.pop(k, None)
                sess.close_quiet()
        sess = _LSP_POOL.get(key)
        if sess is None:
            if len(_LSP_POOL) >= _LSP_POOL_MAX:
                oldest_key = min(_LSP_POOL, key=lambda k: _LSP_POOL[k].last_used)
                _LSP_POOL.pop(oldest_key).close_quiet()
            sess = _LspSession(argv, root)
            _LSP_POOL[key] = sess
        sess.last_used = now
        return sess


def _lsp_evict(sess: _LspSession) -> None:
    with _LSP_POOL_LOCK:
        for k, v in list(_LSP_POOL.items()):
            if v is sess:
                _LSP_POOL.pop(k, None)
    sess.close_quiet()


def _lsp_with_session(root: Path, argv: list[str], target: Path, work: Any) -> Any:
    """在池化会话上执行 work(client, uri)：初始化→打开/刷新文件→work。

    会话死亡/超时 → 踢出池并以新会话重试一次（全部 LSP 操作只读，可安全重试）。
    YOAI_LSP_REUSE=0 时退回一次性会话（调试逃生门）。"""
    pooled = os.environ.get("YOAI_LSP_REUSE", "1") != "0"
    last_exc: Exception | None = None
    for _attempt in range(2):
        sess = _lsp_acquire(argv, root) if pooled else _LspSession(argv, root)
        try:
            with sess.lock:
                sess.ensure_initialized()
                uri = sess.ensure_open(target)
                result = work(sess.client, uri)
                sess.last_used = time.monotonic()
                return result
        except Exception as exc:  # noqa: BLE001 - 换新会话重试一次后如实抛出
            last_exc = exc
            _lsp_evict(sess)
        finally:
            if not pooled:
                sess.close_quiet()
    raise last_exc if last_exc is not None else RuntimeError("LSP 会话失败")


def _lsp_query(root: Path, target: Path, steps: Any,
               line0: int, char0: int) -> list[Any]:
    """对单个源文件做一次 LSP 查询并依次执行 steps，返回各步原始 result。

    steps 每项或为 (method, extra_params) 元组（extra 并入 {textDocument, position}，
    references 的 context、rename 的 newName 走这里），或为 callable(results)->list 元组，
    按前序结果动态生成后续请求（call hierarchy 的 prepare→follow 走这里）。"""
    argv = _lsp_server_for(target)
    if argv is None:
        raise RuntimeError(f"未找到 {_lsp_server_label(target.suffix)}")

    def _run(client: _LspClient, uri: str) -> list[Any]:
        results: list[Any] = []
        for step in steps:
            batch = step(results) if callable(step) else [step]
            for method, extra in batch:
                params: dict[str, Any] = {
                    "textDocument": {"uri": uri},
                    "position": {"line": line0, "character": char0},
                }
                params.update(extra or {})
                results.append(client.request(method, params, timeout=25.0))
        return results

    return _lsp_with_session(root, argv, target, _run)


def _lsp_workspace_query(root: Path, argv: list[str], anchor: Path, query: str) -> Any:
    """workspace/symbol 专用查询：池化会话先 didOpen 锚点文件把项目加载进服务器
    （pyright/tls 在零打开文件时返回空/报错，真机验证），再查符号。"""
    return _lsp_with_session(
        root, argv, anchor,
        lambda client, uri: client.request("workspace/symbol", {"query": query}, timeout=25.0))


def code_tool_specs(root: str | Path, *, on_change: OnChange | None = None) -> list[Any]:
    """为生效根构造代码工具规格（grep/glob/patch_text/git_*/run_tests）。"""
    base = Path(root).resolve()

    def _err(message: str) -> str:
        return json.dumps({"error": message}, ensure_ascii=False)

    def grep_search(pattern: str, path: str = "", glob: str = "",
                    max_results: int = 100) -> str:
        """在生效根内按正则搜索文本行（如 pattern="class.*Agent"）。

        跳过二进制、超过 1MB 的文件与常见忽略目录；path 可限定子目录/文件，
        glob 可限定文件名模式（如 "*.py"）。找符号定义/引用点先用它，不要逐个文件读。
        """
        pattern = str(pattern or "")
        if not pattern:
            return _err("pattern 为空：请给出要搜索的正则。")
        try:
            regex = re.compile(pattern)
        except re.error as exc:
            return _err(f"正则不合法：{exc}")
        start = _resolve_in_root(base, path)
        if start is None or not start.exists():
            return _err(f"path 不在生效根内或不存在：{path}")
        patterns = _gitignore_patterns(base)
        limit = max(1, min(int(max_results or 100), _MAX_RESULTS_HARD))
        matches: list[dict[str, Any]] = []
        scanned = 0
        truncated = False
        for full, rel in _walk_files(base, start, patterns):
            if glob and not fnmatch.fnmatchcase(Path(rel).name, str(glob)):
                continue
            text = _read_text_file(full, _MAX_FILE_BYTES)
            if text is None:
                continue
            scanned += 1
            for lineno, line in enumerate(text.splitlines(), 1):
                if regex.search(line):
                    if len(matches) >= limit:
                        truncated = True
                        break
                    matches.append({
                        "path": rel, "line": lineno,
                        "text": line.strip()[:_MAX_LINE_CHARS],
                    })
            if truncated:
                break
        return json.dumps({
            "pattern": pattern, "scanned_files": scanned,
            "matches": matches, "truncated": truncated,
        }, ensure_ascii=False)

    def glob_files(pattern: str = "**/*.py", path: str = "") -> str:
        """按 glob 模式列文件（如 "**/*.py"、"src/**/*.tsx"），相对路径返回。

        跳过常见忽略目录；结果上限 500 条，超出时 truncated 为真，请缩小模式。
        """
        pattern = str(pattern or "**/*").strip()
        start = _resolve_in_root(base, path)
        if start is None or not start.exists():
            return _err(f"path 不在生效根内或不存在：{path}")
        if start.is_file():
            start = start.parent
        patterns = _gitignore_patterns(base)
        out: list[str] = []
        truncated = False
        for _full, rel in _walk_files(base, start, patterns):
            rel_from_start = rel
            if start != base:
                try:
                    rel_from_start = _full.relative_to(start).as_posix()
                except ValueError:
                    rel_from_start = rel
            if fnmatch.fnmatchcase(rel_from_start, pattern) or \
                    fnmatch.fnmatchcase(rel, pattern):
                if len(out) >= _MAX_GLOB_HARD:
                    truncated = True
                    break
                out.append(rel)
        return json.dumps({"pattern": pattern, "files": out,
                           "truncated": truncated}, ensure_ascii=False)

    def patch_text(path: str, old_text: str, new_text: str,
                   expected_sha256: str = "") -> str:
        """精确替换文件中的一段文本：old_text 必须恰好出现一次，然后返回 diff 预览。

        改代码优先用它而不是整文件重写；改不到/出现多次会如实报错并说明次数。
        expected_sha256 可选：填**上次读取时看到的 sha256**，文件被改过就拒绝。
        """
        target = _resolve_in_root(base, path)
        if target is None or not target.is_file():
            return _err(f"文件不存在或不在生效根内：{path}")
        if target.stat().st_size > _MAX_PATCH_FILE_BYTES:
            return _err("文件超过 2MB，patch_text 不处理，请用文件工具或分段处理。")
        raw = target.read_bytes()
        want = str(expected_sha256 or "").strip().lower()
        if want and hashlib.sha256(raw).hexdigest() != want:
            return _err("冲突：文件已被修改（sha256 不符），请重新读取后再改。")
        try:
            raw_text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return _err("文件不是 UTF-8 文本，patch_text 不处理。")
        # 行尾归一：内部统一 \n 处理（diff 干净、计数准确），写回时按原主导行尾
        # 还原并用 write_bytes 落盘——避免文本模式在 Windows 上把 \r\n 双写成 \r\r\n。
        newline = "\r\n" if "\r\n" in raw_text else "\n"
        before = raw_text.replace("\r\n", "\n").replace("\r", "\n")
        old = str(old_text or "").replace("\r\n", "\n").replace("\r", "\n")
        if not old:
            return _err("old_text 为空：请给出要替换的原文片段。")
        count = before.count(old)
        if count != 1:
            return _err(
                f"old_text 在文件中出现 {count} 次（需要恰好 1 次），"
                "请扩大片段让它唯一，或先读文件确认定位。")
        after = before.replace(old, str(new_text or "").replace("\r\n", "\n").replace("\r", "\n"), 1)
        try:
            target.write_bytes(after.replace("\n", newline).encode("utf-8"))
        except OSError as exc:
            return _err(f"写入失败：{type(exc).__name__}: {exc}")
        if on_change is not None:
            try:
                on_change("patch_text", path, before, after)
            except Exception:  # noqa: BLE001 - 记录失败不影響已成功的写入
                pass
        diff = "".join(difflib.unified_diff(
            before.splitlines(keepends=True), after.splitlines(keepends=True),
            fromfile=path, tofile=path))
        diff_capped, diff_truncated = _cap_text(diff, 8000)
        rel = target.relative_to(base).as_posix()
        return json.dumps({
            "path": rel, "patched": True,
            "sha256": hashlib.sha256(after.encode("utf-8")).hexdigest(),
            "size": len(after.encode("utf-8")),
            "diff": diff_capped, "diff_truncated": diff_truncated,
        }, ensure_ascii=False)

    def git_status(path: str = "") -> str:
        """查看 git 工作区状态（已改/未跟踪文件列表）。只读。

        path 可填子目录限定范围。不是 git 仓库时如实说明。
        """
        args = ["status", "--porcelain=v1", "-uall"]
        if str(path or "").strip():
            if _resolve_in_root(base, str(path)) is None:
                return _err(f"path 不在生效根内：{path}")
            args += ["--", str(path)]
        code, out, err = _run_git(base, args)
        if code is None:
            return _err(err or "git 不可用")
        if code != 0:
            return _err(f"不是 git 仓库或状态读取失败：{err.strip()[:300]}")
        capped, truncated = _cap_text(out, 8000)
        return json.dumps({"changed": capped.splitlines(),
                           "truncated": truncated,
                           "count": len(out.splitlines()) if out else 0},
                          ensure_ascii=False)

    def git_diff(path: str = "", staged: bool = False) -> str:
        """查看 git 改动内容（相对 HEAD 的 diff；staged=true 只看已暂存部分）。

        输出截断到 16000 字符（截断时 truncated 为真）；path 可限定文件/目录。
        """
        if str(path or "").strip() and _resolve_in_root(base, str(path)) is None:
            return _err(f"path 不在生效根内：{path}")
        base_args = ["diff", "--cached"] if staged else ["diff", "HEAD"]
        code_s, stat, err_s = _run_git(base, [*base_args, "--stat"] +
                                       (["--", str(path)] if str(path or "").strip() else []))
        if code_s is None:
            return _err(err_s or "git 不可用")
        if code_s != 0:
            return _err(f"不是 git 仓库或 diff 读取失败：{err_s.strip()[:300]}")
        _code, body, _err2 = _run_git(
            base, [*base_args] + (["--", str(path)] if str(path or "").strip() else []))
        combined = (stat or "") + body
        capped, truncated = _cap_text(combined)
        return json.dumps({"diff": capped, "truncated": truncated},
                          ensure_ascii=False)

    def run_tests(target: str = "") -> str:
        """运行仓库测试并回退出码与尾部输出（pytest/npm/go/cargo 按文件识别）。

        target 可选：仅 pytest 支持，填测试路径或 nodeid（如 "tests/test_x.py::test_y"）。
        这会执行仓库代码，走审批确认；失败时先看这里的输出定位，不要盲目重跑。
        """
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

    def file_outline(path: str) -> str:
        """列出一个源文件的符号大纲：函数/类名、种类与行号（Python 走 ast，其余语言行级正则）。
        找定义时先用它定位行号，再精读局部，不要整文件读进来猜。"""
        target = _resolve_in_root(base, path)
        if target is None:
            return _err(f"path 不在生效根内：{path}")
        if not target.is_file():
            return _err(f"不是文件：{path}")
        try:
            text = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return _err(f"读取文件失败：{exc}")
        rel = target.relative_to(base.resolve()).as_posix()
        symbols = _extract_symbols(target.suffix.lower(), text)
        return json.dumps({"path": rel, "symbols": symbols[:300],
                           "truncated": len(symbols) > 300}, ensure_ascii=False)

    # ---- 仓库符号索引（search_symbols / find_references 共用，mtime/size 增量缓存） ----
    _index_cache: dict[str, tuple[int, int, list[dict[str, Any]]]] = {}

    def _indexed_symbols() -> list[dict[str, Any]]:
        """全仓符号索引：遍历生效根源码文件提取符号，按 (mtime_ns,size) 缓存复用。"""
        patterns = _gitignore_patterns(base)
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        scanned = 0
        for abs_path, rel in _walk_files(base, base, patterns):
            p = Path(abs_path)
            if p.suffix.lower() not in _SYMBOL_EXTS:
                continue
            scanned += 1
            if scanned > _MAX_INDEX_FILES:
                break
            try:
                st = p.stat()
            except OSError:
                continue
            key = str(p)
            seen.add(key)
            cached = _index_cache.get(key)
            if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
                syms = cached[2]
            else:
                text = _read_text_file(p, _MAX_INDEX_FILE_BYTES)
                if text is None:
                    syms = []
                else:
                    syms = [{**s, "path": rel}
                            for s in _extract_symbols(p.suffix.lower(), text)]
                _index_cache[key] = (st.st_mtime_ns, st.st_size, syms)
            out.extend(syms)
        for stale in [k for k in _index_cache if k not in seen]:
            del _index_cache[stale]
        return out

    def search_symbols(query: str, kind: str = "", max_results: int = 50) -> str:
        """在生效根的符号索引里找定义（函数/类/类型）：按名精确>前缀>子串>子序列排序。

        找定义优先用它（全仓一次定位），结果带文件与行号；kind 可限定
        function/class/type。模糊时 query 给片段（如 "compute"）即可。"""
        q = str(query or "").strip()
        if not q:
            return _err("query 为空：请给出符号名或片段。")
        ql = q.lower()
        kindl = str(kind or "").strip().lower()

        def _score(name: str) -> int | None:
            nl = name.lower()
            if name == q:
                return 0
            if nl == ql:
                return 1
            if nl.startswith(ql):
                return 2
            if ql in nl:
                return 3
            it = iter(nl)
            return 4 if all(ch in it for ch in ql) else None

        hits: list[tuple[int, dict[str, Any]]] = []
        for s in _indexed_symbols():
            if kindl and s["kind"] != kindl:
                continue
            sc = _score(s["name"])
            if sc is not None:
                hits.append((sc, s))
        hits.sort(key=lambda t: (t[0], t[1]["path"], t[1]["line"]))
        limit = max(1, min(int(max_results or 50), 200))
        return json.dumps({
            "query": q, "total": len(hits),
            "symbols": [{k: s[k] for k in ("name", "kind", "path", "line", "signature")}
                        for _sc, s in hits[:limit]],
            "truncated": len(hits) > limit,
        }, ensure_ascii=False)

    def find_references(name: str, path: str = "") -> str:
        """找某个符号名的全部引用（整词匹配，分文件列出行，定义行标 is_definition）。

        path 可限定子目录/文件缩小范围。先用 search_symbols 确认定义，再用它看调用方。"""
        nm = str(name or "").strip()
        if not re.fullmatch(r"[A-Za-z_$][\w$]*(\.[A-Za-z_$][\w$]*)*", nm):
            return _err(f"符号名不合法：{name}")
        start = _resolve_in_root(base, path)
        if start is None or not start.exists():
            return _err(f"path 不在生效根内或不存在：{path}")
        rx = re.compile(r"(?<![\w$])" + re.escape(nm) + r"(?![\w$])")
        defs = {(s["path"], s["line"]) for s in _indexed_symbols() if s["name"] == nm}
        patterns = _gitignore_patterns(base)
        files: list[dict[str, Any]] = []
        total = 0
        for abs_path, rel in _walk_files(base, start, patterns):
            p = Path(abs_path)
            if p.suffix.lower() not in _SYMBOL_EXTS and p.suffix.lower() not in (".md", ".txt", ".rst"):
                continue
            text = _read_text_file(p, _MAX_INDEX_FILE_BYTES)
            if text is None:
                continue
            hits = []
            for i, line in enumerate(text.splitlines(), start=1):
                if rx.search(line):
                    hits.append({"line": i, "text": line.strip()[:200],
                                 "is_definition": (rel, i) in defs})
                    if len(hits) >= 20:
                        break
            if hits:
                files.append({"path": rel, "hits": hits})
                total += len(hits)
            if total >= 200:
                break
        return json.dumps({"name": nm, "total_hits": total, "files": files,
                           "truncated": total >= 200}, ensure_ascii=False)

    def lsp_diagnostics(path: str = "") -> str:
        """对生效根（或指定文件/目录）跑本机语言服务器诊断，返回错误/警告列表。

        Python 用 pyright，TS/JS 用项目本地 tsc（均固定二进制、无 shell、不执行
        目标代码）。服务器不可用时如实返回 available=false，不假装检查过——
        改完代码后用它先核对类型/语法错误，比整批跑测试更快定位。"""
        target = _resolve_in_root(base, path)
        if target is None or not target.exists():
            return _err(f"path 不在生效根内或不存在：{path}")
        suffix = target.suffix.lower() if target.is_file() else ""
        if target.is_file():
            want_py = suffix == ".py"
            want_ts = suffix in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
        else:
            want_py = want_ts = True
        diagnostics: list[dict[str, Any]] = []
        checked: list[str] = []
        notes: list[str] = []
        jobs: list[tuple[str, list[str], float]] = []
        if want_py:
            argv = _lsp_argv("pyright", base)
            if argv:
                jobs.append(("pyright", [*argv, "--outputjson", str(target)], 120.0))
            else:
                notes.append("未找到 pyright（可用 YOAI_PYRIGHT_BIN 指定，或安装 pyright）")
        if want_ts:
            argv = _lsp_argv("tsc", base)
            if argv:
                tsconfig = (base / "tsconfig.json")
                anchor = target if target.is_dir() else target.parent
                if not tsconfig.is_file() and (anchor / "tsconfig.json").is_file():
                    tsconfig = anchor / "tsconfig.json"
                if tsconfig.is_file():
                    args = ["--noEmit", "--pretty", "false", "-p", str(tsconfig)]
                elif target.is_file():
                    args = ["--noEmit", "--pretty", "false", str(target)]
                else:
                    notes.append("无 tsconfig.json 且未指定文件，跳过 tsc")
                    args = []
                if args:
                    jobs.append(("tsc", [*argv, *args], 180.0))
            else:
                notes.append("未找到 tsc（项目 node_modules/.bin 或 PATH 均无）")
        for kind, cmd, timeout in jobs:
            try:
                proc = subprocess.run(cmd, cwd=str(base), capture_output=True,
                                      text=True, encoding="utf-8", errors="replace",
                                      timeout=timeout)
            except (OSError, subprocess.TimeoutExpired) as exc:
                notes.append(f"{kind} 启动/运行失败：{exc}")
                continue
            checked.append(kind)
            if kind == "pyright":
                diagnostics.extend(_parse_pyright_output(proc.stdout or "", base))
            else:
                diagnostics.extend(_parse_tsc_output((proc.stdout or "") + (proc.stderr or ""), base))
        rel = (target.relative_to(base.resolve()).as_posix()
               if target != base.resolve() else "")
        return json.dumps({
            "path": rel, "available": bool(checked), "servers_checked": checked,
            "diagnostics": diagnostics[:100], "truncated": len(diagnostics) > 100,
            "notes": notes,
        }, ensure_ascii=False)

    def _lsp_position(path: str, line: int, character: int):
        """校验 LSP 查询入参：返回 (target, line0, char0, error_json|None)。"""
        try:
            line_i, char_i = int(line), int(character)
        except (TypeError, ValueError):
            return None, 0, 0, _err("line/character 必须是整数（1 起）")
        if line_i < 1 or char_i < 1:
            return None, 0, 0, _err("line/character 为 1 起")
        target = _resolve_in_root(base, path)
        if target is None or not target.is_file():
            return None, 0, 0, _err(f"path 不在生效根内或不是文件：{path}")
        return target, line_i - 1, char_i - 1, None

    def _lsp_unavailable(notes: list[str]) -> str:
        return json.dumps({"available": False, "servers_checked": [], "notes": notes},
                          ensure_ascii=False)

    def _lsp_target_checks(target: Path):
        """后缀（Python/TS/JS）+ 对应服务器存在校验，返回 error_json|None。"""
        suffix = target.suffix.lower()
        if suffix != ".py" and suffix not in _LSP_TS_SUFFIXES:
            return _lsp_unavailable(
                ["当前 LSP 查询仅支持 Python 与 TypeScript/JavaScript 文件，"
                 f"目标是 {target.suffix or '未知'} 文件"])
        if _lsp_server_for(target) is None:
            if suffix == ".py":
                note = "未找到 pyright-langserver（可安装 pyright 或用 YOAI_PYRIGHT_LS_BIN 指定）"
            else:
                note = ("未找到 typescript-language-server"
                        "（npm i -g typescript-language-server typescript，或用 YOAI_TSLS_BIN 指定）")
            return _lsp_unavailable([note])
        return None

    def _lsp_ready(path: str, line: int, character: int):
        """带坐标的四工具共用前置校验：坐标/根内文件/Python 后缀/服务器存在。

        返回 (target, line0, char0, error_json|None)，error 非空即刻原样回给调用方。"""
        target, line0, char0, err = _lsp_position(path, line, character)
        if err:
            return None, 0, 0, err
        assert target is not None
        err = _lsp_target_checks(target)
        if err:
            return None, 0, 0, err
        return target, line0, char0, None

    def _lsp_file_ready(path: str):
        """无坐标版前置校验（lsp_outline 用）：文件存在/根内/Python/服务器。"""
        target = _resolve_in_root(base, path)
        if target is None or not target.is_file():
            return None, _err(f"path 不在生效根内或不是文件：{path}")
        err = _lsp_target_checks(target)
        if err:
            return None, err
        return target, None

    def _lsp_locations(result: Any) -> list[dict[str, Any]]:
        """归一化 Location/LocationLink 结果为 [{path, line, column, in_root}]（1 起）。"""
        items = result if isinstance(result, list) else ([result] if isinstance(result, dict) else [])
        out: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            uri = str(item.get("uri") or item.get("targetUri") or "")
            rng = item.get("targetRange") or item.get("range") or {}
            start = rng.get("start") or {}
            rel, in_root = _rel_or_abs(_uri_to_path(uri), base)
            out.append({"path": rel, "line": int(start.get("line", 0)) + 1,
                        "column": int(start.get("character", 0)) + 1, "in_root": in_root})
        return out

    def lsp_hover(path: str, line: int, character: int) -> str:
        """对 Python/TypeScript 文件指定位置（行/列均 1 起）查 hover：类型签名与文档。

        走本机语言服务器（Python: pyright-langserver；TS/JS: typescript-language-server；一次性会话）；服务器不可用时如实
        available=false 并说明，可用 search_symbols 看签名作退路。"""
        target, line0, char0, err = _lsp_ready(path, line, character)
        if err:
            return err
        assert target is not None
        try:
            result = _lsp_query(base, target, [("textDocument/hover", {})], line0, char0)[0]
        except Exception as exc:  # noqa: BLE001 - 会话失败如实回报不假装
            return _lsp_unavailable([f"LSP 会话失败：{exc}"])
        text = ""
        if isinstance(result, dict):
            contents = result.get("contents")
            if isinstance(contents, dict):
                text = str(contents.get("value", ""))
            elif isinstance(contents, str):
                text = contents
            elif isinstance(contents, list):
                parts = []
                for c in contents:
                    if isinstance(c, dict):
                        parts.append(str(c.get("value", "")))
                    elif isinstance(c, str):
                        parts.append(c)
                text = "\n".join(parts)
        rel = target.relative_to(base.resolve()).as_posix()
        return json.dumps({"available": True, "servers_checked": [_lsp_server_label(target.suffix)],
                           "path": rel, "line": int(line), "character": int(character),
                           "hover": text}, ensure_ascii=False)

    def lsp_definition(path: str, line: int, character: int) -> str:
        """对 Python 文件指定位置（行/列均 1 起）查定义位置（走本机语言服务器，见 lsp_hover 说明）。

        返回 locations：path（根内给相对路径、根外给原路径并标 in_root=false）、
        line/column（1 起）。服务器不可用时如实 available=false。"""
        target, line0, char0, err = _lsp_ready(path, line, character)
        if err:
            return err
        assert target is not None
        try:
            result = _lsp_query(base, target, [("textDocument/definition", {})], line0, char0)[0]
        except Exception as exc:  # noqa: BLE001
            return _lsp_unavailable([f"LSP 会话失败：{exc}"])
        return json.dumps({"available": True, "servers_checked": [_lsp_server_label(target.suffix)],
                           "locations": _lsp_locations(result)}, ensure_ascii=False)

    def _lsp_edit_plan(edit: Any) -> list[dict[str, Any]]:
        """归一化 WorkspaceEdit 为逐处改名计划（带原文切片），不落盘。"""
        if not isinstance(edit, dict):
            return []
        by_uri: dict[str, list[Any]] = {}
        changes = edit.get("changes")
        if isinstance(changes, dict):
            for uri, edits in changes.items():
                if isinstance(edits, list):
                    by_uri[str(uri)] = edits
        doc_changes = edit.get("documentChanges")
        if isinstance(doc_changes, list):
            for dc in doc_changes:
                if isinstance(dc, dict):
                    uri = str((dc.get("textDocument") or {}).get("uri") or "")
                    edits = dc.get("edits")
                    if uri and isinstance(edits, list):
                        by_uri[uri] = edits
        out: list[dict[str, Any]] = []
        line_cache: dict[str, list[str]] = {}
        for uri, edits in by_uri.items():
            fpath = _uri_to_path(uri)
            rel, in_root = _rel_or_abs(fpath, base)
            if fpath not in line_cache:
                try:
                    line_cache[fpath] = Path(fpath).read_text(encoding="utf-8").splitlines()
                except OSError:
                    line_cache[fpath] = []
            lines = line_cache[fpath]
            for e in edits:
                if not isinstance(e, dict):
                    continue
                rng = e.get("range") or {}
                start = rng.get("start") or {}
                end = rng.get("end") or {}
                sl, sc = int(start.get("line", 0)), int(start.get("character", 0))
                el, ec = int(end.get("line", sl)), int(end.get("character", sc))
                old_text = ""
                if sl == el and 0 <= sl < len(lines):
                    old_text = lines[sl][sc:ec]
                out.append({"path": rel, "in_root": in_root,
                            "line": sl + 1, "column": sc + 1,
                            "end_line": el + 1, "end_column": ec + 1,
                            "old_text": old_text,
                            "new_text": str(e.get("newText", ""))})
        return out

    def lsp_references(path: str, line: int, character: int,
                       include_declaration: bool = True) -> str:
        """对 Python 文件指定位置（行/列均 1 起）查全部引用（走本机语言服务器，见 lsp_hover 说明）。

        比文本找引用精确（区分同名/遮蔽）；跨文件结果取决于服务器的导入解析
        （src 布局下可能漏个别文件，必要时用 find_references 复核）。
        include_declaration 决定是否含定义处本身。
        返回 locations（1 起；根外标 in_root=false）。服务器不可用如实 available=false。"""
        target, line0, char0, err = _lsp_ready(path, line, character)
        if err:
            return err
        assert target is not None
        include = include_declaration if isinstance(include_declaration, bool) else str(include_declaration).lower() not in ("false", "0", "no")
        try:
            result = _lsp_query(base, target,
                                [("textDocument/references", {"context": {"includeDeclaration": include}})],
                                line0, char0)[0]
        except Exception as exc:  # noqa: BLE001
            return _lsp_unavailable([f"LSP 会话失败：{exc}"])
        return json.dumps({"available": True, "servers_checked": [_lsp_server_label(target.suffix)],
                           "include_declaration": include,
                           "locations": _lsp_locations(result)}, ensure_ascii=False)

    def lsp_rename(path: str, line: int, character: int, new_name: str) -> str:
        """预览重命名：对指定位置的符号先 prepareRename 校验再生成逐文件改名计划。

        只预览不落盘：返回 edits（path/行列/old_text→new_text，1 起）；确认无误后
        用 patch_text 逐处替换，替换失败不得声称已改名。位置不可重命名时
        renamable=false 并说明。"""
        new_name = str(new_name or "").strip()
        if not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", new_name):
            return _err("new_name 必须是合法标识符")
        target, line0, char0, err = _lsp_ready(path, line, character)
        if err:
            return err
        assert target is not None
        try:
            results = _lsp_query(base, target,
                                 [("textDocument/prepareRename", {}),
                                  ("textDocument/rename", {"newName": new_name})],
                                 line0, char0)
        except Exception as exc:  # noqa: BLE001
            return _lsp_unavailable([f"LSP 会话失败：{exc}"])
        prepare = results[0] if results else None
        if prepare is None:
            return json.dumps({"available": True, "servers_checked": [_lsp_server_label(target.suffix)],
                               "renamable": False, "new_name": new_name, "edits": [],
                               "notes": ["该位置不可重命名（prepareRename 无结果）"]},
                              ensure_ascii=False)
        plan = _lsp_edit_plan(results[1] if len(results) > 1 else None)
        return json.dumps({"available": True, "servers_checked": [_lsp_server_label(target.suffix)],
                           "renamable": True, "new_name": new_name,
                           "edits": plan[:100], "truncated": len(plan) > 100,
                           "notes": ["仅预览，未修改任何文件；请逐处复核后用 patch_text 应用"]},
                          ensure_ascii=False)

    _SYMBOL_KINDS = {1: "File", 2: "Module", 3: "Namespace", 4: "Package", 5: "Class",
                     6: "Method", 7: "Property", 8: "Field", 9: "Constructor", 10: "Enum",
                     11: "Interface", 12: "Function", 13: "Variable", 14: "Constant",
                     15: "String", 16: "Number", 17: "Boolean", 18: "Array", 19: "Object",
                     20: "Key", 21: "Null", 22: "EnumMember", 23: "Struct", 24: "Event",
                     25: "Operator", 26: "TypeParameter"}

    def _lsp_symbol_tree(items: Any, budget: list[int]) -> list[dict[str, Any]]:
        """归一化 documentSymbol 结果（递归）：优先 selectionRange 定位，兼容扁平 SymbolInformation。"""
        if budget[0] <= 0 or not isinstance(items, list):
            return []
        out: list[dict[str, Any]] = []
        for item in items:
            if budget[0] <= 0:
                break
            if not isinstance(item, dict):
                continue
            budget[0] -= 1
            rng = item.get("range") or (item.get("location") or {}).get("range") or {}
            sel = item.get("selectionRange") or rng
            start = (sel.get("start") or {})
            rng_start = (rng.get("start") or {})
            rng_end = (rng.get("end") or {})
            node: dict[str, Any] = {
                "name": str(item.get("name") or ""),
                "kind": _SYMBOL_KINDS.get(int(item.get("kind") or 0), "Unknown"),
                "line": int(start.get("line", rng_start.get("line", 0))) + 1,
                "column": int(start.get("character", rng_start.get("character", 0))) + 1,
                "end_line": int(rng_end.get("line", rng_start.get("line", 0))) + 1,
            }
            children = item.get("children")
            if isinstance(children, list) and children:
                node["children"] = _lsp_symbol_tree(children, budget)
            out.append(node)
        return out

    def lsp_outline(path: str) -> str:
        """用 LSP documentSymbol 给单个 Python/TS 文件出结构化大纲（带 kind 与行区）。

        比 file_outline 正则版精确；服务器给出层级时保留 children 树，pyright
        实际返回扁平表。服务器不可用时 available=false，请用 file_outline 退路。
        返回 symbols（1 起行列）。"""
        target, err = _lsp_file_ready(path)
        if err:
            return err
        assert target is not None
        try:
            result = _lsp_query(base, target, [("textDocument/documentSymbol", {})], 0, 0)[0]
        except Exception as exc:  # noqa: BLE001
            return _lsp_unavailable([f"LSP 会话失败：{exc}"])
        budget = [500]
        symbols = _lsp_symbol_tree(result, budget)
        rel = target.relative_to(base.resolve()).as_posix()
        return json.dumps({"available": True, "servers_checked": [_lsp_server_label(target.suffix)],
                           "path": rel, "symbols": symbols,
                           "truncated": budget[0] <= 0}, ensure_ascii=False)

    def _lsp_ch_item(item: Any) -> dict[str, Any]:
        """归一化 CallHierarchyItem：{name, kind, path, line, column, in_root}（1 起）。"""
        if not isinstance(item, dict):
            return {}
        rel, in_root = _rel_or_abs(_uri_to_path(str(item.get("uri") or "")), base)
        sel = item.get("selectionRange") or item.get("range") or {}
        start = sel.get("start") or {}
        return {"name": str(item.get("name") or ""),
                "kind": _SYMBOL_KINDS.get(int(item.get("kind") or 0), "Unknown"),
                "path": rel, "line": int(start.get("line", 0)) + 1,
                "column": int(start.get("character", 0)) + 1, "in_root": in_root}

    def _lsp_ch_calls(raw: Any, key: str) -> list[dict[str, Any]]:
        """归一化 incoming/outgoing 结果：[{caller|callee, ranges:[{line,column}]}]。"""
        out: list[dict[str, Any]] = []
        if not isinstance(raw, list):
            return out
        for entry in raw[:50]:
            if not isinstance(entry, dict):
                continue
            ranges = []
            for r in (entry.get("fromRanges") or [])[:20]:
                st = (r.get("start") or {}) if isinstance(r, dict) else {}
                ranges.append({"line": int(st.get("line", 0)) + 1,
                               "column": int(st.get("character", 0)) + 1})
            out.append({key: _lsp_ch_item(entry.get("from") or entry.get("to")), "ranges": ranges})
        return out

    def lsp_call_hierarchy(path: str, line: int, character: int, direction: str = "both") -> str:
        """调用层级：对函数/方法定义或引用处（行/列均 1 起）查谁调用它、它调用谁。

        direction：incoming（调用方）/ outgoing（被调用方）/ both（默认）。
        返回 items（层级项，最多 3 个）与按方向的调用列表（行列 1 起；根外
        标 in_root=false，如标准库）。位置无层级项时如实说明。"""
        direction = str(direction or "both").strip().lower()
        if direction not in ("incoming", "outgoing", "both"):
            return _err("direction 只能是 incoming / outgoing / both")
        target, line0, char0, err = _lsp_ready(path, line, character)
        if err:
            return err
        assert target is not None

        def _follow(done: list[Any]) -> list[tuple[str, dict[str, Any]]]:
            items = done[0] if done else None
            batch: list[tuple[str, dict[str, Any]]] = []
            if isinstance(items, list):
                for it in items[:3]:
                    if direction in ("incoming", "both"):
                        batch.append(("callHierarchy/incomingCalls", {"item": it}))
                    if direction in ("outgoing", "both"):
                        batch.append(("callHierarchy/outgoingCalls", {"item": it}))
            return batch

        try:
            results = _lsp_query(base, target,
                                 [("textDocument/prepareCallHierarchy", {}), _follow],
                                 line0, char0)
        except Exception as exc:  # noqa: BLE001
            return _lsp_unavailable([f"LSP 会话失败：{exc}"])
        items_raw = results[0] if results else None
        payload: dict[str, Any] = {
            "available": True,
            "servers_checked": [_lsp_server_label(target.suffix)],
            "path": target.relative_to(base.resolve()).as_posix(),
            "direction": direction,
            "items": [_lsp_ch_item(it) for it in (items_raw[:3] if isinstance(items_raw, list) else [])],
        }
        if not isinstance(items_raw, list) or not items_raw:
            payload["notes"] = ["该位置没有调用层级项（请把行列放到函数/方法名或其引用上）"]
            return json.dumps(payload, ensure_ascii=False)
        idx = 1
        incoming: list[dict[str, Any]] = []
        outgoing: list[dict[str, Any]] = []
        for _ in items_raw[:3]:
            if direction in ("incoming", "both"):
                incoming.extend(_lsp_ch_calls(results[idx] if idx < len(results) else None, "caller"))
                idx += 1
            if direction in ("outgoing", "both"):
                outgoing.extend(_lsp_ch_calls(results[idx] if idx < len(results) else None, "callee"))
                idx += 1
        if direction in ("incoming", "both"):
            payload["incoming"] = incoming[:50]
        if direction in ("outgoing", "both"):
            payload["outgoing"] = outgoing[:50]
        return json.dumps(payload, ensure_ascii=False)

    _LSP_ANCHOR_EXCLUDE = {".git", "node_modules", ".venv", "venv", "__pycache__",
                           "dist", "target", ".workbuddy", ".mypy_cache", ".pytest_cache"}

    def _lsp_anchor(suffixes: set[str]) -> Path | None:
        """找一个该语言的源文件作 workspace/symbol 锚点（限量扫描，排除重目录）。"""
        budget = 20000
        for suf in sorted(suffixes):
            for p in sorted(base.rglob(f"*{suf}")):
                budget -= 1
                if budget <= 0:
                    return None
                if any(part in _LSP_ANCHOR_EXCLUDE for part in p.parts):
                    continue
                if p.is_file():
                    return p
        return None

    def _lsp_ws_flatten(items: Any, server: str, out: list[dict[str, Any]], cap: list[int]) -> None:
        """拍平 workspace/symbol 结果（SymbolInformation 优先，兼容层级 DocumentSymbol）。"""
        if cap[0] <= 0 or not isinstance(items, list):
            return
        for item in items:
            if cap[0] <= 0:
                return
            if not isinstance(item, dict):
                continue
            loc = item.get("location") or {}
            rng = item.get("range") or loc.get("range") or {}
            sel = item.get("selectionRange") or rng
            start = (sel.get("start") or rng.get("start") or {})
            rel, in_root = _rel_or_abs(_uri_to_path(str(loc.get("uri") or "")), base)
            out.append({"name": str(item.get("name") or ""),
                        "kind": _SYMBOL_KINDS.get(int(item.get("kind") or 0), "Unknown"),
                        "path": rel, "in_root": in_root,
                        "line": int(start.get("line", 0)) + 1,
                        "column": int(start.get("character", 0)) + 1,
                        "server": server})
            cap[0] -= 1
            children = item.get("children")
            if isinstance(children, list) and children:
                _lsp_ws_flatten(children, server, out, cap)

    def lsp_workspace_symbols(query: str, max_results: int = 50) -> str:
        """跨仓库按名模糊搜符号（LSP workspace/symbol）：Python 与 TS/JS 两路合并。

        与自研 search_symbols 互补：服务器理解真实符号表（别名/导入不算定义）。
        每路需一个锚点源文件把项目加载进服务器；服务器缺失/无锚点的语言如实
        在 notes 说明，不假装全量。返回 symbols（1 起行列，带 server 来源）。"""
        q = str(query or "").strip()
        if not q:
            return _err("query 不能为空")
        try:
            cap_n = max(1, min(200, int(max_results)))
        except (TypeError, ValueError):
            return _err("max_results 必须是整数")
        notes: list[str] = []
        checked: list[str] = []
        symbols: list[dict[str, Any]] = []
        plans = [("Python", {".py"}, _pyright_ls_argv, "pyright-langserver", "YOAI_PYRIGHT_LS_BIN"),
                 ("TypeScript", _LSP_TS_SUFFIXES, _ts_ls_argv, "typescript-language-server", "YOAI_TSLS_BIN")]
        for lang_name, suffixes, argv_fn, label, env_name in plans:
            argv = argv_fn()
            if argv is None:
                notes.append(f"{lang_name}：未找到 {label}（或用 {env_name} 指定）")
                continue
            anchor = _lsp_anchor(suffixes)
            if anchor is None:
                notes.append(f"{lang_name}：仓库内未找到锚点源文件，跳过该路")
                continue
            try:
                result = _lsp_workspace_query(base, argv, anchor, q)
            except Exception as exc:  # noqa: BLE001 - 单路失败不拖累另一路
                notes.append(f"{lang_name}：查询失败：{exc}")
                continue
            checked.append(label)
            _lsp_ws_flatten(result, label, symbols, [cap_n])
        # 跨语言去重（同文件/行/列/名只留一条）
        seen: set[tuple[str, int, int, str]] = set()
        deduped: list[dict[str, Any]] = []
        for sym in symbols:
            key = (sym["path"], sym["line"], sym["column"], sym["name"])
            if key in seen:
                continue
            seen.add(key)
            deduped.append(sym)
        return json.dumps({"available": bool(checked), "servers_checked": checked,
                           "query": q, "symbols": deduped[:cap_n],
                           "truncated": len(deduped) > cap_n, "notes": notes},
                          ensure_ascii=False)

    return [
        build_spec(grep_search),
        build_spec(glob_files),
        build_spec(patch_text),
        build_spec(git_status),
        build_spec(git_diff),
        build_spec(run_tests),
        build_spec(file_outline),
        build_spec(search_symbols),
        build_spec(find_references),
        build_spec(lsp_diagnostics),
        build_spec(lsp_hover),
        build_spec(lsp_definition),
        build_spec(lsp_references),
        build_spec(lsp_rename),
        build_spec(lsp_outline),
        build_spec(lsp_call_hierarchy),
        build_spec(lsp_workspace_symbols),
    ]


#: 代码工具名集合（权限白名单/证据标签/文档共用，避免两处维护漂移）。
CODE_TOOL_NAMES = frozenset({
    "grep_search", "glob_files", "patch_text", "git_status", "git_diff", "run_tests",
    "file_outline", "search_symbols", "find_references", "lsp_diagnostics",
    "lsp_hover", "lsp_definition", "lsp_references", "lsp_rename", "lsp_outline", "lsp_call_hierarchy", "lsp_workspace_symbols",
})
#: 其中纯只读的（run_tests 执行仓库代码、patch_text 写文件，均不在只读档）。
CODE_READONLY_TOOL_NAMES = frozenset({
    "grep_search", "glob_files", "git_status", "git_diff", "file_outline",
    "search_symbols", "find_references", "lsp_diagnostics",
    "lsp_hover", "lsp_definition", "lsp_references", "lsp_rename", "lsp_outline", "lsp_call_hierarchy", "lsp_workspace_symbols",
})
