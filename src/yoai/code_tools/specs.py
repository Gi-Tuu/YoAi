"""组装代码工具的 ToolSpec 列表。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from yai_core import build_spec

from .common import OnChange
from .tools_git import GitTools
from .tools_lsp import LspTools
from .tools_patch import PatchTools
from .tools_search import SearchTools
from .tools_symbols import SymbolTools
from .tools_test import TestRunner


def code_tool_specs(root: str | Path, *, on_change: OnChange | None = None) -> list[Any]:
    """为生效根构造代码工具规格（grep/glob/patch_text/git_*/run_tests）。"""
    base = Path(root).resolve()
    search = SearchTools(base)
    patch = PatchTools(base, on_change)
    git = GitTools(base)
    tests = TestRunner(base)
    symbols = SymbolTools(base)
    lsp = LspTools(base)
    return [
        build_spec(search.grep_search),
        build_spec(search.glob_files),
        build_spec(patch.patch_text),
        build_spec(git.git_status),
        build_spec(git.git_diff),
        build_spec(tests.run_tests),
        build_spec(symbols.file_outline),
        build_spec(symbols.search_symbols),
        build_spec(symbols.find_references),
        build_spec(lsp.lsp_diagnostics),
        build_spec(lsp.lsp_hover),
        build_spec(lsp.lsp_definition),
        build_spec(lsp.lsp_references),
        build_spec(lsp.lsp_rename),
        build_spec(lsp.lsp_outline),
        build_spec(lsp.lsp_call_hierarchy),
        build_spec(lsp.lsp_workspace_symbols),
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