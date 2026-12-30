"""搜索加速（零语义变化）与故障转移池内层重试收口的回归测试。"""

from __future__ import annotations

import fnmatch
import json
import os
from pathlib import Path

import pytest

from yoai.code_tools import common
from yoai.code_tools.tools_search import SearchTools
from yoai.models import OpenAICompatAdapter
from yoai.model_failover import ModelRouterProvider, _pool_inner_retries


def _legacy_ignored(rel_posix: str, patterns: list[str]) -> bool:
    parts = rel_posix.split("/")
    if any(part in common.IGNORED_DIRS for part in parts):
        return True
    for pat in patterns:
        p = pat.rstrip("/")
        if not p:
            continue
        anchored = p.startswith("/")
        p = p.lstrip("/")
        if "/" not in p:
            if any(fnmatch.fnmatchcase(part, p) for part in parts):
                return True
        else:
            if fnmatch.fnmatchcase(rel_posix, p) or fnmatch.fnmatchcase(rel_posix, p + "/*"):
                return True
            if anchored and fnmatch.fnmatchcase(rel_posix, p):
                return True
    return False


def _legacy_walk(root: Path, start: Path, patterns: list[str]):
    if start.is_file():
        rel = start.relative_to(root.resolve()).as_posix()
        if not _legacy_ignored(rel, patterns):
            yield start, rel
        return
    for dirpath, dirnames, filenames in os.walk(start):
        dirnames.sort()
        filenames.sort()
        kept = []
        for d in dirnames:
            full = Path(dirpath) / d
            rel = full.relative_to(root.resolve()).as_posix()
            if not _legacy_ignored(rel, patterns):
                kept.append(d)
        dirnames[:] = kept
        for name in filenames:
            full = Path(dirpath) / name
            rel = full.relative_to(root.resolve()).as_posix()
            if _legacy_ignored(rel, patterns):
                continue
            yield full, rel


def _legacy_grep(base: Path, pattern: str, path: str = "", glob: str = "", max_results: int = 100) -> str:
    try:
        regex = common.re.compile(pattern)
    except common.re.error as exc:
        return json.dumps({"error": f"正则不合法：{exc}"}, ensure_ascii=False)
    start = common._resolve_in_root(base, path)
    patterns = common._gitignore_patterns(base)
    limit = max(1, min(int(max_results or 100), common._MAX_RESULTS_HARD))
    matches = []
    scanned = 0
    truncated = False
    for full, rel in _legacy_walk(base, start, patterns):
        if glob and not fnmatch.fnmatchcase(Path(rel).name, str(glob)):
            continue
        if full.stat().st_size > common._MAX_FILE_BYTES:
            continue
        raw = full.read_bytes()
        if b"\x00" in raw[:4096]:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        scanned += 1
        for lineno, line in enumerate(text.splitlines(), 1):
            if regex.search(line):
                if len(matches) >= limit:
                    truncated = True
                    break
                matches.append({"path": rel, "line": lineno, "text": line.strip()[:common._MAX_LINE_CHARS]})
        if truncated:
            break
    return json.dumps({"pattern": pattern, "scanned_files": scanned, "matches": matches, "truncated": truncated}, ensure_ascii=False)


@pytest.fixture()
def tricky_tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "sub" / "deep").mkdir(parents=True)
    (root / ".git").mkdir()
    (root / "node_modules" / "pkg").mkdir(parents=True)
    (root / "build_cache").mkdir()
    (root / ".gitignore").write_text(
        "# comment\n*.log\n!keep.log\n/build_cache/\nsub/skipme.txt\nsub/*.tmp\n!anchored\n",
        encoding="utf-8",
    )
    files = {
        "a.py": "class ContextGovernor:\n    pass\n# contextgovernor lower\n",
        "b.PY": "contextgovernor = 1\n",
        "c.txt": "hello contextgovernor world\n第二行 ContextGovernor\n",
        "sub/d.py": "x = ContextGovernor\n" * 50,
        "sub/deep/e.md": "ContextGovernor docs\n",
        "sub/skipme.txt": "ContextGovernor skipped\n",
        "sub/foo.tmp": "ContextGovernor tmp\n",
        "sub/foo.log": "ContextGovernor log\n",
        "root.log": "ContextGovernor root log\n",
        ".git/config": "ContextGovernor git\n",
        "node_modules/pkg/index.js": "ContextGovernor node_modules\n",
        "build_cache/cache.py": "ContextGovernor build_cache\n",
        "anchored": "ContextGovernor anchored\n",
        "bin.py": "before\n\x00binary ContextGovernor\n",
        "bad_utf.py": "ContextGovernor\n",
    }
    for rel, content in files.items():
        data = content.encode("utf-8")
        if rel == "bad_utf.py":
            data = b"ContextGovernor \xff\xfe invalid utf8\n"
        (root / rel).write_bytes(data)
    (root / "huge.py").write_bytes(b"x = 'ContextGovernor'\n" * 50000)  # > 1MB
    return root


def test_walk_files_matches_legacy_exactly(tricky_tree: Path) -> None:
    patterns = common._gitignore_patterns(tricky_tree)
    for sub in ("", "sub", "a.py"):
        start = common._resolve_in_root(tricky_tree, sub)
        got = list(common._walk_files(tricky_tree, start, patterns))
        want = list(_legacy_walk(tricky_tree, start, patterns))
        assert [(str(p), r) for p, r in got] == [(str(p), r) for p, r in want]


@pytest.mark.parametrize("pattern", ["ContextGovernor", "contextgovernor", r"Context\w+", "中文"])
@pytest.mark.parametrize("glob", ["", "*.py", "*.PY", "*.txt"])
@pytest.mark.parametrize("max_results", [1, 3, 100])
def test_grep_search_json_byte_identical(tricky_tree: Path, pattern: str, glob: str, max_results: int) -> None:
    tools = SearchTools(tricky_tree)
    got = tools.grep_search(pattern, glob=glob, max_results=max_results)
    want = _legacy_grep(tricky_tree, pattern, glob=glob, max_results=max_results)
    assert got == want


def test_grep_search_path_subdir_and_file_byte_identical(tricky_tree: Path) -> None:
    tools = SearchTools(tricky_tree)
    for sub in ("sub", "sub/deep", "a.py"):
        assert tools.grep_search("ContextGovernor", path=sub) == _legacy_grep(tricky_tree, "ContextGovernor", path=sub)


def test_pool_inner_retries_defaults_and_overrides(tmp_path: Path) -> None:
    assert _pool_inner_retries({}) == 0
    assert _pool_inner_retries({"transport_retries": "2"}) == 2
    assert _pool_inner_retries({"retries": 1}) == 1
    assert _pool_inner_retries({"transport_retries": "bad"}) == 0

    providers = [
        {"id": "p1", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-test", "model": "m1"},
        {"id": "p2", "base_url": "http://127.0.0.1:8/v1", "api_key": "sk-test", "model": "m2", "transport_retries": 2},
    ]
    pool = ModelRouterProvider(providers, {}, data_dir=tmp_path / "data", audit=False)
    assert pool.entries["p1"]["adapter"].transport_retries == 0
    assert pool.entries["p2"]["adapter"].transport_retries == 2

    # 独立单渠道（无外层故障转移池兜底）默认重试保持原契约 2 次不变
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    solo = OpenAICompatAdapter(env_path=env_file, transport_retries=None)
    assert solo.transport_retries == 2
