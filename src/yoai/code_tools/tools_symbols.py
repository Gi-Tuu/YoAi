"""仓库符号大纲、索引、搜索与引用查找工具。"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .common import (
    _MAX_INDEX_FILE_BYTES,
    _MAX_INDEX_FILES,
    _SYMBOL_EXTS,
    _err,
    _extract_symbols,
    _gitignore_patterns,
    _read_text_file,
    _resolve_in_root,
    _walk_files,
)


class SymbolTools:
    def __init__(self, base: Path) -> None:
        self.base = base
        #: (绝对路径 -> (mtime_ns, size, 符号列表)) 增量缓存
        self._index_cache: dict[str, tuple[int, int, list[dict[str, Any]]]] = {}

    def file_outline(self, path: str) -> str:
        """列出一个源文件的符号大纲：函数/类名、种类与行号（Python 走 ast，其余语言行级正则）。
        找定义时先用它定位行号，再精读局部，不要整文件读进来猜。"""
        target = _resolve_in_root(self.base, path)
        if target is None:
            return _err(f"path 不在生效根内：{path}")
        if not target.is_file():
            return _err(f"不是文件：{path}")
        try:
            text = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return _err(f"读取文件失败：{exc}")
        rel = target.relative_to(self.base.resolve()).as_posix()
        symbols = _extract_symbols(target.suffix.lower(), text)
        return json.dumps({"path": rel, "symbols": symbols[:300],
                           "truncated": len(symbols) > 300}, ensure_ascii=False)

    def _indexed_symbols(self) -> list[dict[str, Any]]:
        """全仓符号索引：遍历生效根源码文件提取符号，按 (mtime_ns,size) 缓存复用。"""
        patterns = _gitignore_patterns(self.base)
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        scanned = 0
        for abs_path, rel in _walk_files(self.base, self.base, patterns):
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
            cached = self._index_cache.get(key)
            if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
                syms = cached[2]
            else:
                text = _read_text_file(p, _MAX_INDEX_FILE_BYTES)
                if text is None:
                    syms = []
                else:
                    syms = [{**s, "path": rel}
                            for s in _extract_symbols(p.suffix.lower(), text)]
                self._index_cache[key] = (st.st_mtime_ns, st.st_size, syms)
            out.extend(syms)
        for stale in [k for k in self._index_cache if k not in seen]:
            del self._index_cache[stale]
        return out

    def search_symbols(self, query: str, kind: str = "", max_results: int = 50) -> str:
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
        for s in self._indexed_symbols():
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

    def find_references(self, name: str, path: str = "") -> str:
        """找某个符号名的全部引用（整词匹配，分文件列出行，定义行标 is_definition）。

        path 可限定子目录/文件缩小范围。先用 search_symbols 确认定义，再用它看调用方。"""
        nm = str(name or "").strip()
        if not re.fullmatch(r"[A-Za-z_$][\w$]*(\.[A-Za-z_$][\w$]*)*", nm):
            return _err(f"符号名不合法：{name}")
        start = _resolve_in_root(self.base, path)
        if start is None or not start.exists():
            return _err(f"path 不在生效根内或不存在：{path}")
        rx = re.compile(r"(?<![\w$])" + re.escape(nm) + r"(?![\w$])")
        defs = {(s["path"], s["line"]) for s in self._indexed_symbols() if s["name"] == nm}
        patterns = _gitignore_patterns(self.base)
        files: list[dict[str, Any]] = []
        total = 0
        for abs_path, rel in _walk_files(self.base, start, patterns):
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