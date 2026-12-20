"""LSP 客户端、会话池与诊断/查询底层工具。"""
from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any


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


# ================= LSP 结果归一化（供代码工具 handler 复用） =================

_SYMBOL_KINDS = {1: "File", 2: "Module", 3: "Namespace", 4: "Package", 5: "Class",
                 6: "Method", 7: "Property", 8: "Field", 9: "Constructor", 10: "Enum",
                 11: "Interface", 12: "Function", 13: "Variable", 14: "Constant",
                 15: "String", 16: "Number", 17: "Boolean", 18: "Array", 19: "Object",
                 20: "Key", 21: "Null", 22: "EnumMember", 23: "Struct", 24: "Event",
                 25: "Operator", 26: "TypeParameter"}


def _lsp_locations(result: Any, base: Path) -> list[dict[str, Any]]:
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


def _lsp_edit_plan(edit: Any, base: Path) -> list[dict[str, Any]]:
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


def _lsp_ch_item(item: Any, base: Path) -> dict[str, Any]:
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


def _lsp_ch_calls(raw: Any, key: str, base: Path) -> list[dict[str, Any]]:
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
        out.append({key: _lsp_ch_item(entry.get("from") or entry.get("to"), base), "ranges": ranges})
    return out


def _lsp_ws_flatten(items: Any, server: str, out: list[dict[str, Any]],
                    cap: list[int], base: Path) -> None:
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
            _lsp_ws_flatten(children, server, out, cap, base)