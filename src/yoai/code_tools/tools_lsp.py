"""基于语言服务器的诊断、跳转、引用、重命名与符号查询工具。"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

from .common import _err, _resolve_in_root
from .lsp import (
    _LSP_TS_SUFFIXES,
    _lsp_argv,
    _lsp_ch_calls,
    _lsp_ch_item,
    _lsp_edit_plan,
    _lsp_locations,
    _lsp_query,
    _lsp_server_for,
    _lsp_server_label,
    _lsp_symbol_tree,
    _lsp_workspace_query,
    _lsp_ws_flatten,
    _parse_pyright_output,
    _parse_tsc_output,
    _pyright_ls_argv,
    _ts_ls_argv,
)


class LspTools:
    _LSP_ANCHOR_EXCLUDE = {".git", "node_modules", ".venv", "venv", "__pycache__",
                           "dist", "target", ".workbuddy", ".mypy_cache", ".pytest_cache"}

    def __init__(self, base: Path) -> None:
        self.base = base

    def lsp(self, action: str, path: str = "", line: int = 0, character: int = 0,
            new_name: str = "", query: str = "", direction: str = "both",
            max_results: int = 50, include_declaration: bool = True) -> str:
        """语言服务器统一入口（只读/预览，不直接改文件）。action 取：
        diagnostics（path 可选，整个根或指定文件/目录）；
        hover / definition / references / rename / call_hierarchy（path + 1 起 line/character；
        rename 需 new_name；call_hierarchy 可选 direction=incoming|outgoing|both）；
        outline（path）；workspace_symbols（query，可选 max_results）。
        服务器不可用时如实返回 available=false，可用 search_symbols/file_outline 退路。"""
        act = str(action or "").strip().lower()
        if act == "diagnostics":
            return self.lsp_diagnostics(path)
        if act == "hover":
            return self.lsp_hover(path, line, character)
        if act == "definition":
            return self.lsp_definition(path, line, character)
        if act == "references":
            return self.lsp_references(path, line, character, include_declaration)
        if act == "rename":
            return self.lsp_rename(path, line, character, new_name)
        if act == "outline":
            return self.lsp_outline(path)
        if act == "call_hierarchy":
            return self.lsp_call_hierarchy(path, line, character, direction)
        if act == "workspace_symbols":
            return self.lsp_workspace_symbols(query, max_results)
        return _err("action 只能是 diagnostics / hover / definition / references / "
                    "rename / outline / call_hierarchy / workspace_symbols")

    def lsp_diagnostics(self, path: str = "") -> str:
        """对生效根（或指定文件/目录）跑本机语言服务器诊断，返回错误/警告列表。

        Python 用 pyright，TS/JS 用项目本地 tsc（均固定二进制、无 shell、不执行
        目标代码）。服务器不可用时如实返回 available=false，不假装检查过——
        改完代码后用它先核对类型/语法错误，比整批跑测试更快定位。"""
        base = self.base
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

    def _lsp_position(self, path: str, line: int, character: int):
        """校验 LSP 查询入参：返回 (target, line0, char0, error_json|None)。"""
        try:
            line_i, char_i = int(line), int(character)
        except (TypeError, ValueError):
            return None, 0, 0, _err("line/character 必须是整数（1 起）")
        if line_i < 1 or char_i < 1:
            return None, 0, 0, _err("line/character 为 1 起")
        target = _resolve_in_root(self.base, path)
        if target is None or not target.is_file():
            return None, 0, 0, _err(f"path 不在生效根内或不是文件：{path}")
        return target, line_i - 1, char_i - 1, None

    def _lsp_unavailable(self, notes: list[str]) -> str:
        return json.dumps({"available": False, "servers_checked": [], "notes": notes},
                          ensure_ascii=False)

    def _lsp_target_checks(self, target: Path):
        """后缀（Python/TS/JS）+ 对应服务器存在校验，返回 error_json|None。"""
        suffix = target.suffix.lower()
        if suffix != ".py" and suffix not in _LSP_TS_SUFFIXES:
            return self._lsp_unavailable(
                ["当前 LSP 查询仅支持 Python 与 TypeScript/JavaScript 文件，"
                 f"目标是 {target.suffix or '未知'} 文件"])
        if _lsp_server_for(target) is None:
            if suffix == ".py":
                note = "未找到 pyright-langserver（可安装 pyright 或用 YOAI_PYRIGHT_LS_BIN 指定）"
            else:
                note = ("未找到 typescript-language-server"
                        "（npm i -g typescript-language-server typescript，或用 YOAI_TSLS_BIN 指定）")
            return self._lsp_unavailable([note])
        return None

    def _lsp_ready(self, path: str, line: int, character: int):
        """带坐标的四工具共用前置校验：坐标/根内文件/Python 后缀/服务器存在。

        返回 (target, line0, char0, error_json|None)，error 非空即刻原样回给调用方。"""
        target, line0, char0, err = self._lsp_position(path, line, character)
        if err:
            return None, 0, 0, err
        assert target is not None
        err = self._lsp_target_checks(target)
        if err:
            return None, 0, 0, err
        return target, line0, char0, None

    def _lsp_file_ready(self, path: str):
        """无坐标版前置校验（lsp_outline 用）：文件存在/根内/Python/服务器。"""
        target = _resolve_in_root(self.base, path)
        if target is None or not target.is_file():
            return None, _err(f"path 不在生效根内或不是文件：{path}")
        err = self._lsp_target_checks(target)
        if err:
            return None, err
        return target, None

    def lsp_hover(self, path: str, line: int, character: int) -> str:
        """对 Python/TypeScript 文件指定位置（行/列均 1 起）查 hover：类型签名与文档。

        走本机语言服务器（Python: pyright-langserver；TS/JS: typescript-language-server；一次性会话）；服务器不可用时如实
        available=false 并说明，可用 search_symbols 看签名作退路。"""
        base = self.base
        target, line0, char0, err = self._lsp_ready(path, line, character)
        if err:
            return err
        assert target is not None
        try:
            result = _lsp_query(base, target, [("textDocument/hover", {})], line0, char0)[0]
        except Exception as exc:  # noqa: BLE001 - 会话失败如实回报不假装
            return self._lsp_unavailable([f"LSP 会话失败：{exc}"])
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

    def lsp_definition(self, path: str, line: int, character: int) -> str:
        """对 Python 文件指定位置（行/列均 1 起）查定义位置（走本机语言服务器，见 lsp_hover 说明）。

        返回 locations：path（根内给相对路径、根外给原路径并标 in_root=false）、
        line/column（1 起）。服务器不可用时如实 available=false。"""
        base = self.base
        target, line0, char0, err = self._lsp_ready(path, line, character)
        if err:
            return err
        assert target is not None
        try:
            result = _lsp_query(base, target, [("textDocument/definition", {})], line0, char0)[0]
        except Exception as exc:  # noqa: BLE001
            return self._lsp_unavailable([f"LSP 会话失败：{exc}"])
        return json.dumps({"available": True, "servers_checked": [_lsp_server_label(target.suffix)],
                           "locations": _lsp_locations(result, base)}, ensure_ascii=False)

    def lsp_references(self, path: str, line: int, character: int,
                       include_declaration: bool = True) -> str:
        """对 Python 文件指定位置（行/列均 1 起）查全部引用（走本机语言服务器，见 lsp_hover 说明）。

        比文本找引用精确（区分同名/遮蔽）；跨文件结果取决于服务器的导入解析
        （src 布局下可能漏个别文件，必要时用 find_references 复核）。
        include_declaration 决定是否含定义处本身。
        返回 locations（1 起；根外标 in_root=false）。服务器不可用如实 available=false。"""
        base = self.base
        target, line0, char0, err = self._lsp_ready(path, line, character)
        if err:
            return err
        assert target is not None
        include = include_declaration if isinstance(include_declaration, bool) else str(include_declaration).lower() not in ("false", "0", "no")
        try:
            result = _lsp_query(base, target,
                                [("textDocument/references", {"context": {"includeDeclaration": include}})],
                                line0, char0)[0]
        except Exception as exc:  # noqa: BLE001
            return self._lsp_unavailable([f"LSP 会话失败：{exc}"])
        return json.dumps({"available": True, "servers_checked": [_lsp_server_label(target.suffix)],
                           "include_declaration": include,
                           "locations": _lsp_locations(result, base)}, ensure_ascii=False)

    def lsp_rename(self, path: str, line: int, character: int, new_name: str) -> str:
        """预览重命名：对指定位置的符号先 prepareRename 校验再生成逐文件改名计划。

        只预览不落盘：返回 edits（path/行列/old_text→new_text，1 起）；确认无误后
        用 patch_text 逐处替换，替换失败不得声称已改名。位置不可重命名时
        renamable=false 并说明。"""
        base = self.base
        new_name = str(new_name or "").strip()
        if not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", new_name):
            return _err("new_name 必须是合法标识符")
        target, line0, char0, err = self._lsp_ready(path, line, character)
        if err:
            return err
        assert target is not None
        try:
            results = _lsp_query(base, target,
                                 [("textDocument/prepareRename", {}),
                                  ("textDocument/rename", {"newName": new_name})],
                                 line0, char0)
        except Exception as exc:  # noqa: BLE001
            return self._lsp_unavailable([f"LSP 会话失败：{exc}"])
        prepare = results[0] if results else None
        if prepare is None:
            return json.dumps({"available": True, "servers_checked": [_lsp_server_label(target.suffix)],
                               "renamable": False, "new_name": new_name, "edits": [],
                               "notes": ["该位置不可重命名（prepareRename 无结果）"]},
                              ensure_ascii=False)
        plan = _lsp_edit_plan(results[1] if len(results) > 1 else None, base)
        return json.dumps({"available": True, "servers_checked": [_lsp_server_label(target.suffix)],
                           "renamable": True, "new_name": new_name,
                           "edits": plan[:100], "truncated": len(plan) > 100,
                           "notes": ["仅预览，未修改任何文件；请逐处复核后用 patch_text 应用"]},
                          ensure_ascii=False)

    def lsp_outline(self, path: str) -> str:
        """用 LSP documentSymbol 给单个 Python/TS 文件出结构化大纲（带 kind 与行区）。

        比 file_outline 正则版精确；服务器给出层级时保留 children 树，pyright
        实际返回扁平表。服务器不可用时 available=false，请用 file_outline 退路。
        返回 symbols（1 起行列）。"""
        base = self.base
        target, err = self._lsp_file_ready(path)
        if err:
            return err
        assert target is not None
        try:
            result = _lsp_query(base, target, [("textDocument/documentSymbol", {})], 0, 0)[0]
        except Exception as exc:  # noqa: BLE001
            return self._lsp_unavailable([f"LSP 会话失败：{exc}"])
        budget = [500]
        symbols = _lsp_symbol_tree(result, budget)
        rel = target.relative_to(base.resolve()).as_posix()
        return json.dumps({"available": True, "servers_checked": [_lsp_server_label(target.suffix)],
                           "path": rel, "symbols": symbols,
                           "truncated": budget[0] <= 0}, ensure_ascii=False)

    def lsp_call_hierarchy(self, path: str, line: int, character: int, direction: str = "both") -> str:
        """调用层级：对函数/方法定义或引用处（行/列均 1 起）查谁调用它、它调用谁。

        direction：incoming（调用方）/ outgoing（被调用方）/ both（默认）。
        返回 items（层级项，最多 3 个）与按方向的调用列表（行列 1 起；根外
        标 in_root=false，如标准库）。位置无层级项时如实说明。"""
        base = self.base
        direction = str(direction or "both").strip().lower()
        if direction not in ("incoming", "outgoing", "both"):
            return _err("direction 只能是 incoming / outgoing / both")
        target, line0, char0, err = self._lsp_ready(path, line, character)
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
            return self._lsp_unavailable([f"LSP 会话失败：{exc}"])
        items_raw = results[0] if results else None
        payload: dict[str, Any] = {
            "available": True,
            "servers_checked": [_lsp_server_label(target.suffix)],
            "path": target.relative_to(base.resolve()).as_posix(),
            "direction": direction,
            "items": [_lsp_ch_item(it, base) for it in (items_raw[:3] if isinstance(items_raw, list) else [])],
        }
        if not isinstance(items_raw, list) or not items_raw:
            payload["notes"] = ["该位置没有调用层级项（请把行列放到函数/方法名或其引用上）"]
            return json.dumps(payload, ensure_ascii=False)
        idx = 1
        incoming: list[dict[str, Any]] = []
        outgoing: list[dict[str, Any]] = []
        for _ in items_raw[:3]:
            if direction in ("incoming", "both"):
                incoming.extend(_lsp_ch_calls(results[idx] if idx < len(results) else None, "caller", base))
                idx += 1
            if direction in ("outgoing", "both"):
                outgoing.extend(_lsp_ch_calls(results[idx] if idx < len(results) else None, "callee", base))
                idx += 1
        if direction in ("incoming", "both"):
            payload["incoming"] = incoming[:50]
        if direction in ("outgoing", "both"):
            payload["outgoing"] = outgoing[:50]
        return json.dumps(payload, ensure_ascii=False)

    def _lsp_anchor(self, suffixes: set[str]) -> Path | None:
        """找一个该语言的源文件作 workspace/symbol 锚点（限量扫描，排除重目录）。"""
        budget = 20000
        for suf in sorted(suffixes):
            for p in sorted(self.base.rglob(f"*{suf}")):
                budget -= 1
                if budget <= 0:
                    return None
                if any(part in self._LSP_ANCHOR_EXCLUDE for part in p.parts):
                    continue
                if p.is_file():
                    return p
        return None

    def lsp_workspace_symbols(self, query: str, max_results: int = 50) -> str:
        """跨仓库按名模糊搜符号（LSP workspace/symbol）：Python 与 TS/JS 两路合并。

        与自研 search_symbols 互补：服务器理解真实符号表（别名/导入不算定义）。
        每路需一个锚点源文件把项目加载进服务器；服务器缺失/无锚点的语言如实
        在 notes 说明，不假装全量。返回 symbols（1 起行列，带 server 来源）。"""
        base = self.base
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
            anchor = self._lsp_anchor(suffixes)
            if anchor is None:
                notes.append(f"{lang_name}：仓库内未找到锚点源文件，跳过该路")
                continue
            try:
                result = _lsp_workspace_query(base, argv, anchor, q)
            except Exception as exc:  # noqa: BLE001 - 单路失败不拖累另一路
                notes.append(f"{lang_name}：查询失败：{exc}")
                continue
            checked.append(label)
            _lsp_ws_flatten(result, label, symbols, [cap_n], base)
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