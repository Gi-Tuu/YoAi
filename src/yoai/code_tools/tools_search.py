"""文本与文件搜索工具。"""
from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path

from .common import (
    _MAX_FILE_BYTES,
    _MAX_GLOB_HARD,
    _MAX_LINE_CHARS,
    _MAX_RESULTS_HARD,
    _err,
    _gitignore_patterns,
    _read_text_file,
    _resolve_in_root,
    _walk_files,
)


class SearchTools:
    def __init__(self, base: Path) -> None:
        self.base = base

    def grep_search(self, pattern: str, path: str = "", glob: str = "",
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
        start = _resolve_in_root(self.base, path)
        if start is None or not start.exists():
            return _err(f"path 不在生效根内或不存在：{path}")
        patterns = _gitignore_patterns(self.base)
        limit = max(1, min(int(max_results or 100), _MAX_RESULTS_HARD))
        matches: list[dict] = []
        scanned = 0
        truncated = False
        search = regex.search
        glob_pat = str(glob) if glob else ""
        for full, rel in _walk_files(self.base, start, patterns):
            if glob_pat and not fnmatch.fnmatchcase(Path(rel).name, glob_pat):
                continue
            text = _read_text_file(full, _MAX_FILE_BYTES)
            if text is None:
                continue
            scanned += 1
            for lineno, line in enumerate(text.splitlines(), 1):
                if search(line):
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

    def glob_files(self, pattern: str = "**/*.py", path: str = "") -> str:
        """按 glob 模式列文件（如 "**/*.py"、"src/**/*.tsx"），相对路径返回。

        跳过常见忽略目录；结果上限 500 条，超出时 truncated 为真，请缩小模式。
        """
        pattern = str(pattern or "**/*").strip()
        start = _resolve_in_root(self.base, path)
        if start is None or not start.exists():
            return _err(f"path 不在生效根内或不存在：{path}")
        if start.is_file():
            start = start.parent
        patterns = _gitignore_patterns(self.base)
        out: list[str] = []
        truncated = False
        for full, rel in _walk_files(self.base, start, patterns):
            rel_from_start = rel
            if start != self.base:
                try:
                    rel_from_start = full.relative_to(start).as_posix()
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